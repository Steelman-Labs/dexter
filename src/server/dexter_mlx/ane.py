"""Core ML / Neural Engine runtime helpers and persistent compiled-model cache for Apple silicon."""

import ctypes
import fcntl
import functools
import hashlib
import inspect
import json
import math
import os
import platform
import shutil
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import coremltools as ct
import mlx.core as mx
import numpy as np
import objc
from coremltools.optimize.coreml import (
    OpLinearQuantizerConfig,
    OptimizationConfig,
    linear_quantize_weights,
)
from Foundation import NSURL, NSBundle
from Quartz import CoreVideo

ML_FLOAT16 = 0x10000 | 16  # MLMultiArrayDataTypeFloat16
ML_CPU_AND_NEURAL_ENGINE = 3  # MLComputeUnitsCPUAndNeuralEngine
ML_FAST_PREDICTION = 1  # MLSpecializationStrategyFastPrediction

COREML_CACHE_VERSION = "v1"
DEFAULT_CACHE_ROOT = Path.home() / ".cache" / "dexter" / "coreml"
HASH_CHUNK_BYTES = 1024 * 1024
BUILD_WORKERS = 4
_CONVERT_LOCK = threading.Lock()


def cache_ready(directory: Path, names: Iterable[str]) -> bool:
    return all(
        (directory / f"{name}.mlmodelc").is_dir()
        and (directory / f"{name}.ready").is_file()
        for name in names
    )


def as_f32(a: mx.array) -> np.ndarray:
    return np.array(a.astype(mx.float32))


def metal_kernel(
    name: str,
    source: str,
    inputs: list[str],
    outputs: list[str],
    header: str = "",
    **constants: float,
):
    for key, value in constants.items():
        source = source.replace(f"__{key.upper()}__", f"{float(value)!r}f")
    digest = hashlib.sha1((header + source).encode()).hexdigest()[:10]
    return mx.fast.metal_kernel(
        name=f"{name}_{digest}",
        input_names=inputs,
        output_names=outputs,
        source=source,
        header=header,
    )


@functools.cache
def coreml(name: str):
    NSBundle.bundleWithPath_("/System/Library/Frameworks/CoreML.framework").load()
    return objc.lookUpClass(name)


def checkpoint_fingerprint(weights_file: Path, cache_root: Path) -> str:
    """Full-content SHA-256 of a checkpoint, cached by (dev, ino, size, mtime_ns) in cache_root."""
    st = weights_file.stat()
    stat_key = f"{weights_file.resolve()}|{st.st_dev}|{st.st_ino}|{st.st_size}|{st.st_mtime_ns}"
    index_path = cache_root / "fingerprints.json"
    lock_path = cache_root / "fingerprints.lock"
    cache_root.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            index: dict[str, str] = {}
            if index_path.is_file():
                try:
                    loaded = json.loads(index_path.read_text())
                    if isinstance(loaded, dict):
                        index = loaded
                except (OSError, ValueError):
                    index = {}
            cached = index.get(stat_key)
            if isinstance(cached, str):
                return cached
            h = hashlib.sha256()
            with open(weights_file, "rb") as f:
                while chunk := f.read(HASH_CHUNK_BYTES):
                    h.update(chunk)
            digest = h.hexdigest()[:24]
            index = {
                key: value
                for key, value in index.items()
                if Path(key.partition("|")[0]).exists()
            }
            index[stat_key] = digest
            tmp_path = index_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(index))
            tmp_path.replace(index_path)
            return digest
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def checkpoint_cache_dir(weights_file: Path, tag: str, spec: str = "") -> Path:
    """Persistent directory for compiled Core ML programs keyed by checkpoint, OS, coremltools, tag, and builder spec."""
    root = Path(os.environ.get("DEXTER_COREML_CACHE_DIR", str(DEFAULT_CACHE_ROOT)))
    key_material = "|".join(
        [
            COREML_CACHE_VERSION,
            sys.platform,
            platform.machine(),
            platform.mac_ver()[0].split(".")[0],
            getattr(ct, "__version__", "unknown"),
            checkpoint_fingerprint(weights_file, root),
            tag,
            spec,
            inspect.getsource(NeuralEngineProgram.__init__),
        ]
    )
    digest = hashlib.sha256(key_material.encode()).hexdigest()[:24]
    path = root / f"{tag}_{digest}"
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True)
        for sibling in root.glob(f"{tag}_*"):
            if sibling != path and sibling.is_dir():
                shutil.rmtree(sibling, ignore_errors=True)
    return path


