"""Make the patches from every older version, without hashing whole releases again.

    python build_older_patches.py <previous version> <new version>

What changed from version X to the new one is what changed from X to the
previous version plus what changed since then. Both lists already exist as
patch stages: build_patch.ps1 made them, and refuses a changed Python runtime.
Run build_patch.ps1 from the previous version first.
"""
import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "installer-output"
RELEASE = ROOT / "release" / "Oniflow"


def stage_files(stage: Path) -> set[Path]:
    return {path.relative_to(stage) for path in stage.rglob("*") if path.is_file()}


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest().upper() if hasattr(hashlib, "file_digest") \
            else hashlib.sha256(file.read()).hexdigest().upper()


def main(previous: str, new: str) -> None:
    latest = stage_files(OUTPUT / f"patch-stage-{previous}-to-{new}")
    if not latest:
        raise SystemExit(f"Run build_patch.ps1 from {previous} to {new} first.")
    made: dict[frozenset, Path] = {}
    for stage in sorted(OUTPUT.glob(f"patch-stage-*-to-{previous}")):
        old = stage.name.removeprefix("patch-stage-").removesuffix(f"-to-{previous}")
        files = frozenset(stage_files(stage) | latest)
        missing = [str(file) for file in files if not (RELEASE / file).is_file()]
        if missing:
            raise SystemExit(f"{old}: no longer in the release: {', '.join(missing)}")
        new_stage = OUTPUT / f"patch-stage-{old}-to-{new}"
        if new_stage.exists():
            shutil.rmtree(new_stage)
        for file in files:
            (new_stage / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(RELEASE / file, new_stage / file)
        target = OUTPUT / f"Oniflow-Patch-{old}-to-{new}.zip"
        if files in made:
            shutil.copy2(made[files], target)
        else:
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
                for file in sorted(files):
                    archive.write(RELEASE / file, file.as_posix())
            made[files] = target
        digest = sha256(target)
        target.with_suffix(".sha256.txt").write_text(f"{digest}  {target.name}\n", encoding="ascii")
        print(f"{target.name}: {len(files)} files, {target.stat().st_size / 1e6:.1f} MB, {digest}")


if __name__ == "__main__":
    main(*sys.argv[1:])
