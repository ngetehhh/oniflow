"""Gets the engine of the OniCaption panel (onicaption-extension): its models and its Python.

The panel finds everything in ~/.katapas. Its Python there is small: it uses the PyTorch and NumPy
of Oniflow. Only files that this module downloaded are ever replaced or deleted; what they are is
kept in ~/.katapas/oniflow.json. ~/.katapas/transcripts belongs to the user.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import NamedTuple

TORCH = "2.11.0+cu128"  # torchaudio below belongs to this one
LOWEST_CARD = 7.5  # CUDA compute capability: GTX 16 and RTX 20. GTX 10 has another PyTorch, not tried yet.
MODELS_NAME = "OniCaption models"  # the folder made in the one the user chooses
SPARE = 500 * 1024 * 1024
PYTHON_SIZE = 520 * 1024 * 1024  # of the unpacked packages
LLAMA_SIZE = 80 * 1024 * 1024


class File(NamedTuple):
    place: str  # below ~/.katapas; torch/ is PyTorch's own folder. With / at the end: a zip to unpack there.
    url: str
    size: int
    sha256: str


class Package(NamedTuple):
    url: str
    size: int
    sha256: str
    inside: str = ""  # of a source package: the folder to take out


_PYPI = "https://files.pythonhosted.org/packages/"
_HF = "https://huggingface.co/"
# faster-whisper 1.2.1, Demucs 4.0.1 and what they need, for the Python 3.10 and PyTorch of Oniflow.
PACKAGES = (
    Package("https://download.pytorch.org/whl/cu128/torchaudio-2.11.0%2Bcu128-cp310-cp310-win_amd64.whl",
            1671568, "312af3435dc299b8f6e0aa07381a684565970f1b7086b8d07b2fd63f9b3eaeda"),
    Package(_PYPI + "05/99/49ee85903dee060d9f08297b4a342e5e0bcfca2f027a07b4ee0a38ab13f9/faster_whisper-1.2.1-py3-none-any.whl",
            1118909, "79a66ad50688c0b794dd501dc340a736992a6342f7f95e5811be60b5224a26a7"),
    Package(_PYPI + "51/fa/019db3014e0d3bc0bcc7cb01c89256b462c6d508b2c3fccaf590c37fae71/ctranslate2-4.9.5-cp310-cp310-win_amd64.whl",
            24413103, "4eaa824c88bbd2b566d82f1824041dac40796e542c40efb84bcc3638786dfd2e"),
    Package(_PYPI + "01/6a/5980e7bbeeadfd7a9db8e38e9f1140a3e0c392fccc31bd7b1e4a75cf5a96/av-17.1.0-cp310-cp310-win_amd64.whl",
            28126516, "3453b06075c7bb973fdb6de52563f7692ff05cbc64c0bb45f4fd6e8709131f2f"),
    Package(_PYPI + "d1/6c/24f074c9a0efb98e61b20aafe6b2641922d5db24e447d5d6daffd9e17555/tokenizers-0.23.3-cp310-abi3-win_amd64.whl",
            2872101, "1f0823bb00c5fdc98e487354d54dd55a03848d61a1a0bf29a68c77f24f3b26c3"),
    Package(_PYPI + "cd/6d/738e50c47c2fd285b1e6c8083f15dac1a5f6199213378a5f14092497296d/onnxruntime-1.23.2-cp310-cp310-win_amd64.whl",
            13467651, "0be6a37a45e6719db5120e9986fcd30ea205ac8103fd1fb74b6c33348327a0cc"),
    Package(_PYPI + "71/52/67a74cc89ddb5019e76c161f50a813f3d5fc77dbe173c933bc87902d8e83/huggingface_hub-2.9.0-py3-none-any.whl",
            880825, "ef7a99c29ce9320f07957d608362496454dfaf1700d3e924d6a663ca762b3a35"),
    Package(_PYPI + "87/38/55f835ebd9f443465087a6954ede19d4a41aebdf5e28567e89b99d6d2f57/demucs-4.0.1.tar.gz",
            1212924, "e45a5a788bae79767c37bbf6e69aae03862ddcca05550fb79b926346a177d713", "demucs"),
    Package(_PYPI + "d5/9d/9a13947db237375486c0690f4741dd2b7e1eee20e0ffcb55dbd1b21cc600/dora_search-0.1.12.tar.gz",
            87111, "2956fd2c4c7e4b9a4830e83f0d4cf961be45cfba1a2f0570281e91d15ac516fb", "dora"),
    Package(_PYPI + "ea/bb/711e1c2ebd18a21202c972dd5d5c8e09a921f2d3560e3a53d6350c808ab7/submitit-1.5.4-py3-none-any.whl",
            76043, "c26f3a7c8d4150eaf70b1da71e2023e9e9936c93e8342ed7db910f29158561c5"),
    Package(_PYPI + "88/39/799be3f2f0f38cc727ee3b4f1445fe6d5e4133064ec2e4115069418a5bb6/cloudpickle-3.1.2-py3-none-any.whl",
            22228, "9acb47f6afd73f60dc1df93bb801b472f05ff42fa6c84167d25cb206be1fbf4a"),
    Package(_PYPI + "e4/16/dd00f9fc5b84cb3fb396d62245e11761accfd9d27fd56ce0024bdd38a0ae/treetable-0.2.6-py3-none-any.whl",
            7379, "fa7dfa0297d2bbc5882191edd2e15f79a5e883e352f489e2acadb221db565adf"),
    Package(_PYPI + "67/f3/6cd296376653270ac1b423bb30bd70942d9916b6978c6f40472d6ac038e7/retrying-1.4.2-py3-none-any.whl",
            10859, "bbc004aeb542a74f3569aeddf42a2516efefcdaff90df0eb38fbfbf19f179f59"),
    Package(_PYPI + "e3/94/1843518e420fa3ed6919835845df698c7e27e183cb997394e4a670973a65/omegaconf-2.3.0-py3-none-any.whl",
            79500, "7b4df175cdb08ba400f45cae3bdcae7ba8365db4d165fc65fd04b050ab63b46b"),
    Package(_PYPI + "3e/38/7859ff46355f76f8d19459005ca000b6e7012f2f1ca597746cbcd1fbfe5e/antlr4-python3-runtime-4.9.3.tar.gz",
            117034, "f224469b4168294902bb1efa80a8bf7855f24c99aef99cbefc1bcd3cce77881b", "src/antlr4"),
    Package(_PYPI + "2a/fa/926c003379b19fca39dd4634818b00dec6c62d87faf628d1394e137354d4/pyyaml-6.0.3-cp310-cp310-win_amd64.whl",
            158561, "bdb2c67c6c1390b63c6ff89f210c8fd09d9a1217a465701eac7316313c915e4c"),
    Package(_PYPI + "a1/19/c9e1596b5572c786b93428d0904280e964c930fae7e6c9368ed9e1b63922/julius-0.2.7.tar.gz",
            59640, "3c0f5f5306d7d6016fcc95196b274cae6f07e2c9596eed314e4e7641554fbb08", "julius"),
    Package(_PYPI + "43/37/320afd9458abb186f09a5183f36e48829df7151821bf887f272a63b2584d/openunmix-1.3.0-py3-none-any.whl",
            40047, "e893ae22c5b8001a6107022499c2587b70d5c2e4777cc7c9ed6272b68a69534e"),
    Package(_PYPI + "2a/09/f8d8f8f31e4483c10a906437b4ce31bdf3d6d417b73fe33f1a8b59e34228/einops-0.8.2-py3-none-any.whl",
            65638, "54058201ac7087911181bfec4af6091bb59380360f069276601256a76af08193"),
    Package(_PYPI + "5a/70/230f6ca89f0fe4e1d77342dcb2e2b6bf73e6aa9d89a544c776815440962b/budoux-0.9.3-py3-none-any.whl",
            105483, "ac5f54d6cc5f53597fdee8e5f69acea3a44bdd17e4089a998ab10dd99cf31820"),
    Package(_PYPI + "be/15/90bdc2301f115774cfbec19b8c97bc16a5551dbdc7a32ee5d94cbef80050/cutlet-0.5.2-py3-none-any.whl",
            12780, "a4b0b750854dd007a8691be6db20bb696dd175e92357cfde55a0fd450ab4caff"),
    Package(_PYPI + "fc/1e/209e5ca79a393a5e5aff0161b56f3a0398457bf756ba6e1f67ea96b5e942/fugashi-1.5.2-cp310-cp310-win_amd64.whl",
            508994, "894b69898b83c6d96f73134466df68682cba10d867c1ca55a93585a7d2213133"),
    Package(_PYPI + "55/2b/8cf7514cb57d028abcef625afa847d60ff1ffbf0049c36b78faa7c35046f/unidic-lite-1.0.8.tar.gz",
            47356746, "db9d4572d9fdd4d00a97949d4b0741ec480ee05a7e7e2e32f547500dae27b245", "unidic_lite"),
    Package(_PYPI + "3b/da/9657d637bcacdbaf6a914ce504000da5639f9d945f8d3552a940f021d6c0/jaconv-0.5.0-py3-none-any.whl",
            16831, "2914114fe761ca49fc7089e25e6ad4a400c26f262ffce84e13b176916b71610a"),
    Package(_PYPI + "f1/4c/df80f497c30065aa1c0d4bb6a9001042468dc04c8c86ab1dd7e8fe6debf0/mojimoji-0.0.13-cp310-cp310-win_amd64.whl",
            43748, "a5dfcef1fc16360aab65b8b60518a9d19cc7916ffc296ee0907819490686429e"),
)

_LLAMA = File("llama/",
              "https://github.com/ggml-org/llama.cpp/releases/download/b13880/llama-b13880-bin-win-vulkan-x64.zip",
              31274323, "7cdfd16bd222b31295d97ef27154d55a0604b097fa6231e773dd00152900b95a")
FILES = {
    "base": (
        File("models/large-v3/config.json",
             _HF + "Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/config.json",
             2394, "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9"),
        File("models/large-v3/model.bin",
             _HF + "Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/model.bin",
             3087284237, "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"),
        File("models/large-v3/preprocessor_config.json",
             _HF + "Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/preprocessor_config.json",
             340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        File("models/large-v3/tokenizer.json",
             _HF + "Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/tokenizer.json",
             2480617, "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca"),
        File("models/large-v3/vocabulary.json",
             _HF + "Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/vocabulary.json",
             1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
        File("models/large-v3/README.md",
             _HF + "Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478/README.md",
             2052, "39e96252229f5a3d0141dc81afb65a36fd205461ac21e5b70f2cd1248ef0082c"),
        File("models/separate/bs_roformer_ft1_anvuew_sdr_12.55.ckpt",
             _HF + "anvuew/BS-RoFormer/resolve/24988f47270cb3529b62c4f3bbb8234f4586de9b/bs_roformer_ft1_anvuew_sdr_12.55.ckpt",
             204493312, "60347271e8493fdff28ef558c3b2297afb869a1f4462594ed548038264bec395"),
        File("models/karaoke/karaoke_bs_roformer_anvuew.ckpt",
             _HF + "anvuew/karaoke_bs_roformer/resolve/0d4423d42e12cf2ba39ae09171028507b8a2a7be/karaoke_bs_roformer_anvuew.ckpt",
             204486925, "206d04757cb5f75ca3b55f8a0a48f5c26aa2351d4ff3c7adbfc9affa30ea3ae4"),
        File("models/demucs/955717e8-8726e21a.th",
             "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th",
             84141911, "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4"),
        File("torch/model.pt",
             "https://dl.fbaipublicfiles.com/mms/torchaudio/ctc_alignment_mling_uroman/model.pt",
             1262047414, "20ef12963ab4924bef49ac4fc7f58ad5da2ee43b2c11bc8c853c9b90ecdbc680"),
    ),
    "translate": (
        File("models/hy-mt3/Hy-MT3-7B-Q4_K_M.gguf",
             _HF + "tencent/Hy-MT3-7B-GGUF/resolve/4447cb3fa166b0a9b7219fe942a7fa979ac46423/Hy-MT3-7B-Q4_K_M.gguf",
             5145531232, "e08a5098918c6615e1a84fbe714637237bfdc832e17761bdde4bb65878eb17c9"),
        _LLAMA,
    ),
    "lyrics": (
        File("models/qwen3-asr/Qwen3-ASR-1.7B-Q8_0.gguf",
             _HF + "ggml-org/Qwen3-ASR-1.7B-GGUF/resolve/3b2c29585c2180452ccb14d3b6b58127f352400d/Qwen3-ASR-1.7B-Q8_0.gguf",
             2165035232, "cd5f5ce9d7c9c03ff47d54d7f2726e63a39e61e3001640c5d08b6e4d3aed1e6d"),
        File("models/qwen3-asr/mmproj-Qwen3-ASR-1.7B-Q8_0.gguf",
             _HF + "ggml-org/Qwen3-ASR-1.7B-GGUF/resolve/3b2c29585c2180452ccb14d3b6b58127f352400d/mmproj-Qwen3-ASR-1.7B-Q8_0.gguf",
             355709376, "24eaf9a96fa94fe36ed0c1de68d44cccdb3f2229ee614e5b1b5bab951bc37883"),
        _LLAMA,
    ),
}

PYTHON_KEY = hashlib.sha256("".join(package.sha256 for package in PACKAGES).encode()).hexdigest()


class Cancelled(Exception):
    pass


def home() -> Path:
    return Path.home() / ".katapas"


def _torch_cache() -> Path:
    """Where PyTorch looks for downloaded models (torch.hub.get_dir)."""
    cache = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(os.environ.get("TORCH_HOME") or Path(cache) / "torch") / "hub" / "checkpoints"


def masked(text: object) -> str:
    """Text for the log, which users send to others: without the name of their Windows account."""
    text = re.sub(re.escape(str(Path.home())).replace(r"\\", r"[\\/]+"), "~", str(text), flags=re.I)
    return re.sub(r"\b[a-z]:[\\/]+users[\\/]+[^\\/\"']+", "~", text, flags=re.I)


def path_of(place: str) -> Path:
    first, _, rest = place.partition("/")
    return _torch_cache() / rest if first == "torch" else home() / place


def _download_of(file: File | Package) -> Path:
    """Where a file is put while it is downloaded."""
    if isinstance(file, File) and not file.place.endswith("/"):
        target = path_of(file.place)
        return target.with_name(target.name + ".part")
    return home() / "downloads" / (file.url.rsplit("/", 1)[1] + ".part")


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    new = path.with_name(path.name + ".new")
    new.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(new, path)


def _ours() -> dict[str, str]:
    """Place and SHA-256 of the files that were downloaded here."""
    return _read(home() / "oniflow.json")


def _remember(place: str, sha256: str | None) -> None:
    files = _ours()
    files.pop(place, None)
    if sha256:
        files[place] = sha256
    _write(home() / "oniflow.json", files)


def have(file: File) -> bool:
    path = path_of(file.place)
    known = _ours().get(file.place)
    if file.place.endswith("/"):
        return (path / "llama-server.exe").is_file() and known in (None, file.sha256)
    # A file that was not downloaded here is used when it looks the same.
    return path.is_file() and path.stat().st_size == file.size and known in (None, file.sha256)


def _python_mark() -> dict | None:
    """What was written next to the packages, or None for a Python that was not made here."""
    mark = home() / "venv" / "oniflow.json"
    return _read(mark) if mark.is_file() else None


def have_python() -> bool:
    if not (home() / "venv" / "Scripts" / "python.exe").is_file():
        return False
    mark = _python_mark()
    return mark is None or mark.get("packages") == PYTHON_KEY


def missing(part: str) -> list[File | Package]:
    """What has to be downloaded for "base", "translate" or "lyrics"."""
    files: list[File | Package] = [file for file in FILES[part] if not have(file)]
    return [*([] if part != "base" or have_python() else PACKAGES), *files]


def ready(part: str) -> bool:
    return not missing(part)


def removable(part: str) -> bool:
    """Whether remove() has something to delete."""
    ours = _ours()
    others = {file for name in FILES if name != part and _started(name) for file in FILES[name]}
    return (
        any(file.place in ours and file not in others or _download_of(file).is_file() for file in FILES[part])
        or part == "base" and (_python_mark() is not None or any(_download_of(p).is_file() for p in PACKAGES))
    )


def _started(part: str) -> bool:
    return any(file.place in _ours() for file in FILES[part] if not file.place.endswith("/"))


def unsupported(name: str, capability: str, runtime: Path) -> str:
    """Why OniCaption cannot be used on this PC, or nothing."""
    if not capability:
        return ("OniCaption needs an NVIDIA GeForce GTX 16-series, RTX 20-series or newer card. Its speech "
                "recognition runs on NVIDIA's CUDA, which AMD and Intel cards do not have.")
    if float(capability) < LOWEST_CARD:
        return (f"Not supported: {name}. OniCaption needs an NVIDIA GeForce GTX 16-series, RTX 20-series or newer "
                "card for now: it was not tried on older ones yet.")
    version = _read_torch(runtime)
    if version != TORCH:
        return (f"OniCaption needs PyTorch {TORCH}, but this Oniflow has {version or 'none'}. "
                "Run Oniflow Setup again, so that it installs the version for this card.")
    return ""


def _read_torch(runtime: Path) -> str:
    try:
        text = (runtime / "Lib" / "site-packages" / "torch" / "version.py").read_text(encoding="utf-8")
        return text.split("__version__ = '", 1)[1].split("'", 1)[0]
    except (OSError, IndexError):
        return ""


# --- The folder for the models -------------------------------------------------------
def models_folder() -> Path:
    """Where the models really are. The panel always looks in ~/.katapas/models, which can be a link."""
    models = home() / "models"
    try:
        return Path(os.readlink(models).removeprefix("\\\\?\\"))
    except OSError:
        return models


def can_choose_folder() -> bool:
    models = home() / "models"
    return not os.path.lexists(models) or models.is_dir() and not any(models.iterdir())


def check_folder(folder: Path) -> str:
    """Why the models cannot be kept in this folder, or nothing."""
    drive = folder.drive + "\\"
    if not folder.is_dir() or folder.drive.startswith("\\\\"):
        return "Choose a folder on a drive of this PC."
    kernel = ctypes.WinDLL("kernel32")
    if kernel.GetDriveTypeW(ctypes.c_wchar_p(drive)) != 3:  # DRIVE_FIXED
        return f"{folder.drive} is a network or removable drive. Choose one that is always there."
    system = ctypes.create_unicode_buffer(32)
    kernel.GetVolumeInformationW(ctypes.c_wchar_p(drive), None, 0, None, None, None, system, 32)
    if system.value.upper().startswith("FAT"):
        return f"{folder.drive} is formatted as {system.value}, which cannot hold files of this size."
    return ""


def use_folder(folder: Path | None) -> None:
    """Keeps the models in a folder of their own in this one; None for the usual place."""
    import _winapi

    if not can_choose_folder():
        raise OSError("The models are already in " + str(models_folder()))
    models = home() / "models"
    if os.path.lexists(models):
        before = models_folder()
        os.rmdir(models)  # empty, or only a link
        _remove_empty(before)
    if folder:
        target = folder / MODELS_NAME
        target.mkdir(exist_ok=True)
        home().mkdir(parents=True, exist_ok=True)
        _winapi.CreateJunction(str(target), str(models))


def _name(file: File | Package) -> str:
    return file.place if isinstance(file, File) else file.url.rsplit("/", 1)[1]


# --- Download --------------------------------------------------------------------------
def _real_parent(path: Path) -> Path:
    while not path.exists():
        path = path.parent
    return path


def _check_space(files: list[File | Package], log) -> None:
    needed: dict[int, list] = {}

    def add(path: Path, size: int) -> None:
        folder = _real_parent(path)
        needed.setdefault(os.stat(folder).st_dev, [folder, SPARE])[1] += size

    for file in files:
        part = _download_of(file)
        add(part, file.size - (part.stat().st_size if part.is_file() else 0))
        if isinstance(file, File) and file.place.endswith("/"):
            add(home(), LLAMA_SIZE)
    if any(isinstance(file, Package) for file in files):
        add(home(), PYTHON_SIZE)
    for folder, size in needed.values():
        free, drive = shutil.disk_usage(folder).free, Path(os.path.realpath(folder)).drive
        log(f"{drive} {free / 1e9:.1f} GB free, {size / 1e9:.1f} GB needed")
        if free < size:
            raise OSError(f"There is not enough space on {drive} ({size / 1e9:.1f} GB needed).")


def _fetch(file: File | Package, connect, progress, cancelled: threading.Event, log) -> Path:
    """Downloads a file, going on where an earlier download stopped. progress gets its bytes so far."""
    part = _download_of(file)
    part.parent.mkdir(parents=True, exist_ok=True)
    if part.is_file() and part.stat().st_size > file.size:
        part.unlink()
    digest, received, failures = hashlib.sha256(), 0, 0
    with part.open("a+b") as handle:
        handle.seek(0)
        while data := handle.read(4 * 1024 * 1024):
            if cancelled.is_set():
                raise Cancelled
            digest.update(data)
            received += len(data)
            progress(received)
        while received < file.size:
            request = urllib.request.Request(file.url, headers={
                "User-Agent": "Oniflow", "Range": f"bytes={received}-", "Accept-Encoding": "identity"})
            try:
                with connect(request) as response:
                    if response.status != 206 and received:
                        # This server sends the whole file again.
                        handle.truncate(0)
                        digest, received = hashlib.sha256(), 0
                    while data := response.read(256 * 1024):
                        if cancelled.is_set():
                            raise Cancelled
                        received += len(data)
                        if received > file.size:
                            break
                        digest.update(data)
                        handle.write(data)
                        failures = 0
                        progress(received)
                if received < file.size:
                    raise ConnectionError("The connection was closed too early.")
            except (OSError, http.client.HTTPException) as exc:
                log(f"{_name(file)}: {type(exc).__name__}: {exc}, at {received / 1e6:.0f} MB")
                gone = isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 404, 410)
                failures += 1
                if gone or failures > 6 or getattr(exc, "errno", None) == errno.ENOSPC:
                    raise
                if cancelled.wait(2 * failures):
                    raise Cancelled from None
    if received != file.size or digest.hexdigest() != file.sha256:
        part.unlink()
        raise ValueError(f"{_name(file)} was damaged during the download. Try again.")
    return part


def _check_own(file: File | Package) -> None:
    if isinstance(file, Package):
        path, own = home() / "venv", _python_mark() is not None
    else:
        path, own = path_of(file.place), file.place in _ours()
    if path.exists() and not own:
        raise OSError(f"{path} is already there, but not from Oniflow. Move it away and try again.")


def _delete_folder(folder: Path, new: Path | None = None) -> None:
    """Deletes a folder and puts the new one in its place. Nothing changes while it is in use."""
    old = folder.with_name(folder.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if folder.exists():
        try:
            folder.rename(old)
        except OSError:
            raise OSError("OniCaption is in use. Close After Effects and try again.") from None
    if new:
        new.rename(folder)
    shutil.rmtree(old, ignore_errors=True)


def _unpack(archive: Path, folder: Path, inside: str = "") -> None:
    """Unpacks a wheel or a zip, or one folder of a source package."""
    def save(name: PurePosixPath, source) -> None:
        if name.is_absolute() or ".." in name.parts or ":" in str(name) or "\\" in str(name):
            raise ValueError(f"{archive.name} holds an unsafe path.")
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with source, target.open("wb") as handle:
            shutil.copyfileobj(source, handle, 1024 * 1024)

    if inside:
        package = PurePosixPath(inside)
        with tarfile.open(archive) as tar:
            for member in tar:
                name = PurePosixPath(*PurePosixPath(member.name).parts[1:])  # without "name-version"
                if not member.isfile():
                    continue
                if name.is_relative_to(package):
                    save(name.relative_to(package.parent), tar.extractfile(member))
                elif len(name.parts) == 1 and name.name.upper().startswith("LICENSE"):
                    save(PurePosixPath(package.name) / name, tar.extractfile(member))
        return
    with zipfile.ZipFile(archive) as package:
        for info in package.infolist():
            name = PurePosixPath(info.filename)
            if info.is_dir():
                continue
            if name.parts[0].endswith(".data"):
                if name.parts[1] not in ("purelib", "platlib"):
                    continue  # programs for the command line
                name = PurePosixPath(*name.parts[2:])
            save(name, package.open(info))


def _connect_python(venv: Path, runtime: Path) -> None:
    text = f"home = {runtime}\ninclude-system-site-packages = false\nversion = {sys.version.split()[0]}\n"
    (venv / "pyvenv.cfg").write_text(text, encoding="utf-8")


def _python_problem(venv: Path) -> str:
    """Why the packages of the engine cannot be loaded, or nothing."""
    check = subprocess.run(
        [str(venv / "Scripts" / "python.exe"), "-c",
         "import torch, torchaudio, faster_whisper, demucs.apply, demucs.states, einops, budoux, cutlet, jaconv, mojimoji"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
    )
    return (check.stderr.strip().splitlines() or [f"code {check.returncode}"])[-1] if check.returncode else ""


def _check_all(part: str, progress, cancelled: threading.Event, log) -> None:
    """Reads every file that is there, so that install() downloads the damaged ones again."""
    files = [file for file in FILES[part] if have(file)]
    total, done = sum(file.size for file in files), 0
    for file in files:
        own = file.place in _ours()
        if file.place.endswith("/"):
            if own:
                _remember(file.place, "check")  # small: unpacked again instead
            done += file.size
            continue
        digest = hashlib.sha256()
        with path_of(file.place).open("rb") as handle:
            while data := handle.read(4 * 1024 * 1024):
                if cancelled.is_set():
                    raise Cancelled
                digest.update(data)
                done += len(data)
                progress(done, total, "Checking")
        if digest.hexdigest() != file.sha256:
            log(f"{file.place} is damaged")
            if not own:
                raise OSError(f"{path_of(file.place)} is damaged, but not from Oniflow. Move it away and try again.")
            _remember(file.place, "damaged")
    if part == "base" and have_python() and (reason := _python_problem(home() / "venv")):
        log(f"Python: {reason}")
        if _python_mark() is None:
            raise OSError(f"{home() / 'venv'} does not work, but it is not from Oniflow: {reason}")
        _write(home() / "venv" / "oniflow.json", {"packages": "damaged"})


def _make_python(archives: list[Path], runtime: Path, launcher: Path) -> None:
    venv = home() / "venv"
    new = home() / "venv.new"
    shutil.rmtree(new, ignore_errors=True)
    packages = new / "Lib" / "site-packages"
    packages.mkdir(parents=True)
    (new / "Scripts").mkdir()
    shutil.copyfile(launcher, new / "Scripts" / "python.exe")
    _connect_python(new, runtime)
    # Oniflow's own packages come after these. Not with include-system-site-packages: that would also
    # let in what the user installed for another Python 3.10, before Oniflow's.
    (packages / "oniflow.pth").write_text(
        'import os, sys; sys.path.append(os.path.join(sys.base_prefix, "Lib", "site-packages"))\n', encoding="ascii")
    for package, archive in zip(PACKAGES, archives):
        _unpack(archive, packages, package.inside)
    if reason := _python_problem(new):
        shutil.rmtree(new, ignore_errors=True)
        raise OSError(f"The engine does not start on this PC: {reason}")
    _write(new / "oniflow.json", {"packages": PYTHON_KEY})
    _delete_folder(venv, new)


@contextlib.contextmanager
def _only_one():
    """Two Oniflow windows must not download into the same files."""
    import msvcrt

    home().mkdir(parents=True, exist_ok=True)
    with (home() / "oniflow.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise OSError("Another Oniflow window is already downloading OniCaption.") from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def install(part: str, connect, progress, cancelled: threading.Event, runtime: Path, launcher: Path,
            log=lambda text: None, repair: bool = False) -> None:
    """Downloads what is missing. What was downloaded is kept when it stops halfway.

    connect opens a urllib request. progress gets the bytes so far, all bytes, and what is being done.
    repair: first looks whether the files that are there are whole, and the packages can be loaded."""
    with _only_one():
        if os.path.lexists(home() / "models") and not (home() / "models").exists():
            raise OSError(f"The folder for the models cannot be reached: {models_folder()}")
        if repair:
            reconnect(runtime)
            _check_all(part, progress, cancelled, log)
        files = missing(part)
        for file in files:
            _check_own(file)
        log(f"{len(files)} files to download, {sum(file.size for file in files) / 1e9:.2f} GB")
        if not files:
            return
        _check_space(files, log)
        total, done, archives = sum(file.size for file in files), 0, []
        for file in files:
            try:
                fetched = _fetch(file, connect, lambda now: progress(done + now, total, "Downloading"), cancelled, log)
            except Cancelled:
                raise
            except Exception:
                free = shutil.disk_usage(_real_parent(_download_of(file))).free
                log(f"{_name(file)} failed; {free / 1e9:.1f} GB free")
                raise
            log(f"{_name(file)} downloaded")
            done += file.size
            if isinstance(file, Package):
                archives.append(fetched)
                if len(archives) == len(PACKAGES):
                    progress(done, total, "Setting up")
                    _make_python(archives, runtime, launcher)
                    log("Python is set up")
                    for archive in archives:
                        archive.unlink(missing_ok=True)
            elif file.place.endswith("/"):
                target = path_of(file.place)
                new = target.with_name(target.name + ".new")
                shutil.rmtree(new, ignore_errors=True)
                _unpack(fetched, new)
                _delete_folder(target, new)
                _remember(file.place, file.sha256)
                fetched.unlink()
            else:
                # Remembered first: a file that is there but not remembered would count as the user's.
                _remember(file.place, file.sha256)
                os.replace(fetched, path_of(file.place))
        with contextlib.suppress(OSError):
            (home() / "downloads").rmdir()


def reconnect(runtime: Path) -> bool:
    """Points the panel's Python to this Oniflow, after it was moved. True if that was needed."""
    venv = home() / "venv"
    if _python_mark() is None:
        return False
    try:
        if f"home = {runtime}\n" in (venv / "pyvenv.cfg").read_text(encoding="utf-8"):
            return False
    except OSError:
        pass
    _connect_python(venv, runtime)
    return True


def remove(part: str) -> None:
    """Deletes what was downloaded for this part, except what another part still uses."""
    with _only_one():
        ours = _ours()
        kept = {file for name in FILES if name != part and _started(name) for file in FILES[name]}
        for file in FILES[part]:
            _download_of(file).unlink(missing_ok=True)
            if file.place not in ours or file in kept:
                continue
            path = path_of(file.place)
            if file.place.endswith("/"):
                _delete_folder(path)
            else:
                path.unlink(missing_ok=True)
                _remove_empty(path.parent)
            _remember(file.place, None)
        if part == "base":
            for package in PACKAGES:
                _download_of(package).unlink(missing_ok=True)
            shutil.rmtree(home() / "venv.new", ignore_errors=True)
            if _python_mark() is not None:
                _delete_folder(home() / "venv")
        _remove_empty(home() / "downloads")
        models = home() / "models"
        if models.is_dir() and not any(models.iterdir()):
            target = models_folder()
            models.rmdir()  # only the link, if it is one
            _remove_empty(target)


def _remove_empty(folder: Path) -> None:
    with contextlib.suppress(OSError):  # not empty, or not there
        folder.rmdir()
