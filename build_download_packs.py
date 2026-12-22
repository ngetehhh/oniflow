"""Split the heavy part of release\\Oniflow into download packs for the small installer.

The installer carries only the app itself. The Python runtime, ffmpeg and the model
weights go into zip packs that Setup downloads from the GitHub release and extracts
(Inno Setup's [Files] download + extractarchive flags). Each pack stays well under
GitHub's 2 GiB asset limit, and is named after a digest of its content.

PyTorch (torch, torchvision, torchaudio) comes in two builds, each in packs of its own:
the release's own for GTX 16 / RTX 20-series and newer, and an older build that still
has code for GTX 900 / 10-series cards. Setup checks the card and downloads one of them
(the TorchPack check in installer.iss).

Writes installer-output\\packs\\*.zip and installer-output\\packs.iss, which
installer.iss includes.

    python build_download_packs.py <release dir> <legacy torch dir>

<legacy torch dir> holds the older build's packages, as a site-packages folder would
(build_legacy_torch.py makes it). installer.iss sets PackBaseUrl, the release the packs
are downloaded from.
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "installer-output" / "packs"
ISS = ROOT / "installer-output" / "packs.iss"
# Raw bytes per pack. LZMA never grows these files, so each zip stays below 2 GiB.
PACK_LIMIT = 1_600_000_000
# Shipped with older versions but no engine profile loads them.
UNUSED_MODELS = {"train_log", "train_log_live"}
# Must match the Excludes of the [Files] entry in installer.iss.
PACKED = ("work/python-runtime/", "tools/", "work/GMFSS_Fortuna/train_log")
SITE_PACKAGES = "work/python-runtime/Lib/site-packages/"
# sympy: PyTorch 2.8 needs it (the release's PyTorch does not, so the runtime leaves it out).
TORCH_DISTRIBUTIONS = ("torch", "torchvision", "torchaudio", "sympy")


def torch_tops(site_packages: Path) -> set[str]:
    """Top-level names in site-packages that belong to the PyTorch packages, from their RECORDs."""
    tops: set[str] = set()
    for record in site_packages.glob("*.dist-info/RECORD"):
        if record.parent.name.split("-", 1)[0].lower() not in TORCH_DISTRIBUTIONS:
            continue
        for line in record.read_text(encoding="utf-8").splitlines():
            entry = line.split(",", 1)[0].replace("\\", "/")  # torchvision's RECORD uses backslashes
            if entry and not entry.startswith(".."):
                tops.add(entry.split("/", 1)[0])
    return tops


def packed(relative: str) -> bool:
    if not relative.startswith(PACKED):
        return False
    parts = relative.split("/")
    return not (parts[:2] == ["work", "GMFSS_Fortuna"] and parts[2] in UNUSED_MODELS)


def file_digest(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.digest()


def sha256(path: Path) -> str:
    return file_digest(path).hex()


def write_pack(args: tuple[str, list[tuple[Path, str]]]) -> tuple[str, int]:
    """files: (file on disk, path inside the install folder)."""
    name, files = args
    target = OUTPUT / f"{name}.zip"
    partial = target.with_suffix(".part")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_LZMA, allowZip64=True) as archive:
        for source, relative in files:
            archive.write(source, relative)
        # Lets Setup skip this download when the same pack is already installed.
        archive.writestr(f"work/packs/{name}", "")
    partial.replace(target)
    return name, target.stat().st_size


def split(files: list[tuple[Path, str]], prefix: str) -> list[tuple[str, list[tuple[Path, str]]]]:
    """Cut files into packs of at most PACK_LIMIT raw bytes, each named after its content."""
    groups: list[list[tuple[Path, str]]] = [[]]
    size = 0
    for source, relative in files:
        length = source.stat().st_size
        if groups[-1] and size + length > PACK_LIMIT:
            groups.append([])
            size = 0
        groups[-1].append((source, relative))
        size += length
    packs = []
    for index, group in enumerate(groups, 1):
        digest = hashlib.sha256()
        for source, relative in group:
            digest.update(relative.encode() + b"\0" + file_digest(source))
        packs.append((f"{prefix}-{index}-{digest.hexdigest()[:12]}", group))
    return packs


def raw_bytes(files: list[tuple[Path, str]]) -> int:
    return sum(source.stat().st_size for source, _ in files)


def main() -> int:
    release = Path(sys.argv[1]).resolve()
    legacy = Path(sys.argv[2]).resolve()
    modern_tops = torch_tops(release / SITE_PACKAGES)
    legacy_tops = torch_tops(legacy)
    if not modern_tops or not legacy_tops:
        raise SystemExit("PyTorch packages not found in the release or the legacy folder.")

    common: list[tuple[Path, str]] = []
    modern: list[tuple[Path, str]] = []
    for path in sorted(release.rglob("*")):
        relative = path.relative_to(release).as_posix()
        if not path.is_file() or not packed(relative):
            continue
        top = relative[len(SITE_PACKAGES):].split("/", 1)[0] if relative.startswith(SITE_PACKAGES) else ""
        (modern if top in modern_tops else common).append((path, relative))
    legacy_files = [
        (path, SITE_PACKAGES + path.relative_to(legacy).as_posix())
        for path in sorted(legacy.rglob("*"))
        if path.is_file() and path.relative_to(legacy).parts[0] in legacy_tops and "__pycache__" not in path.parts
    ]

    # (packs, Check) for each kind. TorchPack also clears the other build's files first.
    kinds = [
        (split(common, "Oniflow-Data"), "PackMissing('{name}')"),
        (split(modern, "Oniflow-Torch"), "TorchPack('{name}', False)"),
        (split(legacy_files, "Oniflow-TorchLegacy"), "TorchPack('{name}', True)"),
    ]
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for old in OUTPUT.glob("*"):
        old.unlink()
    jobs = [pack for packs, _ in kinds for pack in packs]
    with ProcessPoolExecutor(max_workers=len(jobs)) as pool:
        sizes = dict(pool.map(write_pack, jobs))

    # Space for the common files plus the bigger of the two PyTorch builds.
    raw_total = raw_bytes(common) + max(raw_bytes(modern), raw_bytes(legacy_files))
    torch_names = {
        "modern": [name for name, _ in kinds[1][0]],
        "legacy": [name for name, _ in kinds[2][0]],
    }
    lines = [
        "; Generated by build_download_packs.py. Do not edit.",
        f"#define PackRawBytes {raw_total}",
        f'#define ModernTorchPacks "{",".join(torch_names["modern"])}"',
        f'#define LegacyTorchPacks "{",".join(torch_names["legacy"])}"',
        f'#define TorchTops "{",".join(sorted(modern_tops | legacy_tops))}"',
        "[Files]",
    ]
    for packs, check in kinds:
        for name, _ in packs:
            digest = sha256(OUTPUT / f"{name}.zip")
            lines.append(
                f'Source: "{{#PackBaseUrl}}{name}.zip"; DestName: "{name}.zip"; DestDir: "{{app}}"; '
                f'Hash: "{digest}"; ExternalSize: {sizes[name]}; Check: {check.format(name=name)}; '
                "Flags: external download extractarchive recursesubdirs createallsubdirs ignoreversion"
            )
            print(f"{name}.zip  {sizes[name] / 1e6:,.0f} MB  {digest}")
    ISS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(common)} common, {len(modern)} modern PyTorch, {len(legacy_files)} legacy PyTorch files; "
          f"{raw_total / 1e9:.2f} GB raw at most, {len(jobs)} packs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