def surface_fp16_buffer(shape: tuple[int, ...]):
    """One fp16 IOSurface seen three ways: MLMultiArray on CVPixelBuffer, numpy view, and zero-copy MLX array.

    Core ML binds IOSurface-backed arrays to the Neural Engine directly without per-call CPU memmoves.
    Kernels that fill it for the Neural Engine take it as an input and write through const_cast;
    the caller evaluates them before the Neural Engine reads it.
    """
    width, height = shape[-1], math.prod(shape[:-1])
    error, pixels = CoreVideo.CVPixelBufferCreate(
        None,
        width,
        height,
        CoreVideo.kCVPixelFormatType_OneComponent16Half,
        {CoreVideo.kCVPixelBufferIOSurfacePropertiesKey: {}},
        None,
    )
    if error or pixels is None:
        raise RuntimeError(
            f"could not allocate an IOSurface of shape {shape} (CoreVideo error {error})"
        )
    CoreVideo.CVPixelBufferLockBaseAddress(pixels, 0)
    try:
        if CoreVideo.CVPixelBufferGetBytesPerRow(pixels) != 2 * width:
            raise RuntimeError(f"an IOSurface of shape {shape} pads its rows")
        memory = CoreVideo.CVPixelBufferGetBaseAddress(pixels).as_buffer(
            CoreVideo.CVPixelBufferGetDataSize(pixels)
        )
    finally:
        CoreVideo.CVPixelBufferUnlockBaseAddress(pixels, 0)
    view = np.frombuffer(memory, np.float16)[: math.prod(shape)].reshape(shape)
    array = mx.asarray(view, copy=False)
    wrapped = (
        coreml("MLMultiArray")
        .alloc()
        .initWithPixelBuffer_shape_(pixels, list(shape))
    )
    if wrapped is None:
        raise RuntimeError(f"could not wrap an IOSurface of shape {shape}")
    return wrapped, view, array, pixels


def fp16_buffer(shape: tuple[int, ...]):
    """An MLMultiArray and a numpy view of its memory."""
    array = (
        coreml("MLMultiArray")
        .alloc()
        .initWithShape_dataType_error_(list(shape), ML_FLOAT16, None)
    )
    if array is None:
        raise RuntimeError(f"could not allocate an fp16 MLMultiArray of shape {shape}")
    memory = (ctypes.c_uint16 * math.prod(shape)).from_address(array.dataPointer())
    return array, np.frombuffer(memory, np.float16).reshape(shape)


def surface_fp16_parts(parts: int, shape: tuple[int, ...]):
    """One IOSurface per part and the parts' MLX arrays."""
    buffers = [surface_fp16_buffer(shape) for _ in range(parts)]
    return buffers, [buffer[2] for buffer in buffers]


