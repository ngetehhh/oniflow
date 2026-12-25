"""Make onnxruntime.dll use the Microsoft C++ runtime that lies next to it.

After Effects 2024 loads one from 2019, which Windows would hand to ONNX Runtime too, and that
crashes. The library's own manifest decides this, so the files are named there.

python own_runtime.py <Microsoft's onnxruntime.dll> <plug-in folder>
"""
import glob
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RUNTIME = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def newest(pattern: str) -> str:
    return sorted(glob.glob(pattern))[-1]


source, folder = Path(sys.argv[1]), Path(sys.argv[2])
sdk = r"C:\Program Files (x86)\Windows Kits\10\bin\10.*\x64"
redist = Path(newest(r"C:\Program Files\Microsoft Visual Studio\2022\*\VC\Redist\MSVC\14.*\x64\Microsoft.VC143.CRT"))
for name in RUNTIME:
    shutil.copy(redist / name, folder)
with tempfile.TemporaryDirectory() as temporary:
    library, manifest = Path(temporary, "onnxruntime.dll"), Path(temporary, "own.manifest")
    shutil.copy(source, library)
    files = "".join(f'<file name="{name}"/>' for name in RUNTIME)
    manifest.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">'
        '<assemblyIdentity type="win32" name="Oniflow.OnnxRuntime" version="1.0.0.0" processorArchitecture="amd64"/>'
        f"{files}</assembly>",
        encoding="utf-8",
    )
    # Microsoft's signature does not cover a changed file.
    subprocess.run([newest(sdk + r"\signtool.exe"), "remove", "/s", library], check=True)
    subprocess.run([newest(sdk + r"\mt.exe"), "-nologo", "-manifest", manifest, f"-outputresource:{library};2"], check=True)
    shutil.copy(library, folder)
