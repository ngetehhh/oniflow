"""Unpack the older PyTorch build for GTX 900 / 10-series cards into legacy-torch\\site-packages.

The release's own PyTorch has code only for GTX 16 / RTX 20-series and newer. This build
(PyTorch 2.8 for CUDA 12.6) still has it for the older cards. build_download_packs.py
puts it in packs of its own, and Setup installs it instead of the release's PyTorch on
those cards. Download the wheels first (Python 3.10, Windows):

    python -m pip download --no-deps --only-binary :all: --python-version 3.10 --platform win_amd64 \
        -d <wheel folder> --index-url https://download.pytorch.org/whl/cu126 \
        torch==2.8.0 torchvision==0.23.0 torchaudio==2.8.0
    python -m pip download --no-deps --only-binary :all: -d <wheel folder> sympy==1.14.0

    python build_legacy_torch.py <wheel folder>
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "legacy-torch" / "site-packages"
WHEELS = ("torch-", "torchvision-", "torchaudio-", "sympy-")


def main() -> int:
    wheels = sorted(path for path in Path(sys.argv[1]).glob("*.whl") if path.name.startswith(WHEELS))
    if len(wheels) != len(WHEELS):
        raise SystemExit(f"Expected one wheel each of torch, torchvision, torchaudio and sympy, found {[w.name for w in wheels]}")
    shutil.rmtree(TARGET, ignore_errors=True)
    TARGET.mkdir(parents=True)
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            for member in archive.infolist():
                # Console scripts (*.data) aren't used by Oniflow.
                if member.filename.split("/", 1)[0].endswith(".data"):
                    continue
                archive.extract(member, TARGET)
        print(f"unpacked {wheel.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