def mlx_fp16_parts(parts: int, shape: tuple[int, ...]):
    """One MLX array of `parts` stacked buffers of `shape`, and an (MLMultiArray, view) over each part."""
    array = mx.array(np.zeros((parts, *shape), np.float16))
    mx.eval(array)
    view = np.asarray(array)
    if not view.flags.c_contiguous or view.ctypes.data % 64 or view[0].nbytes % 64:
        raise RuntimeError("an MLX buffer is not contiguous and aligned")
    wrapped = []
    for part in view:
        array_part = (
            coreml("MLMultiArray")
            .alloc()
            .initWithDataPointer_shape_dataType_strides_deallocator_error_(
                part.ctypes.data,
                list(shape),
                ML_FLOAT16,
                [stride // part.itemsize for stride in part.strides],
                None,
                None,
            )
        )
        if array_part is None:
            raise RuntimeError(f"could not wrap an MLX buffer of shape {shape}")
        wrapped.append((array_part, part))
    return wrapped, array


class NeuralEngineProgram:
    """One Core ML mlprogram compiled for CPU + Neural Engine, with optional persistent disk caching."""

    def __init__(
        self,
        build_program: Callable[[], object],
        directory: Path,
        name: str,
        inputs: dict[str, tuple[int, ...]],
        outputs: dict[str, tuple[int, ...]],
        *,
        int8: bool = False,
    ):
        target = directory / f"{name}.mlmodelc"
        marker = directory / f"{name}.ready"
        if not (target.is_dir() and marker.is_file()):
            lock_path = directory / f"{name}.lock"
            with open(lock_path, "a+") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
                try:
                    if not (target.is_dir() and marker.is_file()):
                        with tempfile.TemporaryDirectory(
                            prefix=f"dexter_build_{name}_", dir=directory
                        ) as build_dir:
                            package = Path(build_dir) / f"{name}.mlpackage"
                            with _CONVERT_LOCK:
                                model = ct.convert(
                                    build_program(),
                                    convert_to="mlprogram",
                                    compute_units=ct.ComputeUnit.CPU_AND_NE,
                                    compute_precision=ct.precision.FLOAT16,
                                    minimum_deployment_target=ct.target.macOS15,
                                    outputs=[
                                        ct.TensorType(name=key, dtype=np.float16)
                                        for key in outputs
                                    ],
                                    skip_model_load=True,
                                )
                                if int8:
                                    qconfig = OpLinearQuantizerConfig(
                                        mode="linear_symmetric",
                                        dtype="int8",
                                        granularity="per_channel",
                                        weight_threshold=1024,
                                    )
                                    with np.errstate(divide="ignore", invalid="ignore"):
                                        model = linear_quantize_weights(
                                            model,
                                            OptimizationConfig(global_config=qconfig),
                                        )
                                model.save(str(package))
                            with objc.autorelease_pool():
                                compiled = coreml("MLModel").compileModelAtURL_error_(
                                    NSURL.fileURLWithPath_(str(package)), None
                                )
                                if compiled is None:
                                    raise RuntimeError(
                                        f"could not compile the Core ML program {name}"
                                    )
                                compiled_path = compiled.path()
                            staged = Path(build_dir) / f"{name}.mlmodelc"
                            shutil.move(compiled_path, staged)
                            if target.exists():
                                shutil.rmtree(target)
                            shutil.move(str(staged), str(target))
                        marker.write_text(COREML_CACHE_VERSION)
                finally:
                    fcntl.flock(lock_file, fcntl.LOCK_UN)

        with objc.autorelease_pool():
            config = coreml("MLModelConfiguration").alloc().init()
            config.setComputeUnits_(ML_CPU_AND_NEURAL_ENGINE)
            hints = coreml("MLOptimizationHints").alloc().init()
            hints.setSpecializationStrategy_(ML_FAST_PREDICTION)
            config.setOptimizationHints_(hints)
            self.model = coreml("MLModel").modelWithContentsOfURL_configuration_error_(
                NSURL.fileURLWithPath_(str(target)), config, None
            )
            if self.model is None:
                raise RuntimeError(f"could not load the Core ML program {name}")
        self.inputs, self.outputs = inputs, outputs


def build_programs_parallel(
    specs: list[
        tuple[
            object,
            str,
            Callable[[], object],
            dict[str, tuple[int, ...]],
            dict[str, tuple[int, ...]],
            bool,
        ]
    ],
    directory: Path,
    max_workers: int = BUILD_WORKERS,
) -> dict:
    """Compile and load independent Core ML programs concurrently across threads."""
    with ThreadPoolExecutor(max_workers=min(max_workers, len(specs))) as pool:
        futures = {
            key: pool.submit(
                NeuralEngineProgram,
                build_fn,
                directory,
                name,
                inputs,
                outputs,
                int8=int8,
            )
            for key, name, build_fn, inputs, outputs, int8 in specs
        }
        return {key: future.result() for key, future in futures.items()}


class NeuralEngineCall:
    """One program bound to fixed buffers: run() reads views[inputs] and writes views[outputs] in place."""

    def __init__(self, program: NeuralEngineProgram, shared: dict):
        self.model = program.model
        self.buffers = {
            name: shared[name] if name in shared else fp16_buffer(shape)
            for name, shape in {**program.inputs, **program.outputs}.items()
        }
        self.arrays = {name: buffer[0] for name, buffer in self.buffers.items()}
        self.views = {name: buffer[1] for name, buffer in self.buffers.items()}
        features = {
            name: coreml("MLFeatureValue").featureValueWithMultiArray_(
                self.arrays[name]
            )
            for name in program.inputs
        }
        self.features = (
            coreml("MLDictionaryFeatureProvider")
            .alloc()
            .initWithDictionary_error_(features, None)
        )
        self.options = coreml("MLPredictionOptions").alloc().init()
        self.options.setOutputBackings_(
            {name: self.arrays[name] for name in program.outputs}
        )

    def run(self) -> None:
        with objc.autorelease_pool():
            if (
                self.model.predictionFromFeatures_options_error_(
                    self.features, self.options, None
                )
                is None
            ):
                raise RuntimeError("Neural Engine prediction failed")


def gpu_then_call(done: mx.array, call: NeuralEngineCall) -> None:
    """Wait for GPU work queued with async_eval, then run a Neural Engine call that reads what it wrote."""
    mx.eval(done)
    call.run()


def run_calls(calls: list[NeuralEngineCall]) -> None:
    for call in calls:
        call.run()
