import ctypes
import os
import platform
import subprocess
import sys
from collections.abc import Callable
from ctypes import wintypes
from typing import BinaryIO

from dexter_setup.install import STOP_WITHIN_S, cuda_device
from dexter_setup.local_server import LocalServerError
from dexter_setup.settings import INTEL_GPU

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
THREAD_SUSPEND_RESUME = 0x0002
TH32CS_SNAPTHREAD = 0x00000004
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
RESUME_FAILED = 0xFFFFFFFF
TERMINATED_BY_SETUP = 1
ULONG_PTR = ctypes.c_size_t


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    )


def intel_arc_available() -> bool:
    # The setup process has no torch. Confirm XPU support in the installed server.
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
        return False
    enumerate_device = ctypes.WinDLL("user32").EnumDisplayDevicesW
    declare(
        enumerate_device,
        wintypes.BOOL,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(DISPLAY_DEVICEW),
        wintypes.DWORD,
    )
    adapter = DISPLAY_DEVICEW(cb=ctypes.sizeof(DISPLAY_DEVICEW))
    index = 0
    while enumerate_device(None, index, ctypes.byref(adapter), 0):
        name = adapter.DeviceString.casefold()
        if "intel" in name and "arc" in name:
            return True
        index += 1
    return False


class IO_COUNTERS(ctypes.Structure):
    _fields_ = tuple(
        (name, ctypes.c_ulonglong)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    )


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ULONG_PTR),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    )


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class THREADENTRY32(ctypes.Structure):
    _fields_ = (
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    )


def declare(function, restype, *argtypes) -> None:
    function.restype = restype
    function.argtypes = argtypes


_kernel32 = None


def kernel32():
    global _kernel32
    if _kernel32 is not None:
        return _kernel32
    if sys.platform != "win32":
        raise LocalServerError("Job objects exist on Windows only.")
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    declare(library.OpenProcess, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    declare(library.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
    declare(library.CreateJobObjectW, wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
    declare(
        library.SetInformationJobObject, wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    )
    declare(library.AssignProcessToJobObject, wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
    declare(library.TerminateJobObject, wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
    declare(library.CreateToolhelp32Snapshot, wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD)
    declare(library.Thread32First, wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(THREADENTRY32))
    declare(library.Thread32Next, wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(THREADENTRY32))
    declare(library.OpenThread, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    declare(library.ResumeThread, wintypes.DWORD, wintypes.HANDLE)
    _kernel32 = library
    return library


def last_error(what: str) -> OSError:
    error = ctypes.get_last_error()
    return OSError(error, f"{what} failed: {ctypes.FormatError(error).strip()}")


class KillOnCloseJob:
    def __init__(self) -> None:
        handle = kernel32().CreateJobObjectW(None, None)
        if not handle:
            raise last_error("CreateJobObjectW")
        self.handle: int | None = handle
        limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32().SetInformationJobObject(
            handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            error = last_error("SetInformationJobObject")
            self.close()
            raise error

    def popen(self, command: list[str], creationflags: int = 0, **options) -> subprocess.Popen:
        process = subprocess.Popen(command, creationflags=creationflags | CREATE_SUSPENDED, **options)
        try:
            self.assign(process.pid)
            resume_threads(process.pid)
        except BaseException:
            process.kill()
            process.wait()
            raise
        return process

    def assign(self, pid: int) -> None:
        process = kernel32().OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if not process:
            raise last_error("OpenProcess")
        try:
            if not kernel32().AssignProcessToJobObject(self.handle, process):
                raise last_error("AssignProcessToJobObject")
        finally:
            kernel32().CloseHandle(process)

    def terminate(self) -> None:
        if not kernel32().TerminateJobObject(self.handle, TERMINATED_BY_SETUP):
            raise last_error("TerminateJobObject")

    def close(self) -> None:
        handle, self.handle = self.handle, None
        if handle:
            kernel32().CloseHandle(handle)


def resume_threads(pid: int) -> None:
    snapshot = kernel32().CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if snapshot in (None, INVALID_HANDLE_VALUE):
        raise last_error("CreateToolhelp32Snapshot")
    resumed = 0
    try:
        entry = THREADENTRY32(dwSize=ctypes.sizeof(THREADENTRY32))
        found = kernel32().Thread32First(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32OwnerProcessID == pid:
                resume_thread(entry.th32ThreadID)
                resumed += 1
            found = kernel32().Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel32().CloseHandle(snapshot)
    if not resumed:
        raise RuntimeError(f"process {pid} has no thread to resume")


def resume_thread(thread_id: int) -> None:
    thread = kernel32().OpenThread(THREAD_SUSPEND_RESUME, False, thread_id)
    if not thread:
        raise last_error("OpenThread")
    try:
        if kernel32().ResumeThread(thread) == RESUME_FAILED:
            raise last_error("ResumeThread")
    finally:
        kernel32().CloseHandle(thread)


class WindowsHooks:
    def __init__(
        self, cuda: Callable[[], str] = cuda_device, stop_within_s: float = STOP_WITHIN_S, *, intel: bool = False
    ) -> None:
        self.cuda = cuda
        self.intel = intel
        self.stop_within_s = stop_within_s
        self.jobs: dict[int, KillOnCloseJob] = {}

    def device(self) -> str:
        if platform.system() != "Windows":
            raise LocalServerError("These hooks run the Dexter-1 server on Windows only.")
        if self.intel:
            if not intel_arc_available():
                raise LocalServerError("Windows did not report an Intel Arc GPU. Check the Intel graphics driver.")
            return INTEL_GPU
        try:
            return self.cuda()
        except (OSError, subprocess.TimeoutExpired) as error:
            raise LocalServerError(f"Could not query the NVIDIA driver: {error}") from error

    def spawn(self, command: list[str], log: BinaryIO) -> subprocess.Popen[bytes]:
        job = KillOnCloseJob()
        try:
            process = job.popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, "UV_PROJECT_ENVIRONMENT": ".venv"} if self.intel else None,
                creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
            )
        except BaseException:
            job.close()
            raise
        self.jobs[process.pid] = job
        return process

    def stop(self, process: subprocess.Popen[bytes]) -> None:
        job = self.jobs.pop(process.pid, None)
        if job is None:
            raise LocalServerError(f"Setup did not start process {process.pid}, so it does not stop it.")
        try:
            job.terminate()
            process.wait(self.stop_within_s)
        finally:
            job.close()
