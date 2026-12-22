"""Unpack one of the extra PyTorch builds into <build>-torch\\site-packages.

The release's own PyTorch (2.11 for CUDA 12.8) has code only for GTX 16 / RTX 20-series
and newer NVIDIA cards. build_download_packs.py puts each extra build in packs of its own,
and Setup installs the one that fits the card instead of the release's PyTorch:

legacy  PyTorch 2.8 for CUDA 12.6, which still has code for GTX 10-series cards.

    python -m pip download --no-deps --only-binary :all: --python-version 3.10 --platform win_amd64 \\
        -d <wheel folder> --index-url https://download.pytorch.org/whl/cu126 \\
        torch==2.8.0 torchvision==0.23.0 torchaudio==2.8.0
    python -m pip download --no-deps --only-binary :all: -d <wheel folder> sympy==1.14.0

amd     PyTorch 2.11 for ROCm 7.13, for AMD Radeon RX 9000-series cards (gfx120X).
        AMD ships the `rocm` package only as source; build its wheel here.

    python -m pip download --no-deps --only-binary :all: --python-version 3.10 --platform win_amd64 \\
        -d <wheel folder> --index-url https://repo.amd.com/rocm/whl/gfx120X-all/ \\
        torch==2.11.0+rocm7.13.0 torchvision==0.26.0+rocm7.13.0 \\
        rocm-sdk-core==7.13.0 rocm-sdk-libraries-gfx120x-all==7.13.0
    curl -L -o <wheel folder>/rocm-7.13.0.tar.gz https://repo.amd.com/rocm/whl/gfx120X-all/rocm-7.13.0.tar.gz
    python -m pip wheel --no-deps --no-build-isolation -w <wheel folder> <wheel folder>/rocm-7.13.0.tar.gz

Then:

    python build_extra_torch.py legacy|amd <wheel folder>
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILDS = {
    "legacy": ("torch-", "torchvision-", "torchaudio-", "sympy-"),
    "amd": ("torch-", "torchvision-", "rocm-", "rocm_sdk_core-", "rocm_sdk_libraries_gfx120x_all-"),
}


def main() -> int:
    build, folder = sys.argv[1], Path(sys.argv[2])
    names = BUILDS[build]
    wheels = sorted(path for path in folder.glob("*.whl") if path.name.startswith(names))
    if len(wheels) != len(names):
        raise SystemExit(f"Expected one wheel each starting with {names}, found {[w.name for w in wheels]}")
    target = ROOT / f"{build}-torch" / "site-packages"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            for member in archive.infolist():
                # Console scripts (*.data) aren't used by Oniflow.
                if member.filename.split("/", 1)[0].endswith(".data"):
                    continue
                archive.extract(member, target)
        print(f"unpacked {wheel.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
