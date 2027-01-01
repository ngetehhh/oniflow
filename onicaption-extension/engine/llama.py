"""Runs a model of ~/.katapas with llama.cpp, for as long as it is needed."""
import ctypes
import json
import os
import socket
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

HOME = Path.home() / ".katapas"
SERVER = HOME / "llama" / "llama-server.exe"


class _Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [
        ("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2),
        ("processes", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2),
        ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4),
    ]


def _end_together(process):
    """Windows ends the process when this one ends, also when the user cancels."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    limits = _Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kind = 9  # JobObjectExtendedLimitInformation
    if not (
        kernel.SetInformationJobObject(job, kind, ctypes.byref(limits), ctypes.sizeof(limits))
        and kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(process._handle)))
    ):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def running(*files):
    """Gives a function that sends messages to the model and returns its answer.
    files: the options that name the model. Raises OSError if the model cannot run."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        # One graphics card: shared with a slow built-in one it takes many times longer.
        [str(SERVER), *map(str, files), "-c", "8192", "-np", "1", "--split-mode", "none",
         "--host", "127.0.0.1", "--port", str(port)],
        # Measured on an RTX 5070 Ti: 7 times faster than with the model in memory the processor also sees.
        env={**os.environ, "GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM": "1"},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
    )

    def ask(messages, **options):
        body = json.dumps({"messages": messages, "temperature": 0, **options}).encode()
        request = urllib.request.Request(
            f"{address}/v1/chat/completions", body, {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=600) as reply:
            return json.loads(reply.read())["choices"][0]["message"]["content"].strip()

    try:
        _end_together(process)
        for _ in range(600):
            try:
                urllib.request.urlopen(f"{address}/health", timeout=5).close()
                break
            except OSError:
                if process.poll() is not None:
                    raise OSError("The model stopped while it was loading.") from None
                time.sleep(0.2)
        else:
            raise OSError("The model took too long to load.")
        yield ask
    finally:
        process.kill()
