# Fast path for the PyTorch server

The Qwen3.5 backbone in Dexter-1 0.8B uses linear attention. Transformers can run
those layers through Triton kernels from `flash-linear-attention` and a fused
convolution from `causal-conv1d`. When either library is missing, the server
logs:

```
The fast path is not available because one of the required library is not installed.
Falling back to torch implementation.
```

and the model runs the slow reference implementation (~3x slower on the same
GPU).

Both libraries are Linux-first, and `causal-conv1d` ships prebuilt wheels only
for Linux. This page describes how to enable the fast path on Linux (including
WSL2) and, experimentally, on native Windows.

## Linux and WSL2

`uv sync` in `src/server` installs `flash-linear-attention`, but not
`causal-conv1d`. Install the wheel that matches the server's Python, PyTorch
and CUDA versions. For Python 3.13, PyTorch 2.10 and CUDA 12:

```bash
cd src/server
uv sync
curl -L -o /tmp/causal_conv1d.whl \
  'https://github.com/Dao-AILab/causal-conv1d/releases/download/v1.7.0/causal_conv1d-1.7.0%2Bcu12torch2.10cxx11abiTRUE-cp313-cp313-linux_x86_64.whl'
uv pip install --python .venv/bin/python /tmp/causal_conv1d.whl
```

The wheel filename must keep its original name (including the `+cu12...`
local version), otherwise `uv pip` rejects it as an invalid wheel name.

Verify that the fast path is active before starting the server:

```bash
.venv/bin/python - <<'PY'
import torch
from transformers.models.qwen3_5 import modeling_qwen3_5 as m
print("fast_path", m.is_fast_path_available)
print("causal_conv1d_fn", m.causal_conv1d_fn is not None)
print("chunk_gated_delta_rule", m.chunk_gated_delta_rule is not None)
PY
```

`causal_conv1d_fn`, `causal_conv1d_update` and the two delta-rule kernels must
all be non-`None`.

The first model fire compiles Triton kernels (about 25 s on a cold cache); the
cache lives in `~/.triton` and later runs warm up in ~50 ms.

Under WSL2 the server does not need to be run on the Windows side: bind it to
`0.0.0.0` inside the distribution and connect to `ws://<host>:8765/ws` from the
client. `networkingMode=mirrored` in `.wslconfig` exposes the port directly.

## Native Windows (experimental)

This is not a supported configuration upstream; it relies on a community
Triton fork and a from-source build of `causal-conv1d`. It was tested with the
versions below on Windows 11, Python 3.13, PyTorch 2.10.0+cu128 and an RTX
4060 Ti.

Requirements: Visual Studio 2022 Build Tools (MSVC 14.44 or newer) and the CUDA
12.8 Toolkit (`nvcc`).

```powershell
cd src\server
uv sync

# Triton for Windows (provides the `triton` package)
uv pip install --python .venv\Scripts\python.exe "triton-windows==3.6.0.post26"

# Linear-attention kernels
uv pip install --python .venv\Scripts\python.exe "flash-linear-attention==0.5.2"

# causal-conv1d v1.7.0 from source
git clone --branch v1.7.0 https://github.com/Dao-AILab/causal-conv1d
cd causal-conv1d
$env:CAUSAL_CONV1D_FORCE_BUILD = "TRUE"
$env:TORCH_CUDA_ARCH_LIST = "8.9"   # the GPU's compute capability
$env:MAX_JOBS = "4"
$env:DISTUTILS_USE_SDK = "1"        # required: avoids "VC environment is activated" error
$env:MSSdk = "1"
$env:CUDA_HOME = "C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8"
uv pip install --python ..\src\server\.venv\Scripts\python.exe --no-build-isolation .
```

Without `DISTUTILS_USE_SDK=1` and `MSSdk=1` the build stops with
`It seems that the VC environment is activated but DISTUTILS_USE_SDK is not
set`. The build takes about 8 minutes.

Check the fast path with the same Python snippet as above
(`.venv\Scripts\python.exe`). Then start the server on a GPU and check the log
for the absence of the fallback warning.

Notes:

- If the server is started from a remote shell, detach it properly (for
  example, a Scheduled Task or WMI `Win32_Process.Create`); a plain background
  process started over OpenSSH can be killed when the session closes.
- The first fire after a cold Triton cache takes ~30 s.
- The pin above matches PyTorch 2.10.0/cu128. A different PyTorch version needs
  the matching `triton-windows` build.

## Measured results

Same benchmark on all three setups: Dexter-1 0.8B, RTX 4060 Ti 16 GB, 1440x900
JPEG frames, 5 trials, 17 model fires, warmup before measuring. `infer_ms` is
the server's inference time; `wall_s` is the client round trip including the
network and frame upload.

| Metric | Windows fallback | WSL2 fast path | Native Windows fast path |
|---|---|---|---|
| `infer_ms` median | 366.9 ms | 105.9 ms | 119.0 ms (118.8 without the first fire) |
| `infer_ms` p95 | 639.8 ms | 292.1 ms | 454.6 ms (126.4 without the first fire) |
| `infer_ms` min / max | 344.4 / 639.8 ms | 103.6 / 292.1 ms | 117.6 / 454.6 ms |
| `wall_s` median | 0.383 s | 0.133 s | 0.147 s |
| `wall_s` p95 | 0.657 s | 0.357 s | 0.644 s |

The first fire after a session starts is the slowest one (kernel warmup); the
steady-state median is what matters in practice. In this benchmark the steady
state improved from ~345 ms to ~105-120 ms, roughly 3x. Click accuracy was
identical across all three setups.

Resource footprint while serving:

| | VRAM | Server RSS | Server CPU |
|---|---|---|---|
| WSL2 fast path | ~2.9 GB | ~2.6 GB | ~0.3 core |
| Native Windows fast path | ~5.9 GB | ~2.75 GB | — |

So the WSL2 setup is not only slightly faster but uses about half the VRAM,
making it the recommended Linux-on-Windows path for now.
