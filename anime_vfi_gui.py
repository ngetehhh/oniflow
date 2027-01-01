#!/usr/bin/env python3
"""Commercial-style desktop interface for Oniflow."""

from __future__ import annotations

import queue
import re
import json
import os
import ctypes
import functools
import hashlib
import http.client
import shutil
import ssl
import struct
import subprocess
import sys
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
import zlib
from datetime import date, datetime, timedelta, timezone
from dataclasses import dataclass
from ctypes import wintypes
from pathlib import Path
from typing import NamedTuple
import tkinter
from tkinter import PhotoImage, filedialog, messagebox

import customtkinter as ctk
from PIL import Image
from tkinterdnd2 import DND_FILES, TkinterDnD

from anime_vfi import (
    check_upscale,
    PipelineError, available_backends, backend_label, load_config, probe_video, remove_abandoned_temp,
)
import onicaption
from offline_license import device_id as offline_device_id, verify_license
from runtime_security import verify_integrity, verify_runtime_access


ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
APP_DATA_ROOT = Path(os.environ.get("LOCALAPPDATA", ROOT)) / "Oniflow"
PREVIEW_DIR = APP_DATA_ROOT / "preview"
SETTINGS_PATH = APP_DATA_ROOT / "user_settings.json"
ACCESS_PATH = APP_DATA_ROOT / "access.json"
ACTIVATION_CONFIG_PATH = ROOT / "activation_config.json"
UPDATE_CONFIG_PATH = ROOT / "update_config.json"
OFFLINE_LICENSE_PATH = APP_DATA_ROOT / "license.json"
OFFLINE_PUBLIC_KEY_PATH = ROOT / "assets" / "offline-license-public.json"
LEGACY_SETTINGS_PATH = ROOT / "user_settings.json"
BASE_CONFIG_PATH = ROOT / "config.json"
VIDEO_EXTENSIONS = {".avi", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".ts", ".webm"}
PROGRESS_RE = re.compile(r"VFI_PROGRESS\s+(\d+)\s+(\d+)")
PATCH_ASSET_RE = re.compile(r"^Oniflow-Patch-(?P<from>.+)-to-(?P<to>.+)\.zip$", re.IGNORECASE)
OUTPUT_FORMATS = ["MP4", "MKV", "MOV"]
# Multipliers of the source frame rate; "Custom" asks for an exact output FPS.
FRAME_RATE_CHOICES = ["2x", "4x", "6x", "8x", "10x"]
CUSTOM_FRAME_RATE = "Custom"
LEGACY_SCENE_THRESHOLD = 0.32
MAX_CUSTOM_FPS = 1000.0
DEFAULT_SETTINGS = {
    "video_codec": "AV1",
    "quality_value": "Balanced (CQ 18)",
    "bit_depth": "10-bit",
    "audio_mode": "Keep Audio",
    "preserve_metadata": True,
    "preserve_subtitles": True,
    "scene_protection": True,
    "held_frame_protection": True,
    "scene_threshold": 0.12,
    "static_threshold": 0.002,
    "temp_dir": "",
    "delete_cache": True,
    "mixed_precision": True,
    "tensorrt": False,
    "uhd_mode": "Auto (Recommended)",
    "open_output": False,
    "notify_complete": True,
    "confirm_exit": True,
    "save_logs": True,
    "auto_check_updates": True,
    "update_check_interval_hours": 24,
    "last_update_check": "",
    "discord_activity": True,
    "gpu_usage_limit": "100%",
    "default_backend": "GMFSS",
    "default_multiplier": "2x",
    "default_interpolation_quality": "Normal",
    "default_output_format": "MP4",
    "default_slow_motion": "Off",
    "default_duplicate_frames": "Off",
    "default_upscale": "Off",
    "theme_color": "#080c17",
    "bg_mode": "color",  # color | image | video
    "bg_texture": "none",  # none | grunge | contour | crystal (with a colour)
    "bg_image": "",
    "bg_video": "",
    "bg_effect": "blur",  # none | blur | glass (with a picture or video)
    "bg_amount": 40,
    "bg_dim": 35,
}
APP_VERSION = "0.9.41-beta"
UPDATE_REQUEST_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": f"Oniflow/{APP_VERSION}",
}
# Public number of the application "Oniflow" on discord.com/developers. Its name is what Discord shows.
DISCORD_APP_ID = "1586270911575761008"
DISCORD_LOGO = "https://raw.githubusercontent.com/ngetehhh/oniflow/main/assets/oniflow-logo.png"
ACCESS_FEATURE_ENABLED = False
OFFLINE_LICENSE_REQUIRED = True
FREE_DAILY_CLIP_LIMIT = 15
REDEEM_CODE_DAYS = {
    "ONIFLOW-BETA-30D": 30,
}


def version_key(value: str) -> tuple[int, ...]:
    main = value.strip().lower().removeprefix("v").split("-", 1)[0]
    return tuple(int(part) for part in main.split(".") if part.isdigit())


def update_is_newer(latest: str, current: str = APP_VERSION) -> bool:
    return version_key(latest) > version_key(current)


@functools.lru_cache(maxsize=1)
def https_context() -> ssl.SSLContext:
    """Trust the Windows certificate store plus certifi's root list.

    Python only sees root certificates that Windows has already installed, and
    Windows adds some (such as Let's Encrypt's ISRG Root X1, used by GitHub's
    download server) only after a browser needs them. Without certifi those PCs
    fail every update download with CERTIFICATE_VERIFY_FAILED.
    """
    context = ssl.create_default_context()
    try:
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    except (ImportError, OSError, ssl.SSLError):
        pass
    return context


def parse_iso_datetime(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def load_update_config(path: Path = UPDATE_CONFIG_PATH) -> dict[str, str]:
    if not path.is_file():
        return {"manifest_url": "", "release_api_url": "", "channel": "beta"}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "manifest_url": str(data.get("manifest_url", "")).strip(),
        "release_api_url": str(data.get("release_api_url", "")).strip(),
        "channel": str(data.get("channel", "beta")).strip() or "beta",
    }


def fetch_update_manifest(manifest_url: str, timeout: int = 12) -> dict[str, str]:
    request = urllib.request.Request(manifest_url, headers=UPDATE_REQUEST_HEADERS)
    with urllib.request.urlopen(request, timeout=timeout, context=https_context()) as response:
        data = json.loads(response.read().decode("utf-8-sig"))
    return update_from_manifest(data)


def update_from_manifest(data: dict, current_version: str | None = None) -> dict[str, str]:
    """Read an update.json manifest and pick the patch made for the running version.

    "patches" lists one patch per older version, so the manifest still offers a
    small patch to anyone a few versions behind. The single "patch" entry is
    kept for Oniflow 0.9.19 and older, which only read that one.
    """
    current_version = current_version or APP_VERSION
    update = {
        "latest_version": str(data["latest_version"]).strip(),
        "download_url": str(data["download_url"]).strip(),
        "sha256": str(data["sha256"]).strip().upper(),
        "release_notes": str(data.get("release_notes", "")).strip(),
    }
    patches = [entry for entry in data.get("patches") or [] if isinstance(entry, dict)]
    if isinstance(data.get("patch"), dict):
        patches.append(data["patch"])
    for patch in patches:
        from_version = str(patch.get("from_version", "")).strip()
        url = str(patch.get("download_url", "")).strip()
        sha256 = str(patch.get("sha256", "")).strip().upper()
        if from_version.lower() == current_version.lower() and url and sha256:
            update.update({
                "update_kind": "patch",
                "patch_from_version": from_version,
                "patch_url": url,
                "patch_sha256": sha256,
            })
            break
    return update


def fetch_github_release_update(release_api_url: str, channel: str = "beta", timeout: int = 12) -> dict[str, str]:
    request = urllib.request.Request(release_api_url, headers=UPDATE_REQUEST_HEADERS)
    with urllib.request.urlopen(request, timeout=timeout, context=https_context()) as response:
        releases = json.loads(response.read().decode("utf-8"))
    allow_prerelease = channel.lower() == "beta"
    for release in releases:
        if release.get("draft"):
            continue
        if release.get("prerelease") and not allow_prerelease:
            continue
        tag = str(release.get("tag_name", "")).strip()
        version = tag.removeprefix("v")
        assets = release.get("assets") or []
        installer = next(
            (
                asset for asset in assets
                if str(asset.get("name", "")).lower().startswith("oniflow-setup-")
                and str(asset.get("name", "")).lower().endswith(".exe")
            ),
            None,
        )
        if not version or not installer:
            continue
        digest = str(installer.get("digest", "")).strip()
        if not digest.lower().startswith("sha256:"):
            continue
        update = {
            "latest_version": version,
            "download_url": str(installer["browser_download_url"]).strip(),
            "sha256": digest.split(":", 1)[1].strip().upper(),
            "release_notes": str(release.get("body", "")).strip(),
        }
        patch = compatible_patch_asset(assets, APP_VERSION, version)
        if patch:
            patch_digest = str(patch.get("digest", "")).strip()
            if patch_digest.lower().startswith("sha256:"):
                update.update({
                    "update_kind": "patch",
                    "patch_from_version": APP_VERSION,
                    "patch_url": str(patch["browser_download_url"]).strip(),
                    "patch_sha256": patch_digest.split(":", 1)[1].strip().upper(),
                })
        return update
    raise RuntimeError("No compatible Oniflow update release was found.")


def compatible_patch_asset(assets: list[dict[str, object]], current_version: str, latest_version: str) -> dict[str, object] | None:
    for asset in assets:
        name = str(asset.get("name", "")).strip()
        match = PATCH_ASSET_RE.match(name)
        if not match:
            continue
        if match.group("from").lower() == current_version.lower() and match.group("to").lower() == latest_version.lower():
            return asset
    return None


def friendly_update_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
        return (
            "GitHub is temporarily limiting update checks. "
            "Please wait a few minutes, then try Check for Updates again."
        )
    return str(exc)


def download_update_installer(update: dict[str, str], output_dir: Path, progress_callback=None) -> Path:
    return download_update_file(update["download_url"], update["sha256"], output_dir, "Oniflow-Update.exe", progress_callback)


def download_update_patch(update: dict[str, str], output_dir: Path, progress_callback=None) -> Path:
    target = download_update_file(
        update["patch_url"], update["patch_sha256"], output_dir, "Oniflow-Patch.zip", progress_callback
    )
    validate_update_zip(target)
    return target


def download_update_file(
    download_url: str,
    expected_sha256: str,
    output_dir: Path,
    fallback_filename: str,
    progress_callback=None,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = Path(urllib.parse.urlparse(download_url).path).name or fallback_filename
    target = output_dir / filename
    digest = hashlib.sha256()
    with urllib.request.urlopen(download_url, timeout=30, context=https_context()) as response, target.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        last_report = 0.0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            handle.write(chunk)
            downloaded += len(chunk)
            now = time.monotonic()
            if progress_callback and (now - last_report >= 0.5 or (total and downloaded >= total)):
                progress_callback(downloaded, total)
                last_report = now
    actual = digest.hexdigest().upper()
    expected = expected_sha256.upper()
    if actual != expected:
        target.unlink(missing_ok=True)
        raise ValueError(f"Downloaded update checksum mismatch. Expected {expected}, got {actual}.")
    return target


def validate_update_zip(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = member.filename.replace("\\", "/")
            if not name or name.startswith("/") or name.startswith("../") or "/../" in name:
                raise ValueError(f"Update patch contains an unsafe path: {member.filename}")


def normalize_access_state(state: dict[str, object] | None = None) -> dict[str, object]:
    today = date.today().isoformat()
    normalized = {
        "usage_date": today,
        "clips_used": 0,
        "pro_until": "",
        "redeemed_codes": [],
        "server_token": "",
    }
    if state:
        normalized.update(state)
    if normalized["usage_date"] != today:
        normalized["usage_date"] = today
        normalized["clips_used"] = 0
    normalized["clips_used"] = max(0, int(normalized["clips_used"]))
    normalized["redeemed_codes"] = list(normalized.get("redeemed_codes", []))
    return normalized


def pro_expiry(state: dict[str, object]) -> datetime | None:
    value = str(state.get("pro_until", "")).strip()
    if not value:
        return None
    try:
        expiry = datetime.fromisoformat(value)
        return expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_pro_access(state: dict[str, object]) -> bool:
    expiry = pro_expiry(state)
    return bool(expiry and expiry > datetime.now(timezone.utc))


def redeem_access_code(state: dict[str, object], code: str) -> tuple[dict[str, object], str]:
    normalized_code = code.strip().upper()
    days = REDEEM_CODE_DAYS.get(normalized_code)
    if not days:
        raise ValueError("The access code is invalid.")
    code_hash = hashlib.sha256(normalized_code.encode("utf-8")).hexdigest()
    redeemed = list(state.get("redeemed_codes", []))
    if code_hash in redeemed:
        raise ValueError("This access code has already been redeemed on this computer.")
    now = datetime.now(timezone.utc)
    current_expiry = pro_expiry(state)
    start = current_expiry if current_expiry and current_expiry > now else now
    expiry = start + timedelta(days=days)
    updated = normalize_access_state(state)
    updated["pro_until"] = expiry.isoformat()
    updated["redeemed_codes"] = [*redeemed, code_hash]
    return updated, expiry.astimezone().strftime("%B %d, %Y")


@dataclass
class QueueItem:
    path: Path
    status: str = "Queued"


def format_output_fps(fps: float) -> str:
    rounded = round(fps)
    if abs(fps - rounded) < 0.001:
        return str(rounded)
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def output_extension(output_format: str) -> str:
    return output_format.lower()


def frame_rate_target(choice: str, input_fps: float) -> float:
    """Output FPS for a Frame Rate choice such as "4x" or "60 fps"."""
    if choice.endswith("fps"):
        return float(choice.removesuffix("fps"))
    return input_fps * int(choice.removesuffix("x"))


def custom_frame_rate_choice(text: str) -> str:
    """Turn the Custom FPS box into a choice such as "59.94 fps"."""
    try:
        fps = float(text.strip().replace(",", "."))
    except ValueError:
        raise ValueError("Enter the custom frame rate as a number, for example 60 or 59.94.") from None
    if not 1 < fps <= MAX_CUSTOM_FPS:
        raise ValueError(f"Custom frame rate must be between 1 and {MAX_CUSTOM_FPS:g} fps.")
    return f"{format_output_fps(fps)} fps"


def frame_rate_arguments(choice: str) -> list[str]:
    if choice.endswith("fps"):
        return ["--fps", choice.removesuffix("fps").strip()]
    return ["--multiplier", choice.removesuffix("x")]


UHD_MODES = {"Auto (Recommended)": "auto", "Full Resolution": "full", "Memory Saver": "memory"}
GPU_THROTTLE_MS = {"100%": 0, "80%": 5, "60%": 15, "40%": 30}
DUPLICATE_FRAME_MODES = {"Off": "off", "Auto": "auto", "Strong": "strong"}
UPSCALE_FACTORS = {"Off": "1", "2x": "2", "4x": "4"}
UPSCALE_RE = re.compile(r"VFI_UPSCALE\s+(\d+)\s+(\d+)")
PREVIEW_SECONDS = 2.0
QUALITY_SCALES = {"Fast": "0.5", "Normal": "0.75", "Quality": "1.0"}


def split_model_label(label: str) -> tuple[str, str]:
    """"RIFE 4.25" -> ("RIFE", "4.25"); models without versions -> ("GMFSS", "")."""
    family, _, version = label.partition(" ")
    return (family, version) if family == "RIFE" and version else (label, "")


def join_model_label(family: str, version: str) -> str:
    return f"{family} {version}" if family == "RIFE" and version else family


# Colour themes, the same as the After Effects panel's: a plain background with one soft glow,
# and the surfaces and accent in the same colour. name: (background, glow, accent stops, field, line)
THEME_PRESETS = {
    "Oniflow": ("#080c17", "#6d5dfc", ("#6d5dfc", "#3b82f6", "#22d3ee"), "#0f1729", "#1f2c47"),
    "Midnight": ("#0a0a0d", "#8b7cf6", ("#7c6cf0", "#a78bfa"), "#141418", "#26262e"),
    "Graphite": ("#16181c", "#cbd5e1", ("#64748b", "#94a3b8"), "#1f2228", "#30343c"),
    "Indigo": ("#120e2e", "#a855f7", ("#8b5cf6", "#d946ef"), "#1c1640", "#2e2560"),
    "Ocean": ("#05202c", "#22d3ee", ("#0891b2", "#22d3ee"), "#0b2c3a", "#134457"),
    "Forest": ("#081d14", "#34d399", ("#059669", "#34d399"), "#0f2a1e", "#1a4030"),
    "Wine": ("#220a16", "#fb7185", ("#e11d48", "#fb7185"), "#311221", "#4a1d33"),
    "Amber": ("#1f1406", "#f59e0b", ("#d97706", "#f59e0b"), "#2c1e0c", "#463013"),
}
DEFAULT_THEME_COLOR = THEME_PRESETS["Oniflow"][0]
# The app is drawn in the Oniflow palette; a theme swaps these colours for its own.
THEME_SURFACES = (
    "#070b14", "#090d18", "#0b1120", "#0e1525", "#101728", "#111a2e", "#162238", "#18243a",
    "#1b2940", "#263552", "#273449", "#273b59", "#334155", "#475569",
)
THEME_COLOR_OPTIONS = (
    "fg_color", "border_color", "hover_color", "button_color", "button_hover_color", "progress_color",
    "text_color", "dropdown_fg_color", "dropdown_hover_color", "scrollbar_button_color",
    "scrollbar_button_hover_color", "selected_color", "selected_hover_color", "unselected_color",
    "unselected_hover_color", "segmented_button_fg_color", "segmented_button_selected_color",
    "segmented_button_selected_hover_color", "segmented_button_unselected_color",
    "segmented_button_unselected_hover_color",
)


def _rgb(color: str) -> tuple[int, int, int]:
    value = int(color.lstrip("#")[:6], 16)
    return (value >> 16) & 255, (value >> 8) & 255, value & 255


def _hex(values) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in values)


def mix_color(color: str, other: str, amount: float) -> str:
    a, b = _rgb(color), _rgb(other)
    return _hex(a[i] + (b[i] - a[i]) * amount for i in range(3))


def _luma(color: str) -> float:
    r, g, b = _rgb(color)
    return 0.299 * r + 0.587 * g + 0.114 * b


def bright_color(color: str, lightness: float) -> str:
    """The same hue as a bright accent: saturation at least 60% at the given lightness."""
    import colorsys

    r, g, b = (v / 255 for v in _rgb(color))
    hue, _, saturation = colorsys.rgb_to_hls(r, g, b)
    if max(r, g, b) == min(r, g, b):
        saturation = 0.0
    else:
        saturation = max(saturation, 0.6)
    return _hex(v * 255 for v in colorsys.hls_to_rgb(hue, lightness, saturation))


def theme_parts(color: str) -> tuple[str, str, tuple[str, ...], str, str]:
    """A preset's colours, or a custom colour's, worked out the same way as the panel does."""
    color = color.lower()
    for preset in THEME_PRESETS.values():
        if preset[0] == color:
            return preset
    return (
        color,
        bright_color(color, 0.62),
        (bright_color(color, 0.48), bright_color(color, 0.66)),
        mix_color(color, "#ffffff", 0.05),
        mix_color(color, "#ffffff", 0.13),
    )


def theme_color_map(color: str) -> dict[str, str]:
    """Oniflow palette colour -> the theme's colour. Empty for the Oniflow theme itself."""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color or "") or color.lower() == DEFAULT_THEME_COLOR:
        return {}
    background, _, accents, _, line = theme_parts(color)
    base_dark, base_line = _luma("#090d18"), _luma("#263552")
    mapping = {}
    for old in THEME_SURFACES:
        step = (_luma(old) - base_dark) / (base_line - base_dark)
        if step < 0:
            mapping[old] = mix_color(background, "#000000", min(1.0, -step))
        elif step <= 1:
            mapping[old] = mix_color(background, line, step)
        else:
            mapping[old] = mix_color(line, "#ffffff", min(0.6, (step - 1) * 0.18))
    # Filled controls carry white text, so they take the deepest accent stop.
    accent, last = accents[0], accents[-1]
    mapping.update({
        "#287bb5": accent,
        "#3292d0": mix_color(accent, "#ffffff", 0.15),
        "#1d5f8c": mix_color(accent, "#000000", 0.3),
        "#1f6aa5": accent,
        "#144870": mix_color(accent, "#000000", 0.3),
        "#2563eb": accent,
        "#1d4ed8": mix_color(accent, "#000000", 0.15),
        "#38bdf8": mix_color(last, "#ffffff", 0.35),
        "#dbeafe": mix_color(last, "#ffffff", 0.8),
    })
    return mapping


def apply_theme_tree(widget, mapping: dict[str, str]) -> None:
    """Recolour a window and everything in it. Each widget keeps its Oniflow colours, so
    themes can be switched any number of times."""
    base = getattr(widget, "_oniflow_theme_base", None)
    if base is None:
        base = {}
        for option in THEME_COLOR_OPTIONS:
            try:
                value = widget.cget(option)
            except Exception:
                continue
            if isinstance(value, (list, tuple)) and len(value) == 2:
                value = value[1]  # CustomTkinter's (light, dark) pair; Oniflow is always dark
            if isinstance(value, str) and value.lower() in THEME_ALL_COLORS:
                base[option] = value.lower()
        try:
            widget._oniflow_theme_base = base
        except Exception:
            pass
    # Only touch what changes: every configure repaints the widget, which is slow in CustomTkinter.
    applied = getattr(widget, "_oniflow_theme_applied", None) or base
    wanted = {option: mapping.get(value, value) for option, value in base.items()}
    changes = {option: value for option, value in wanted.items() if applied.get(option) != value}
    if base:
        try:
            widget._oniflow_theme_applied = wanted
        except Exception:
            pass
    if changes:
        try:
            widget.configure(**changes)
        except Exception:
            for option, value in changes.items():
                try:
                    widget.configure(**{option: value})
                except Exception:
                    pass
    if isinstance(widget, ctk.CTkScrollableFrame):
        # Its colour lives on an outer frame (recoloured above); this repaints the canvas too.
        widget.configure(fg_color=widget._parent_frame.cget("fg_color"))
    children = list(widget.winfo_children())
    tab_buttons = getattr(widget, "_segmented_button", None)  # a tab view's buttons are not its children
    if tab_buttons is not None and tab_buttons not in children:
        children.append(tab_buttons)
    for child in children:
        apply_theme_tree(child, mapping)


THEME_ALL_COLORS = frozenset(THEME_SURFACES) | {
    "#287bb5", "#3292d0", "#1d5f8c", "#1f6aa5", "#144870", "#2563eb", "#1d4ed8", "#38bdf8", "#dbeafe",
    "#64748b",
}


# ---------- Window background: a colour with a texture, a picture or a video ----------
#
# Tk draws every frame opaque, so the background lives in a borderless window kept right behind
# Oniflow's main window. The main window's own background colour becomes see-through (a colour
# key) and, over a picture or video, the whole window is slightly see-through as well.

BACKDROP_KEY = "#010203"  # never used by a widget; these pixels show the backdrop window
BACKDROP_TEXTURES = ("none", "grunge", "contour", "crystal")
BACKDROP_EFFECTS = ("none", "blur", "glass")
MEDIA_THEME_COLOR = THEME_PRESETS["Graphite"][0]  # pictures come in every colour: stay neutral


def media_theme_map() -> dict[str, str]:
    """Colours over a picture or video: neutral like Graphite, but the panels are darker glass and
    the small labels lighter, so text stays readable over bright pictures."""
    mapping = theme_color_map(MEDIA_THEME_COLOR)
    for old in THEME_SURFACES:
        mapping[old] = mix_color(mapping[old], "#000000", 0.4)
    accent = "#6f7b8e"  # the selected choice stands out clearly from the dark glass
    mapping.update({
        "#287bb5": accent, "#1f6aa5": accent, "#2563eb": accent,
        "#3292d0": mix_color(accent, "#ffffff", 0.15),
        "#1d4ed8": mix_color(accent, "#000000", 0.15),
        "#64748b": "#a3acba",
    })
    return mapping


def backdrop_file(settings: dict[str, object]) -> str:
    mode = settings.get("bg_mode")
    file = str(settings.get("bg_image" if mode == "image" else "bg_video" if mode == "video" else "", "") or "")
    return file if file and Path(file).is_file() else ""


def backdrop_active(settings: dict[str, object]) -> bool:
    if settings.get("bg_mode") in ("image", "video"):
        return bool(backdrop_file(settings))
    return settings.get("bg_texture", "none") in BACKDROP_TEXTURES[1:]


def _fractal_noise(width: int, height: int, cells: tuple[int, ...], seed: int):
    """Smooth noise in 0..1: random grids of several sizes, scaled up and averaged."""
    import numpy as np

    rng = np.random.default_rng(seed)
    total = np.zeros((height, width), np.float32)
    weight, weights = 1.0, 0.0
    for cell in cells:
        small = rng.random((height // cell + 3, width // cell + 3), dtype=np.float32)
        big = Image.fromarray(small, "F").resize(((width // cell + 3) * cell, (height // cell + 3) * cell),
                                                Image.Resampling.BICUBIC)
        total += np.asarray(big, np.float32)[cell:cell + height, cell:cell + width] * weight
        weights += weight
        weight *= 0.55
    total /= weights
    return (total - total.min()) / max(1e-6, float(total.max() - total.min()))


TEXTURE_STRENGTH = 0.45  # textures stay a quiet backdrop, never brighter than this


def _edge_fade(width: int, height: int):
    """Strong at the edges and corners, faint in the middle (the panel's radial mask)."""
    import numpy as np

    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    r = np.sqrt(((xx - width / 2) / (width / 2)) ** 2 + ((yy - height / 2) / (height / 2)) ** 2) / np.sqrt(2)
    stops_r, stops_a = [0, 0.3, 0.75, 1.0], [0.1, 0.12, 0.85, 1.0]
    return (np.interp(r, stops_r, stops_a) * TEXTURE_STRENGTH).astype(np.float32)


def _snowflake(draw, x: float, y: float, size: float, angle: float, width: float, color, rng) -> None:
    import math

    def point(distance: float, rotation: float) -> tuple[float, float]:
        return x + distance * math.sin(rotation), y - distance * math.cos(rotation)

    for arm in range(6):
        rotation = angle + arm * math.pi / 3
        draw.line([point(0, rotation), point(size, rotation)], fill=color, width=max(1, round(width)))
        for k, t in enumerate((0.38, 0.6, 0.8)):
            length = size * (0.34 - k * 0.08)
            base = point(size * t, rotation)
            for side in (-1, 1):
                tip = (base[0] + length * math.sin(rotation + side * math.pi / 3),
                       base[1] - length * math.cos(rotation + side * math.pi / 3))
                draw.line([base, tip], fill=color, width=max(1, round(width)))
        cx, cy = point(size * 1.07, rotation)
        radius = size * 0.07
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=color, width=max(1, round(width * 0.8)))
        if rng.random() < 0.5:
            bx, by = point(size * 0.55, rotation + 0.36)
            small = size * 0.04
            draw.ellipse((bx - small, by - small, bx + small, by + small), outline=color, width=1)


def render_texture(width: int, height: int, name: str, glow: str):
    """Grunge, Contour or Crystal as an RGBA layer, drawn the same way as the After Effects panel."""
    import numpy as np
    from PIL import ImageDraw

    layer = np.zeros((height, width, 4), np.float32)
    glow_rgb = np.array(_rgb(glow), np.float32)
    if name == "grunge":
        noise = _fractal_noise(width, height, (110, 48, 18, 6, 2), 11) - 0.5
        # Strong enough to tell apart from Plain after the edge fade (TEXTURE_STRENGTH).
        dark = np.clip(-noise * 2.4, 0, 1) * 0.85
        light = np.clip(noise * 2.4, 0, 1) * 0.6
        layer[..., :3] = np.where((noise > 0)[..., None], glow_rgb, 0)
        layer[..., 3] = np.where(noise > 0, light, dark)
    elif name == "contour":
        levels = 13
        field = _fractal_noise(width, height, (300, 150, 80), 23) * levels
        gy, gx = np.gradient(field)
        slope = np.maximum(0.02, np.hypot(gx, gy))
        line = np.clip(1 - np.abs(field - np.round(field)) / slope / 0.9, 0, 1)
        line[slope < 0.03] = 0  # flat spots would draw blobs instead of lines
        strong = np.where(np.round(field) % 4 == 0, 0.75, 0.4)
        layer[..., :3] = glow_rgb
        layer[..., 3] = line * strong
    elif name == "crystal":
        rng = np.random.default_rng(37)
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        for _ in range(round(width * height / 26000) + 6):
            while True:
                x, y = rng.random() * width, rng.random() * height
                near_middle = np.hypot((x - width / 2) / (width / 2), (y - height / 2) / (height / 2)) < 0.55
                if not near_middle or rng.random() >= 0.85:
                    break
            size = 30 + rng.random() * 90
            angle = rng.random() * np.pi
            if rng.random() < 0.5:
                _snowflake(draw, x, y, size, angle, size * 0.09, (255, 255, 255, 13), rng)
            else:
                _snowflake(draw, x, y, size, angle, 1.2, (*_rgb(glow), 140), rng)
        layer = np.asarray(image, np.float32)
        layer[..., 3] /= 255
    else:
        return None
    layer[..., 3] *= _edge_fade(width, height)
    return layer


def render_color_backdrop(width: int, height: int, color: str, texture: str):
    """The theme's colour with its soft top-left glow and, optionally, a texture."""
    import numpy as np

    background, glow, *_ = theme_parts(color)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    # radial-gradient(110% 40% at 0% 0%, glow 16%, transparent 70%)
    distance = np.sqrt((xx / (1.10 * width)) ** 2 + (yy / (0.40 * height)) ** 2)
    glow_alpha = 0.16 * np.clip(1 - distance / 0.7, 0, 1)
    image = np.empty((height, width, 3), np.float32)
    image[:] = _rgb(background)
    image += (np.array(_rgb(glow), np.float32) - image) * glow_alpha[..., None]
    layer = render_texture(width, height, texture, glow)
    if layer is not None:
        image += (layer[..., :3] - image) * layer[..., 3:4]
    return Image.fromarray(np.clip(image, 0, 255).astype(np.uint8), "RGB")


def glass_mask(width: int, height: int, panels: list[tuple[int, int, int, int]]):
    from PIL import ImageDraw

    mask = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(mask)
    for x, y, w, h in panels:
        draw.rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=12, fill=255)
    return mask


def render_media_backdrop(source, width: int, height: int, effect: str, amount: int, dim: int,
                          panels: list[tuple[int, int, int, int]]):
    """A picture scaled to cover the window, then blurred (Blur), or blurred only behind the
    panels so they look like frosted glass (Liquid Glass), then darkened."""
    from PIL import ImageFilter, ImageOps

    image = ImageOps.fit(source.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
    radius = max(0.0, amount * 0.25)
    if effect == "blur" and radius:
        image = image.filter(ImageFilter.GaussianBlur(radius))
    elif effect == "glass":
        frosted = image.filter(ImageFilter.GaussianBlur(2 + amount * 0.3))
        frosted = Image.blend(frosted, Image.new("RGB", frosted.size, "#ffffff"), 0.08)
        image.paste(frosted, (0, 0), glass_mask(width, height, panels))
    if dim:
        image = Image.blend(image, Image.new("RGB", image.size, "#000000"), min(0.9, dim / 100))
    return image


def video_frame_size(width: int, height: int, effect: str) -> tuple[int, int]:
    """Blurred backgrounds lose nothing at half size, and half size is a quarter of the work;
    Windows stretches the frames back up when it draws them."""
    divide = 2 if effect in ("blur", "glass") else 1
    return max(2, width // divide // 2 * 2), max(2, height // divide // 2 * 2)


def media_video_filter(width: int, height: int, effect: str, amount: int, dim: int, mask: str = "") -> tuple[list[str], str]:
    """ffmpeg inputs and filter for a looping video background at the video's own frame rate,
    drawn the same way as render_media_backdrop draws a picture. Frames come out as BGRA at
    video_frame_size, ready for Windows to draw."""
    frame_w, frame_h = video_frame_size(width, height, effect)
    shrink = frame_w / max(1, width)
    keep = max(0.1, 1 - min(90, dim) / 100)
    cover = f"scale={frame_w}:{frame_h}:force_original_aspect_ratio=increase,crop={frame_w}:{frame_h},setsar=1"
    darken = f"lutrgb=r=val*{keep:.2f}:g=val*{keep:.2f}:b=val*{keep:.2f}"
    sigma = max(0.0, amount * 0.25) * shrink
    if effect == "glass" and mask:
        graph = (
            f"[0:v]{cover},split[sharp][soft];[soft]gblur=sigma={(2 + amount * 0.3) * shrink:.1f}[frost];"
            f"[1:v]scale={frame_w}:{frame_h},format=gray[mask];[frost][mask]alphamerge[glass];"
            f"[sharp][glass]overlay=format=auto,{darken},format=bgra"
        )
        return ["-loop", "1", "-i", mask], graph
    blur = f",gblur=sigma={sigma:.1f}" if effect == "blur" and sigma else ""
    return [], f"[0:v]{cover}{blur},{darken},format=bgra"


_ICON_CACHE: dict[str, object] = {}


def _window_icon_image(path: Path):
    from PIL import ImageTk

    key = str(path)
    if key not in _ICON_CACHE:
        with Image.open(path) as logo:
            _ICON_CACHE[key] = ImageTk.PhotoImage(logo.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS))
    return _ICON_CACHE[key]


def theme_from_accent(accent: str) -> str:
    """A custom theme's background: a dark shade of the accent picked, like the presets."""
    import colorsys

    r, g, b = (v / 255 for v in _rgb(accent))
    hue, saturation, _ = colorsys.rgb_to_hsv(r, g, b)
    return _hex(v * 255 for v in colorsys.hls_to_rgb(hue, 0.08, saturation * 0.7))


class ColorPicker(ctk.CTkFrame):
    """Pick a custom accent colour: a saturation/brightness square, a hue bar and a hex field.
    Calls on_pick with the theme colour (a dark shade of the accent) when a pick is finished."""

    def __init__(self, master, on_pick, current) -> None:
        super().__init__(master, fg_color="transparent")
        self.on_pick, self.current = on_pick, current
        scale = ctk.ScalingTracker.get_widget_scaling(master)
        self.size = (round(260 * scale), round(116 * scale))
        self.bar = round(14 * scale)
        self.h = self.s = self.v = 0.0
        width, height = self.size
        self.square = tkinter.Canvas(self, width=width, height=height, highlightthickness=0, bd=0,
                                     bg="#000000", cursor="crosshair")
        self.hues = tkinter.Canvas(self, width=width, height=self.bar, highlightthickness=0, bd=0,
                                   bg="#000000", cursor="sb_h_double_arrow")
        self.square.grid(row=0, column=0, sticky="w")
        self.hues.grid(row=1, column=0, sticky="w", pady=(8, 0))
        side = ctk.CTkFrame(self, fg_color="transparent")
        side.grid(row=0, column=1, rowspan=2, sticky="nw", padx=(14, 0))
        self.preview = ctk.CTkFrame(side, width=46, height=46, corner_radius=23, border_width=2,
                                    border_color="#ffffff")
        self.preview._oniflow_theme_base = {}  # type: ignore[attr-defined]  # shows the real colour
        self.preview.pack(anchor="w")
        self.hex = ctk.CTkEntry(side, width=96, placeholder_text="#RRGGBB")
        self.hex.pack(anchor="w", pady=(10, 4))
        self.hex.bind("<Return>", lambda _event: self._typed())
        ctk.CTkLabel(side, text="Enter to apply", text_color="#64748b", font=("Segoe UI", 11)).pack(anchor="w")

        from PIL import ImageTk

        import numpy as np

        hue = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (self.bar, 1))
        full = np.full_like(hue, 255)
        bar = Image.merge("HSV", [Image.fromarray(a) for a in (hue, full, full)]).convert("RGB")
        self._bar_photo = ImageTk.PhotoImage(bar)
        self.hues.create_image(0, 0, anchor="nw", image=self._bar_photo)
        self._square_photo = None
        self._square_image = self.square.create_image(0, 0, anchor="nw")
        self._dot = self.square.create_oval(0, 0, 0, 0, outline="#ffffff", width=2)
        self._mark = self.hues.create_rectangle(0, 0, 0, 0, outline="#ffffff", width=2)
        for canvas, handler in ((self.square, self._drag_square), (self.hues, self._drag_hue)):
            canvas.bind("<Button-1>", handler)
            canvas.bind("<B1-Motion>", handler)
            canvas.bind("<ButtonRelease-1>", lambda _event: self._commit())

    def show(self) -> None:
        """Start from the accent of the current theme."""
        self._set(theme_parts(self.current())[1])

    def _set(self, accent: str) -> None:
        import colorsys

        self.h, self.s, self.v = colorsys.rgb_to_hsv(*(v / 255 for v in _rgb(accent)))
        self._draw_square()
        self._update()

    def accent(self) -> str:
        import colorsys

        return _hex(v * 255 for v in colorsys.hsv_to_rgb(self.h, self.s, self.v))

    def _draw_square(self) -> None:
        from PIL import ImageTk

        import numpy as np

        width, height = self.size
        sat = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
        val = np.tile(np.linspace(255, 0, height, dtype=np.uint8)[:, None], (1, width))
        hue = np.full_like(sat, round(self.h * 255))
        image = Image.merge("HSV", [Image.fromarray(a) for a in (hue, sat, val)]).convert("RGB")
        self._square_photo = ImageTk.PhotoImage(image)
        self.square.itemconfigure(self._square_image, image=self._square_photo)

    def _update(self) -> None:
        width, height = self.size
        x, y = self.s * (width - 1), (1 - self.v) * (height - 1)
        self.square.coords(self._dot, x - 6, y - 6, x + 6, y + 6)
        hx = self.h * (width - 1)
        self.hues.coords(self._mark, hx - 3, 1, hx + 3, self.bar - 1)
        accent = self.accent()
        self.preview.configure(fg_color=accent)
        self.hex.delete(0, "end")
        self.hex.insert(0, accent.upper())

    def _drag_square(self, event) -> None:
        width, height = self.size
        self.s = min(1.0, max(0.0, event.x / (width - 1)))
        self.v = min(1.0, max(0.0, 1 - event.y / (height - 1)))
        self._update()

    def _drag_hue(self, event) -> None:
        self.h = min(1.0, max(0.0, event.x / (self.size[0] - 1)))
        self._draw_square()
        self._update()

    def _typed(self) -> None:
        text = self.hex.get().strip()
        text = text if text.startswith("#") else "#" + text
        if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
            self._set(text)
            self._commit()

    def _commit(self) -> None:
        self.on_pick(theme_from_accent(self.accent()))


class DropZone(tkinter.Canvas):
    """The drop area: a rounded panel with a softly glowing border that brightens under the mouse."""

    def __init__(self, app: "AnimeVfiPro", master, height: int) -> None:
        self.app = app
        self.scale = ctk.ScalingTracker.get_widget_scaling(master)
        super().__init__(master, highlightthickness=0, bd=0, bg="#090d18", cursor="hand2")
        self.colors = {"outside": "#090d18", "panel": "#111a2e", "accent": "#2563eb", "title": "#e2e8f0",
                       "hint": "#64748b"}
        self.hover = False
        self.border: int | None = None
        self.frames: tuple = ()
        self._pending_layout = None
        self.bind("<Configure>", lambda _event: self._schedule_layout())
        self.bind("<Enter>", lambda _event: self._set_hover(True))
        self.bind("<Leave>", lambda _event: self._set_hover(False))

    def set_colors(self, mapping: dict[str, str]) -> None:
        pick = lambda color: mapping.get(color, color)
        self.colors = {"outside": pick("#090d18"), "panel": pick("#111a2e"), "accent": pick("#38bdf8"),
                       "title": "#e2e8f0", "hint": "#64748b"}
        self._layout()

    def _schedule_layout(self) -> None:
        """Redraw once the size settles, not on every step of a window resize."""
        if self._pending_layout:
            self.after_cancel(self._pending_layout)
        self._pending_layout = self.after(40, self._layout)

    def _set_hover(self, hover: bool) -> None:
        self.hover = hover
        self._paint()

    def _frame(self, width: int, height: int, hover: bool):
        """The panel and its glowing border, drawn 4x larger and scaled down so every corner is a
        smooth, true quarter circle. Over a window background (the colour key) the outer edge stays
        hard, because a half-blended pixel would show as a dark fringe."""
        from PIL import ImageDraw, ImageFilter, ImageTk

        big, scale = 4, self.scale
        size = (width * big, height * big)
        panel, accent, outside = self.colors["panel"], self.colors["accent"], self.colors["outside"]
        level = 0.85 if hover else 0.6

        def ring(inset: float, radius: float, line: float, color: str):
            layer = Image.new("RGBA", size, (0, 0, 0, 0))
            grow = line * big / 2
            box = [inset * big - grow, inset * big - grow, size[0] - inset * big + grow - 1,
                   size[1] - inset * big + grow - 1]
            ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius * big + grow, outline=color,
                                                    width=max(1, round(line * big)))
            return layer

        image = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(image).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=12 * scale * big,
                                                fill=panel)
        glow = ring(4 * scale, 10 * scale, 6 * scale, mix_color(panel, accent, level * 0.45))
        glow = glow.filter(ImageFilter.GaussianBlur(2.5 * scale * big))
        image.alpha_composite(Image.composite(glow, Image.new("RGBA", size, (0, 0, 0, 0)), image.getchannel("A")))
        image.alpha_composite(ring(4 * scale, 10 * scale, 1.4 * scale, mix_color(panel, accent, level)))
        image = image.resize((width, height), Image.LANCZOS)
        if outside == BACKDROP_KEY:
            alpha = image.getchannel("A").point(lambda value: 255 if value >= 128 else 0)
            image.putalpha(alpha)
        result = Image.new("RGBA", (width, height), outside)
        result.alpha_composite(image)
        return ImageTk.PhotoImage(result.convert("RGB"))

    def _layout(self) -> None:
        width, height = self.winfo_width(), self.winfo_height()
        if width < 20:
            return
        self.delete("all")
        self.configure(bg=self.colors["outside"])
        scale = self.scale
        self.frames = (self._frame(width, height, False), self._frame(width, height, True))
        self.border = self.create_image(0, 0, anchor="nw", image=self.frames[self.hover])
        middle = height / 2
        compact = height < 90 * scale
        self.create_text(width / 2, middle - (11 if compact else 13) * scale,
                         text="DROP VIDEO OR FOLDER HERE", fill=self.colors["title"],
                         font=("Segoe UI", -round(18 * scale), "bold"))
        self.create_text(width / 2, middle + (14 if compact else 17) * scale,
                         text="Supports MKV, MP4, MOV, WebM, AVI, TS", fill=self.colors["hint"],
                         font=("Segoe UI", -round(12 * scale)))

    def _paint(self) -> None:
        if self.border:
            self.itemconfigure(self.border, image=self.frames[self.hover])


class Backdrop:
    """The borderless window behind Oniflow's main window that shows its background."""

    def __init__(self, app: "AnimeVfiPro") -> None:
        import tkinter

        self.app = app
        self.root = app.root
        self.window = tkinter.Toplevel(self.root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.label = tkinter.Label(self.window, bd=0, highlightthickness=0, bg="#000000")
        self.label.pack(fill="both", expand=True)
        self.photo = None
        self.size = (0, 0)
        self.signature: tuple = ()
        self.source_image = None
        self.source_path = ""
        self.video: subprocess.Popen | None = None
        self.video_paused = False
        self.mask_path = Path(tempfile.gettempdir()) / "oniflow-glass-mask.png"
        self.active = False
        self._styled = False
        for event in ("<Configure>", "<Map>"):
            self.root.bind(event, self._follow, add="+")
        # Whenever Oniflow comes to the front (focus lands on any of its widgets, say the
        # output folder field), bring the backdrop along, or it stays behind other apps.
        self.root.bind("<FocusIn>", lambda _event: self._restack() if self.active else None, add="+")
        # Clicks on the see-through parts of the main window land on the backdrop, and
        # Windows then puts it on top of Oniflow. Hand the click back to the main window.
        self.label.bind("<ButtonPress>", self._give_back, add="+")
        # Only the main window itself being minimised hides the backdrop: a binding on the root
        # also fires for every child widget that is hidden, such as the output folder hint.
        self.root.bind("<Unmap>", lambda event: self.window.withdraw()
                       if self.active and event.widget is self.root else None, add="+")

    # ----- window handling -----

    def _hwnd(self, widget) -> int:
        user32 = ctypes.windll.user32
        handle = widget.winfo_id()
        return user32.GetParent(handle) or handle

    def _style(self) -> None:
        """No taskbar button, never takes focus from Oniflow."""
        if self._styled or sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        hwnd = self._hwnd(self.window)
        ws_ex_toolwindow, ws_ex_noactivate = 0x00000080, 0x08000000
        user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | ws_ex_toolwindow | ws_ex_noactivate)
        self._styled = True

    def _restack(self) -> None:
        if sys.platform != "win32":
            return
        swp_nosize, swp_nomove, swp_noactivate = 0x0001, 0x0002, 0x0010
        ctypes.windll.user32.SetWindowPos(
            self._hwnd(self.window), self._hwnd(self.root), 0, 0, 0, 0, swp_nosize | swp_nomove | swp_noactivate
        )

    def _give_back(self, _event=None) -> None:
        self.root.lift()
        self.root.focus_force()
        self._restack()

    def _client_area(self) -> tuple[int, int, int, int]:
        """Where the main window's inside is on screen, as Windows has it right now (Tk's own
        numbers can still be the ones from before the window was placed)."""
        if sys.platform != "win32":
            return self.root.winfo_rootx(), self.root.winfo_rooty(), self.root.winfo_width(), self.root.winfo_height()
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = self._hwnd(self.root)
        origin, area = wintypes.POINT(0, 0), wintypes.RECT()
        user32.ClientToScreen(hwnd, ctypes.byref(origin))
        user32.GetClientRect(hwnd, ctypes.byref(area))
        return origin.x, origin.y, area.right, area.bottom

    def _follow(self, event=None) -> None:
        if not self.active or (event is not None and event.widget is not self.root):
            return
        if self.root.state() == "iconic":
            self.window.withdraw()
            return
        if not self.root.winfo_viewable():
            return  # shown by the main window's <Map>, once it is on screen and placed
        x, y, width, height = self._client_area()
        self.window.geometry(f"{width}x{height}+{x}+{y}")
        if self.window.state() == "withdrawn":
            self.window.deiconify()
            self._style()
            # Windows may still move the main window just after it first appears.
            for delay in (250, 1000):
                self.root.after(delay, self._follow)
        self._restack()
        if (width, height) != self.size:
            self.size = (width, height)
            self.root.after(120, self._resize_check, (width, height))

    def _resize_check(self, size: tuple[int, int]) -> None:
        if size == self.size:
            self.signature = ()  # force a redraw at the new size
            self.refresh()

    # ----- drawing -----

    def panels(self) -> list[tuple[int, int, int, int]]:
        """Where the main window's panels are, for Liquid Glass."""
        rects = []
        origin_x, origin_y = self.root.winfo_rootx(), self.root.winfo_rooty()
        shell = getattr(self.app, "shell", None)
        body = getattr(self.app, "body", None)
        widgets = [child for child in (shell.winfo_children() if shell else []) if child is not body]
        widgets += body.winfo_children() if body else []
        for widget in widgets:
            if widget.winfo_ismapped():
                rects.append((widget.winfo_rootx() - origin_x, widget.winfo_rooty() - origin_y,
                               widget.winfo_width(), widget.winfo_height()))
        return rects

    def refresh(self) -> None:
        """Show, redraw or hide the background to match the settings."""
        settings = self.app.settings
        active = backdrop_active(settings)
        self._apply_window_attributes(active, settings)
        if not active:
            self.stop_video()
            self.active = False
            self.window.withdraw()
            self.signature = ()
            return
        self.active = True
        self.root.update_idletasks()
        width, height = max(1, self.root.winfo_width()), max(1, self.root.winfo_height())
        self.size = (width, height)
        self._follow()
        mode = settings.get("bg_mode")
        file = backdrop_file(settings)
        effect = str(settings.get("bg_effect", "blur"))
        amount, dim = int(settings.get("bg_amount", 40)), int(settings.get("bg_dim", 35))
        panels = self.panels() if effect == "glass" else []
        signature = (mode, file, effect, amount, dim, width, height, tuple(panels),
                     settings.get("theme_color"), settings.get("bg_texture"))
        if signature == self.signature:
            return
        self.signature = signature
        if mode == "video":
            self.start_video(file, width, height, effect, amount, dim, panels)
            return
        self.stop_video()
        try:
            if mode == "image":
                if file != self.source_path:
                    self.source_image = Image.open(file)
                    self.source_image.load()
                    self.source_path = file
                image = render_media_backdrop(self.source_image, width, height, effect, amount, dim, panels)
            else:
                image = render_color_backdrop(width, height, str(settings.get("theme_color", DEFAULT_THEME_COLOR)),
                                              str(settings.get("bg_texture", "none")))
        except Exception as exc:
            self.app._log(f"Background could not be shown: {exc}")
            return
        self._show(image)

    def _show(self, image) -> None:
        from PIL import ImageTk

        # Reuse the same Tk image when the size matches: pasting is much cheaper than a new image.
        if self.photo is not None and (self.photo.width(), self.photo.height()) == image.size:
            self.photo.paste(image)
            return
        self.photo = ImageTk.PhotoImage(image)
        self.label.configure(image=self.photo)

    def _apply_window_attributes(self, active: bool, settings: dict[str, object]) -> None:
        media = active and settings.get("bg_mode") in ("image", "video")
        try:
            self.root.wm_attributes("-transparentcolor", BACKDROP_KEY if active else "")
            glass = settings.get("bg_effect") == "glass"
            # Slightly see-through panels let a picture, video or texture show behind them too.
            self.root.wm_attributes("-alpha", (0.8 if glass else 0.9) if media else 0.9 if active else 1.0)
        except Exception:
            pass

    # ----- video -----

    def start_video(self, file: str, width: int, height: int, effect: str, amount: int, dim: int,
                    panels: list[tuple[int, int, int, int]]) -> None:
        """Play the video behind the window. ffmpeg decodes it (on the GPU when it can) and a
        background thread hands each frame straight to Windows to draw, so Oniflow's own window
        never waits on the video."""
        self.stop_video()
        mask = ""
        if effect == "glass":
            glass_mask(width, height, panels).save(self.mask_path)
            mask = str(self.mask_path)
        extra_inputs, graph = media_video_filter(width, height, effect, amount, dim, mask)
        local = ROOT / "tools" / "ffmpeg.exe"
        command = [str(local) if local.is_file() else "ffmpeg", "-v", "error", "-hwaccel", "auto",
                   "-stream_loop", "-1", "-re", "-i", file, *extra_inputs, "-filter_complex", graph,
                   "-an", "-f", "rawvideo", "-"]
        try:
            self.video = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            self.app._log(f"Background video could not start: {exc}")
            return
        self.label.configure(image="")
        self.photo = None
        self.video_paused = False
        frame = video_frame_size(width, height, effect)
        threading.Thread(target=self._play_video, args=(self.video, frame, (width, height), self.label.winfo_id()),
                         daemon=True).start()
        self.root.after(1000, self._watch_video, self.video)

    def _play_video(self, process: subprocess.Popen, frame: tuple[int, int], window: tuple[int, int], hwnd: int) -> None:
        if sys.platform != "win32":
            return
        from ctypes import wintypes

        class BitmapInfoHeader(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        frame_w, frame_h = frame
        header = BitmapInfoHeader(ctypes.sizeof(BitmapInfoHeader), frame_w, -frame_h, 1, 32, 0, 0, 0, 0, 0, 0)
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        user32.GetDC.restype = wintypes.HDC
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi32.StretchDIBits.argtypes = [wintypes.HDC] + [ctypes.c_int] * 8 + [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.DWORD]
        gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
        size = frame_w * frame_h * 4
        while process is self.video and process.poll() is None:
            data = process.stdout.read(size)
            if len(data) < size or process is not self.video:
                break
            dc = user32.GetDC(hwnd)
            if not dc:
                break
            gdi32.SetStretchBltMode(dc, 3)  # COLORONCOLOR: fast, and the frames are blurred anyway
            gdi32.StretchDIBits(dc, 0, 0, window[0], window[1], 0, 0, frame_w, frame_h, data,
                                ctypes.byref(header), 0, 0x00CC0020)  # DIB_RGB_COLORS, SRCCOPY
            user32.ReleaseDC(hwnd, dc)

    def _watch_video(self, process: subprocess.Popen) -> None:
        if process is not self.video:
            return
        # A playing video costs CPU and GPU time, so it rests while Oniflow interpolates.
        if self.app.process is not None:
            self.video_paused = True
            self.stop_video(keep_state=True)
            self.root.after(1000, self._resume_video_when_idle)
            return
        self.root.after(1000, self._watch_video, process)

    def _resume_video_when_idle(self) -> None:
        if not self.video_paused or not self.active:
            return
        if self.app.process is not None:
            self.root.after(1000, self._resume_video_when_idle)
            return
        self.video_paused = False
        self.signature = ()
        self.refresh()

    def stop_video(self, keep_state: bool = False) -> None:
        process, self.video = self.video, None
        if not keep_state:
            self.video_paused = False
        if process and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass


def load_settings() -> dict[str, object]:
    settings = dict(DEFAULT_SETTINGS)
    source = SETTINGS_PATH if SETTINGS_PATH.exists() else LEGACY_SETTINGS_PATH
    if source.exists():
        try:
            settings.update(json.loads(source.read_text(encoding="utf-8")))
            if source == LEGACY_SETTINGS_PATH:
                save_settings_file(settings)
        except (OSError, ValueError, TypeError):  # a damaged file: start with the defaults
            settings = dict(DEFAULT_SETTINGS)
    if settings["scene_threshold"] == LEGACY_SCENE_THRESHOLD:
        # 0.32 was the default for the old plain frame-difference check;
        # the motion-compensated check uses a different scale.
        settings["scene_threshold"] = DEFAULT_SETTINGS["scene_threshold"]
    if settings["default_output_format"] not in OUTPUT_FORMATS:
        # "MOV with Alpha" was removed: its videos were never transparent.
        settings["default_output_format"] = "MOV"
    if settings["default_multiplier"] not in FRAME_RATE_CHOICES:
        settings["default_multiplier"] = DEFAULT_SETTINGS["default_multiplier"]
    return settings


def save_settings_file(settings: dict[str, object]) -> None:
    APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    # A name of its own: the window and the update check can save at the same moment.
    temporary = SETTINGS_PATH.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        for attempt in range(10):
            try:
                temporary.replace(SETTINGS_PATH)
                break
            except PermissionError:  # another program, such as a virus scanner, has the file open
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        temporary.unlink(missing_ok=True)


def engine_setting_arguments(settings: dict[str, object]) -> list[str]:
    """Engine options that come from Settings, shared by the app and the After Effects panel."""
    arguments = ["--uhd-mode", UHD_MODES[str(settings["uhd_mode"])]]
    throttle_ms = GPU_THROTTLE_MS[str(settings["gpu_usage_limit"])]
    if throttle_ms:
        arguments.extend(["--throttle-ms", str(throttle_ms)])
    arguments.extend(["--scene-threshold", str(settings["scene_threshold"]) if settings["scene_protection"] else "2.0"])
    arguments.extend(
        ["--static-threshold", str(settings["static_threshold"]) if settings["held_frame_protection"] else "-1.0"]
    )
    if settings["temp_dir"]:
        arguments.extend(["--temp-dir", str(settings["temp_dir"])])
    if not settings["delete_cache"]:
        arguments.append("--keep-temp")
    return arguments


def build_runtime_config(
    settings: dict[str, object], output_format: str, supported_encoders: list[str], log=None
) -> dict:
    config = json.loads(BASE_CONFIG_PATH.read_text(encoding="utf-8"))
    if not settings["mixed_precision"]:
        for backend in available_backends(config):
            for profile in (f"{backend}_anime", f"{backend}_live_action"):
                if profile not in config:
                    continue
                config[profile]["command"] = [
                    argument for argument in config[profile]["command"] if argument != "--amp"
                ]
    codecs = {"AV1": "av1_nvenc", "HEVC": "hevc_nvenc", "H.264": "h264_nvenc"}
    quality_values = {"High Quality (CQ 14)": 14, "Balanced (CQ 18)": 18, "Small File (CQ 23)": 23}
    if output_format == "MOV":
        config["encoder"] = {
            "codec": "prores_ks",
            "profile": "3",
            "pixel_format": "yuv422p10le",
            "bits_per_mb": 8000,
        }
    else:
        selected_codec = str(settings["video_codec"])
        if supported_encoders and selected_codec not in supported_encoders:
            fallback = "H.264" if "H.264" in supported_encoders else str(supported_encoders[0])
            if log:
                log(f"{selected_codec} is unsupported on this GPU. Using {fallback}.")
            selected_codec = fallback
        config["encoder"]["codec"] = codecs[selected_codec]
        config["encoder"]["cq"] = quality_values[str(settings["quality_value"])]
        config["encoder"]["pixel_format"] = "p010le" if settings["bit_depth"] == "10-bit" else "yuv420p"
    config["audio"] = {
        "mp4_fallback_codec": "aac",
        "copy_for_mkv": True,
        "mute": settings["audio_mode"] == "Mute Audio",
    }
    config["preserve_metadata"] = settings["preserve_metadata"]
    config["preserve_subtitles"] = settings["preserve_subtitles"]
    return config


def pipeline_python() -> Path:
    portable_python = ROOT / "work" / "python-runtime" / "python.exe"
    bundled_python = ROOT / "work" / "gmfss-venv" / "Scripts" / "python.exe"
    if portable_python.is_file():
        return portable_python
    return bundled_python if bundled_python.is_file() else Path(sys.executable)


def license_time_left(payload: dict[str, object]) -> str:
    """", 5 days left" for a license that ends, else nothing."""
    try:
        expiry = datetime.fromisoformat(str(payload.get("expires_at", "")).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    days = max(1, -(-int((expiry - datetime.now(timezone.utc)).total_seconds()) // 86400))
    return f", {days} day{'s' if days > 1 else ''} left"


def cut_preview_clip(source: Path, target: Path) -> None:
    """Copy PREVIEW_SECONDS from the middle of a video without quality loss."""
    info = probe_video(source)
    start = max(0.0, (info.duration - PREVIEW_SECONDS) / 2)
    ffmpeg = ROOT / "tools" / "ffmpeg.exe"
    command = [
        str(ffmpeg) if ffmpeg.is_file() else "ffmpeg", "-v", "error", "-y",
        "-ss", f"{start:.3f}", "-i", str(source), "-t", str(PREVIEW_SECONDS),
        "-map", f"0:{info.stream_index}", "-an", "-sn", "-dn", "-c:v", "ffv1", "-level", "3", str(target),
    ]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[-400:] or "FFmpeg could not read the video.")


def pipeline_script() -> Path:
    return ROOT / ("anime_vfi.pyc" if (ROOT / "anime_vfi.pyc").is_file() else "anime_vfi.py")


def engine_environment() -> dict[str, str]:
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    # AMD only: on the first run its library times every way to do a convolution. This family is
    # never the fastest and took most of that time (RX 9060 XT: 107 s, 32 s without it).
    environment["MIOPEN_DEBUG_CONV_DIRECT"] = "0"
    environment.pop("ONIFLOW_TENSORRT", None)
    if load_settings()["tensorrt"] and tensorrt_ready():
        environment["ONIFLOW_TENSORRT"] = str(TENSORRT_DIR)  # read by model/tensorrt_fusion.py
    return environment


# --- TensorRT ------------------------------------------------------------------------
# Optional, for GMFSS on NVIDIA cards. NVIDIA's package holds the files for every card
# (2.2 GB), so only the ones this card needs are read out of it, straight from NVIDIA.
TENSORRT_VERSION = "10.15.1.29"
TENSORRT_DIR = APP_DATA_ROOT / "tensorrt" / TENSORRT_VERSION
TENSORRT_LICENSE_URL = "https://docs.nvidia.com/deeplearning/tensorrt/latest/reference/sla.html"
_TENSORRT_LIBS = (
    f"https://pypi.nvidia.com/tensorrt-cu12-libs/tensorrt_cu12_libs-{TENSORRT_VERSION}-py2.py3-none-win_amd64.whl"
)
_TENSORRT_BINDINGS = (
    f"https://pypi.nvidia.com/tensorrt-cu12-bindings/tensorrt_cu12_bindings-{TENSORRT_VERSION}-cp310-none-win_amd64.whl"
)


class TensorrtFile(NamedTuple):
    name: str
    url: str
    offset: int  # where its compressed data starts in the package
    packed: int
    size: int
    sha256: str


TENSORRT_FILES = (
    TensorrtFile("tensorrt.cp310-win_amd64.pyd", _TENSORRT_BINDINGS, 253, 840364, 2870272,
                 "d0b3447003297d3fcf7fd775dca8bc9a63e696ea41e2dd08d18b5252b0d19e47"),
    TensorrtFile("nvonnxparser_10.dll", _TENSORRT_LIBS, 2190175169, 1283495, 3114096,
                 "d8b7e0fd27b974084a479987becb6036177c38d9e2e32042976173c69502aa7c"),
    TensorrtFile("nvinfer_plugin_10.dll", _TENSORRT_LIBS, 881565701, 17895733, 48420464,
                 "27c0e062f6ae29e320573c7ead015a655d14de3ab7c3ab6b520571c1bce6056e"),
    TensorrtFile("nvinfer_10.dll", _TENSORRT_LIBS, 673172484, 208393152, 412628080,
                 "a6e31274a5e1dd3134f5214d3bbac30f97336d338a9db2547138b2d2c516a496"),
)
# By CUDA compute capability: GTX 16 / RTX 20, RTX 30, RTX 40, RTX 50.
TENSORRT_CARD_FILES = {
    "7.5": TensorrtFile("nvinfer_builder_resource_sm75_10.dll", _TENSORRT_LIBS, 1793962675, 103196587, 164719728,
                        "7f758aa94010e584ac218c54c8e81483fa2e40277637f45b6e6bed685e966366"),
    "8.6": TensorrtFile("nvinfer_builder_resource_sm86_10.dll", _TENSORRT_LIBS, 1629865483, 164097112, 248178800,
                        "b53953aafa142d8d44a6965ec43b2a274cbe000ab81348404ac8d4d04b37046a"),
    "8.9": TensorrtFile("nvinfer_builder_resource_sm89_10.dll", _TENSORRT_LIBS, 1456023065, 173842338, 260837488,
                        "b89c2633b471bbf89f10ac966f5e86180025c146095c0fe975b6243341ff5909"),
    "12.0": TensorrtFile("nvinfer_builder_resource_sm120_10.dll", _TENSORRT_LIBS, 1190879318, 265143667, 385914992,
                         "d087e220abeb37a2111e633ea14db4c7abfcb53db552554bb5eb76d5b2fcc970"),
}


@functools.lru_cache(maxsize=1)
def tensorrt_card() -> tuple[str, str]:
    """Name and compute capability of the NVIDIA card the engine uses, or empty without one."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,compute_cap,name", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        cards = [[part.strip() for part in line.split(",", 2)] for line in result.stdout.splitlines() if line.strip()]
        _, capability, name = max(cards, key=lambda card: int(card[0]))  # the engine picks it the same way
        return name, capability
    except (OSError, subprocess.SubprocessError, ValueError):
        return "", ""


def tensorrt_files(capability: str) -> list[TensorrtFile]:
    """The files this card needs; none when TensorRT does not support it."""
    card_file = TENSORRT_CARD_FILES.get(capability)
    return [*TENSORRT_FILES, card_file] if card_file else []


def tensorrt_ready(folder: Path | None = None) -> bool:
    folder = folder or TENSORRT_DIR

    def complete(file: TensorrtFile) -> bool:
        path = folder / file.name
        return path.is_file() and path.stat().st_size == file.size

    return all(map(complete, TENSORRT_FILES)) and any(map(complete, TENSORRT_CARD_FILES.values()))


class TensorrtCancelled(Exception):
    pass


def download_tensorrt(files: list[TensorrtFile], folder: Path, progress, cancelled: threading.Event) -> None:
    """Reads the files out of NVIDIA's package. Finished ones are kept when it is started again."""
    folder.mkdir(parents=True, exist_ok=True)
    needed = [file for file in files
              if not ((folder / file.name).is_file() and (folder / file.name).stat().st_size == file.size)]
    space = sum(file.size for file in needed) + 200 * 1024 * 1024
    if shutil.disk_usage(folder).free < space:
        raise OSError(f"There is not enough space on {folder.drive} ({space / 1e9:.1f} GB needed).")
    total = sum(file.packed for file in files)
    done = total - sum(file.packed for file in needed)
    for file in needed:
        partial = folder / f"{file.name}.part"
        try:
            with partial.open("wb") as handle:
                unpack, digest, received, failures = zlib.decompressobj(-15), hashlib.sha256(), 0, 0
                while received < file.packed:
                    request = urllib.request.Request(file.url, headers={
                        "User-Agent": UPDATE_REQUEST_HEADERS["User-Agent"],
                        "Range": f"bytes={file.offset + received}-{file.offset + file.packed - 1}",
                    })
                    try:
                        with urllib.request.urlopen(request, timeout=30, context=https_context()) as response:
                            if response.status != 206:
                                raise ValueError("The server did not send the requested part of the file.")
                            while chunk := response.read(1024 * 1024):
                                if cancelled.is_set():
                                    raise TensorrtCancelled
                                received += len(chunk)
                                failures = 0
                                data = unpack.decompress(chunk)
                                digest.update(data)
                                handle.write(data)
                                progress(done + received, total)
                        if received < file.packed:
                            raise ConnectionError("The connection was closed too early.")
                    except (OSError, http.client.HTTPException):
                        # A dropped connection goes on where it stopped.
                        failures += 1
                        if failures > 4:
                            raise
                        if cancelled.wait(2 * failures):
                            raise TensorrtCancelled from None
                data = unpack.flush()
                digest.update(data)
                handle.write(data)
            if digest.hexdigest() != file.sha256:
                raise ValueError(f"{file.name} was damaged during the download. Try again.")
            partial.replace(folder / file.name)
        finally:
            partial.unlink(missing_ok=True)
        done += file.packed


# --- After Effects panel -------------------------------------------------------------
# The panel ships inside the app (ae-extension) and is copied into the user's CEP folder
# from Settings. It runs jobs through `anime_vfi_gui --ae-job`, so it uses the same
# settings, license check and engine as the app.
AE_EXTENSION_ID = "com.oniflow.ae"
AE_EXTENSION_SOURCE = ROOT / "ae-extension"
AE_LOCATION_FILE = "oniflow-location.json"
# Auto captions, a panel of its own; its engine is downloaded by onicaption.py.
ONICAPTION_ID = "com.onicaption.ae"
ONICAPTION_SOURCE = ROOT / "onicaption-extension"
ONICAPTION_PYTHON = ROOT / "assets" / "python-venv.exe"
ONICAPTION_RUNTIME = ROOT / "work" / "python-runtime"
ONICAPTION_PARTS = {
    "base": ("Engine (required)", "Hears speech and songs in about 100 languages and separates vocals from music."),
    "translate": ("English translation (optional)", "Writes the captions in English (Hy-MT3 7B)."),
    "lyrics": ("Better lyrics from songs (optional)", "A second model listens along when Detect hears a song (Qwen3-ASR)."),
}
# Older prototype panels that would show up as a second Oniflow entry in After Effects.
AE_LEGACY_EXTENSION_IDS = ("com.oniflow.aftereffects.panel", "Oniflow-AE-Extension-0.1.0")


def ae_extension_dir(extension: str = AE_EXTENSION_ID) -> Path:
    app_data = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    return app_data / "Adobe" / "CEP" / "extensions" / extension


def installed_after_effects() -> list[str]:
    """After Effects versions found in the registry, e.g. ["After Effects 2025"]."""
    if sys.platform != "win32":
        return []
    import winreg

    found: set[str] = set()
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Adobe\After Effects") as key:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                major = name.split(".", 1)[0]
                # 2021 is version 18; from 22 on the version is the year.
                if major == "18" or (major.isdigit() and int(major) >= 22):
                    found.add(f"After Effects {2021 if major == '18' else 2000 + int(major)}")
    except OSError:
        pass
    return sorted(found)


def ae_extension_installed_version(extension: str = AE_EXTENSION_ID) -> str:
    try:
        data = json.loads((ae_extension_dir(extension) / AE_LOCATION_FILE).read_text(encoding="utf-8"))
        return str(data.get("app_version", ""))
    except (OSError, json.JSONDecodeError):
        return ""


def _allow_unsigned_cep_panels() -> None:
    # CEP only loads unsigned panels with PlayerDebugMode; CSXS 9-12 cover After Effects 2019-2026.
    import winreg

    for version in range(9, 13):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Adobe\CSXS.{version}") as key:
            winreg.SetValueEx(key, "PlayerDebugMode", 0, winreg.REG_SZ, "1")


def _install_panel(source: Path, extension: str) -> Path:
    if not (source / "CSXS" / "manifest.xml").is_file():
        raise RuntimeError("The After Effects panel files are missing from this Oniflow installation.")
    target = ae_extension_dir(extension)
    staging = target.with_name(target.name + ".installing")
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(source, staging)
    (staging / AE_LOCATION_FILE).write_text(
        json.dumps({"root": str(ROOT), "app_version": APP_VERSION}, indent=2), encoding="utf-8"
    )
    shutil.rmtree(target, ignore_errors=True)
    staging.replace(target)
    if sys.platform == "win32":
        _allow_unsigned_cep_panels()
    return target


def install_ae_extension() -> Path:
    target = _install_panel(AE_EXTENSION_SOURCE, AE_EXTENSION_ID)
    for legacy in AE_LEGACY_EXTENSION_IDS:
        shutil.rmtree(target.parent / legacy, ignore_errors=True)
    return target


def remove_ae_extension() -> None:
    shutil.rmtree(ae_extension_dir(), ignore_errors=True)


def install_onicaption() -> Path:
    return _install_panel(ONICAPTION_SOURCE, ONICAPTION_ID)


def onicaption_installed() -> bool:
    return (ae_extension_dir(ONICAPTION_ID) / "CSXS" / "manifest.xml").is_file()


def remove_onicaption() -> None:
    """Takes the panel away. Its engine, models and transcripts in ~/.katapas stay."""
    shutil.rmtree(ae_extension_dir(ONICAPTION_ID), ignore_errors=True)


# The Oniflow Ramp effect (Time Remap, Dedupe + Remap) stays in the app folder. After Effects gets
# a folder link to it, so an update of Oniflow updates the effect, without asking for permission again.
AE_EFFECT_SOURCE = ROOT / "ae-effect"
# After Effects 2021 to 2027 (there is no 19, 20 or 21); host.jsx has the same list.
# Tried in all but 22 and 23, which lie between versions it runs in.
AE_EFFECT_VERSIONS = ("18", "22", "23", "24", "25", "26", "27")


def ae_effect_links() -> list[Path]:
    """Where After Effects versions that can run the effect look for it."""
    if sys.platform != "win32":
        return []
    import winreg

    links = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Adobe\After Effects") as key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                name = winreg.EnumKey(key, index)
                if name.split(".", 1)[0] not in AE_EFFECT_VERSIONS:
                    continue
                try:
                    with winreg.OpenKey(key, name) as version:
                        folder = Path(winreg.QueryValueEx(version, "PluginInstallPath")[0])
                except OSError:
                    continue
                if folder.is_dir():  # uninstalled versions can leave their key behind
                    links.append(folder / "Oniflow")
    except OSError:
        pass
    return links


def ae_effect_installed(link: Path) -> bool:
    try:
        return link.samefile(AE_EFFECT_SOURCE)
    except OSError:
        return False


def ae_effect_missing() -> bool:
    """True when an After Effects on this PC could run the effect but does not have it."""
    return AE_EFFECT_SOURCE.is_dir() and not all(map(ae_effect_installed, ae_effect_links()))


def ae_effect_script(links: list[Path], install: bool) -> str:
    def quoted(path: Path) -> str:
        return "'" + str(path).replace("'", "''") + "'"

    lines = ["$ErrorActionPreference = 'Stop'"]
    for link in links:
        # Only a link is ever taken away (Delete without its contents), never a real folder.
        lines.append(
            f"$old = Get-Item -LiteralPath {quoted(link)} -Force -ErrorAction SilentlyContinue; "
            "if ($old) { if (-not ($old.Attributes -band [IO.FileAttributes]::ReparsePoint)) { exit 3 }; "
            f"[IO.Directory]::Delete({quoted(link)}) }}"
        )
        if install:
            lines.append(f"New-Item -ItemType Junction -Path {quoted(link)} -Target {quoted(AE_EFFECT_SOURCE)} | Out-Null")
    return "\n".join(lines)


class ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


TASKBAR_ID = "Oniven.Oniflow"  # also in installer.iss


class PropertyKey(ctypes.Structure):
    _fields_ = [("group", ctypes.c_ubyte * 16), ("number", wintypes.DWORD)]


class PropertyText(ctypes.Structure):
    """A PROPVARIANT that holds text."""
    _fields_ = [("kind", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("text", wintypes.LPCWSTR),
                ("unused", ctypes.c_void_p)]


def set_taskbar_identity(hwnd: int, executable: Path) -> None:
    """Pin Oniflow.exe with its own name and icon: the window belongs to pythonw.exe, which
    Windows would pin instead."""
    store = ctypes.c_void_p()
    interface = uuid.UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le  # IPropertyStore
    ctypes.OleDLL("shell32").SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), interface, ctypes.byref(store))
    table = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])
    set_value = ctypes.WINFUNCTYPE(
        ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(PropertyKey), ctypes.POINTER(PropertyText))(table[6])
    group = (ctypes.c_ubyte * 16)(*uuid.UUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3").bytes_le)  # AppUserModel
    try:
        # Command, icon and name first: Windows reads them when the ID is set.
        for number, text in ((2, f'"{executable}"'), (3, f"{executable},0"), (4, "Oniflow"), (5, TASKBAR_ID)):
            set_value(store, PropertyKey(group, number), PropertyText(kind=31, text=text))  # 31: VT_LPWSTR
    finally:
        release(store)


def run_as_administrator(program: str, arguments: str) -> int | None:
    """Run hidden and wait. Returns the exit code, or None when the permission was refused."""
    # Asked from Oniflow's own window: from a background process Windows only blinks in the taskbar.
    info = ShellExecuteInfo(
        cbSize=ctypes.sizeof(ShellExecuteInfo), fMask=0x40, hwnd=ctypes.windll.user32.GetForegroundWindow(),
        lpVerb="runas", lpFile=program, lpParameters=arguments, nShow=0,
    )  # 0x40: keep hProcess, to wait for it
    if not ctypes.WinDLL("shell32", use_last_error=True).ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == 1223:  # ERROR_CANCELLED
            return None
        raise ctypes.WinError(error)
    kernel32 = ctypes.WinDLL("kernel32")
    process, code = wintypes.HANDLE(info.hProcess), wintypes.DWORD()
    kernel32.WaitForSingleObject(process, 0xFFFFFFFF)
    kernel32.GetExitCodeProcess(process, ctypes.byref(code))
    kernel32.CloseHandle(process)
    return code.value


def set_ae_effect(install: bool) -> None:
    """Link the effect into After Effects, or take the links away. Windows asks for permission once."""
    links = [link for link in ae_effect_links() if ae_effect_installed(link) != install]
    if not links:
        return
    script = APP_DATA_ROOT / "updates" / "ae-effect.ps1"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(ae_effect_script(links, install), encoding="utf-8-sig")
    code = run_as_administrator("powershell.exe", f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{script}"')
    if code is None:
        raise RuntimeError("Windows permission was not given.")
    if code == 3:
        raise RuntimeError(f"There is already another folder named Oniflow in {links[0].parent}.")
    if code or any(ae_effect_installed(link) != install for link in links):
        raise RuntimeError(f"Windows could not change the After Effects plug-ins folder (code {code}).")


def clear_previews() -> None:
    """Previews are only for watching: delete them from Oniflow's own preview folder."""
    if not PREVIEW_DIR.is_dir():
        return
    for old in PREVIEW_DIR.iterdir():
        try:
            old.unlink()
        except OSError:
            pass  # Still open in a video player; the next cleanup gets it.


def ae_job_command(job: dict[str, object], settings: dict[str, object], runtime_config: Path) -> list[str]:
    config = json.loads(BASE_CONFIG_PATH.read_text(encoding="utf-8"))
    backends = available_backends(config)
    # The panel may pick a model; otherwise the app's default model applies.
    model = job.get("backend") or settings["default_backend"]
    backend = next((item for item in backends if backend_label(item) == model), backends[0])
    return [
        str(pipeline_python()), str(pipeline_script()), "run", str(job["input"]), str(job["output"]),
        "--backend", backend,
        # One model serves anime and live action alike, so the engine always runs one profile.
        "--mode", "anime",
        *frame_rate_arguments(str(job["frame_rate"])),
        "--scale", QUALITY_SCALES[str(job.get("quality") or settings["default_interpolation_quality"])],
        "--remove-duplicates", DUPLICATE_FRAME_MODES.get(str(job.get("duplicate_frames")), "off"),
        "--config", str(runtime_config),
        *engine_setting_arguments(settings),
    ]


def ae_result_problem(choice: str, source: VideoInfo, result: VideoInfo) -> str:
    """Why a finished video is not what its name says, "" when it is right."""
    wanted = frame_rate_target(choice, source.fps)
    if abs(result.fps - wanted) > wanted * 0.005:
        return f"The result has {result.fps:.3f} fps instead of {wanted:.3f} fps."
    seconds, made = source.frame_count / source.fps, result.frame_count / result.fps
    if made < seconds - 2.5 / source.fps:  # the result ends on the last source frame
        return f"The result is incomplete: {made:.2f} of {seconds:.2f} seconds."
    return ""


def run_ae_job(job_path: Path) -> int:
    """Interpolate one clip for the After Effects panel and stream the engine's progress lines."""
    job = json.loads(job_path.read_text(encoding="utf-8"))
    settings = load_settings()
    panel_settings = {**settings, "audio_mode": "Mute Audio"}
    if job.get("format") == "mp4":
        # Much smaller files. H.264 8-bit imports in every After Effects version.
        panel_settings.update(video_codec="H.264", bit_depth="8-bit")
        config = build_runtime_config(panel_settings, "MP4", [])
    else:
        # ProRes 422 HQ: edits smoothly in After Effects and needs no GPU encoder.
        config = build_runtime_config(panel_settings, "MOV", [])
    APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    runtime_config = APP_DATA_ROOT / f"ae-runtime-config-{uuid.uuid4().hex}.json"
    runtime_config.write_text(json.dumps(config, indent=2), encoding="utf-8")
    try:
        code = subprocess.call(ae_job_command(job, settings, runtime_config), cwd=ROOT, env=engine_environment())
        if code:
            return code
        output = Path(job["output"])
        result = probe_video(output)
        problem = ae_result_problem(str(job["frame_rate"]), probe_video(Path(job["input"])), result)
        if problem:
            output.unlink(missing_ok=True)  # its name promises a frame rate it does not have
            print(f"ERROR: {problem}", flush=True)
            return 3
        print(f"Checked: {result.fps:.3f} fps, {result.frame_count} frames", flush=True)
        return 0
    finally:
        runtime_config.unlink(missing_ok=True)


class ProcessEntry(ctypes.Structure):
    """PROCESSENTRY32W, one row of the Windows process list."""

    _fields_ = [
        ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("process_id", wintypes.DWORD),
        ("heap_id", ctypes.c_size_t), ("module_id", wintypes.DWORD), ("threads", wintypes.DWORD),
        ("parent_id", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
        ("name", wintypes.WCHAR * 260),
    ]


def suspend_process_tree(process_id: int, suspend: bool) -> None:
    """Pause or resume a process and everything it started (engine, ffmpeg)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.CreateToolhelp32Snapshot.restype = kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    kernel32.CloseHandle.argtypes = ntdll.NtSuspendProcess.argtypes = ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

    children: dict[int, list[int]] = {}
    snapshot = kernel32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
    more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        children.setdefault(entry.parent_id, []).append(entry.process_id)
        more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    kernel32.CloseHandle(snapshot)

    def visit(current: int, parent_started: int) -> None:
        handle = kernel32.OpenProcess(0x0800 | 0x1000, False, current)  # SUSPEND_RESUME, QUERY_LIMITED_INFORMATION
        if not handle:
            if current == process_id:
                raise ctypes.WinError(ctypes.get_last_error())
            return
        try:
            times = [ctypes.c_uint64() for _ in range(4)]
            kernel32.GetProcessTimes(handle, *map(ctypes.byref, times))
            started = times[0].value
            # Windows reuses process IDs: one older than its "parent" belongs to another program.
            if started < parent_started:
                return
            (ntdll.NtSuspendProcess if suspend else ntdll.NtResumeProcess)(handle)
        finally:
            kernel32.CloseHandle(handle)
        for child in children.get(current, []):
            visit(child, started)

    visit(process_id, 0)


def build_output_filename(
    stem: str,
    extension: str,
    input_fps: float,
    frame_rate: int | str,
    slow_motion_factor: int = 1,
) -> str:
    choice = f"{frame_rate}x" if isinstance(frame_rate, int) else frame_rate
    output_fps = frame_rate_target(choice, input_fps) / slow_motion_factor
    multiplier_label = f"_{choice}" if choice.endswith("x") else ""
    slow_motion_suffix = "(slowmo)" if slow_motion_factor != 1 else ""
    return f"{stem}_oniflow{multiplier_label}-{format_output_fps(output_fps)}fps{slow_motion_suffix}.{extension}"


class CTkDnD(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self) -> None:
        ctk.CTk.__init__(self)
        TkinterDnD.DnDWrapper.__init__(self)
        self.TkdndVersion = TkinterDnD._require(self)


class DiscordActivity:
    """Shows what Oniflow does on the user's Discord profile, through the Discord app on this PC.

    A thread of its own does the talking: Discord may be closed, start later or answer slowly.
    """

    INTERVAL = 15  # Discord takes about one change in this many seconds
    REPEAT = 60  # says the same again after this many, for a Discord that was restarted

    def __init__(self) -> None:
        self.wanted: dict[str, object] | None = None  # the activity to show; None shows nothing
        self.pipe = None

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        shown, sent = None, 0.0
        while True:
            wanted = self.wanted
            if wanted != shown or wanted and time.monotonic() - sent > self.REPEAT:
                try:
                    if self.pipe is None:
                        self._connect()
                    self._send(wanted)
                    shown, sent = wanted, time.monotonic()
                    if wanted is None:
                        self._disconnect()
                except (OSError, ValueError, struct.error):  # Discord is closed, was closed or refused
                    self._disconnect()
                    shown = None
                time.sleep(self.INTERVAL)
            time.sleep(1)

    def _connect(self) -> None:
        for number in range(10):
            try:
                self.pipe = open(rf"\\.\pipe\discord-ipc-{number}", "r+b", buffering=0)
                break
            except OSError:
                if number == 9:
                    raise
        self._write(0, {"v": 1, "client_id": DISCORD_APP_ID})
        self._read()

    def _disconnect(self) -> None:
        if self.pipe:
            try:
                self.pipe.close()
            except OSError:
                pass
        self.pipe = None

    def _send(self, activity: dict[str, object] | None) -> None:
        nonce = uuid.uuid4().hex
        self._write(1, {"cmd": "SET_ACTIVITY", "args": {"pid": os.getpid(), "activity": activity}, "nonce": nonce})
        while self._read().get("nonce") != nonce:
            pass

    def _write(self, kind: int, message: dict[str, object]) -> None:
        data = json.dumps(message).encode("utf-8")
        self.pipe.write(struct.pack("<II", kind, len(data)) + data)

    def _read(self) -> dict[str, object]:
        kind, length = struct.unpack("<II", self._exactly(8))
        message = json.loads(self._exactly(length))
        if kind == 2:  # Discord closes the connection, for example for an unknown application
            raise ValueError(message.get("message", "closed"))
        if kind == 3:  # it asks whether Oniflow is still there
            self._write(4, message)
        return message

    def _exactly(self, length: int) -> bytes:
        data = b""
        while len(data) < length:
            part = self.pipe.read(length - len(data))
            if not part:
                raise OSError("Discord was closed")
            data += part
        return data


def discord_activity(job: str, share: float, paused: bool, since: int) -> dict[str, object]:
    """The activity for a running job, or for an open Oniflow without one. Never names the videos."""
    if job:
        text = {"details": "Paused" if paused else "Interpolating", "state": f"{job} | {share * 100:.0f}%"}
    else:
        text = {"details": "Getting ready to interpolate"}
    return {
        **text,
        "timestamps": {"start": since},
        "assets": {"large_image": DISCORD_LOGO, "large_text": f"Oniflow {APP_VERSION}"},
    }


class AnimeVfiPro:
    def __init__(self, root: CTkDnD) -> None:
        self.root = root
        self.root.title("Oniflow")
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        window_width = min(1180, max(800, screen_width - 40))
        window_height = min(820, max(620, screen_height - 80))
        self.compact_layout = window_height < 760
        self.root.geometry(f"{window_width}x{window_height}")
        self.root.minsize(min(980, window_width), min(680, window_height))
        self.root.configure(bg="#090d18")
        self._apply_window_icon(self.root)
        self.settings = self._load_settings()
        self.access_state = self._load_access_state()
        self.items: list[QueueItem] = []
        self.process_status: list[QueueItem] = []
        self.status_window: ctk.CTkToplevel | None = None
        self.access_window: ctk.CTkToplevel | None = None
        self.license_window: ctk.CTkToplevel | None = None
        self.status_box: ctk.CTkScrollableFrame | None = None
        self.status_total = ctk.StringVar(value="0 videos total")
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.cancelled = False
        self.previewing = False
        self.preview_result: Path | None = None
        self.started_at = 0.0
        self.paused = False
        self.device_caps: dict[str, object] = {}
        self.tensorrt_download: dict[str, object] = {
            "active": False, "done": 0, "total": 0, "error": "", "cancel": threading.Event(),
        }
        self.onicaption_download: dict[str, object] = {
            "part": "", "last": "", "done": 0, "total": 0, "stage": "", "error": "", "cancel": threading.Event(),
        }
        self.other_gpu: str | None = None  # set by the device check on PCs without an NVIDIA card
        self.available_backend_ids = available_backends(load_config(BASE_CONFIG_PATH))
        self.backend_labels = {backend: backend_label(backend) for backend in self.available_backend_ids}
        default_backend_label = str(self.settings.get("default_backend", self.backend_labels[self.available_backend_ids[0]]))
        if default_backend_label not in self.backend_labels.values():
            default_backend_label = self.backend_labels[self.available_backend_ids[0]]
        log_dir = APP_DATA_ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = log_dir / f"oniflow-{time.strftime('%Y%m%d-%H%M%S')}.log"

        self.model_name = ctk.StringVar(value=default_backend_label)
        self.multiplier = ctk.StringVar(value=str(self.settings["default_multiplier"]))
        self.custom_fps = ctk.StringVar(value="60")
        self.output_dir = ctk.StringVar(value="")
        self.automatic_output = ""  # the folder add_paths filled in, to tell it from one the user chose
        self.quality = ctk.StringVar(value=str(self.settings["default_interpolation_quality"]))
        self.slow_motion = ctk.StringVar(value=str(self.settings["default_slow_motion"]))
        self.duplicate_frames = ctk.StringVar(value=str(self.settings["default_duplicate_frames"]))
        self.upscale = ctk.StringVar(value=str(self.settings["default_upscale"]))
        self.output_format = ctk.StringVar(value=str(self.settings["default_output_format"]))
        self.status = ctk.StringVar(value="Ready for video")
        self.gpu = ctk.StringVar(value="Detecting GPU...")
        self.progress_text = ctk.StringVar(value="0%")
        self.eta_text = ctk.StringVar(value="ETA --:--")
        self.access_summary = ctk.StringVar(value="")
        if ACCESS_FEATURE_ENABLED:
            self._update_access_summary()
        self.discord = DiscordActivity()
        self._build()
        self.backdrop = Backdrop(self)
        self.root.after(400, self.backdrop.refresh)
        self.root.after(300, self._ensure_offline_license)
        self.root.after(50, self._register_main_drop_targets)
        self.root.after(250, lambda: threading.Thread(target=self._startup_device_check, daemon=True).start())
        self.root.after(200, self._lock_window_resize)
        self.model_name.trace_add("write", self._model_changed)
        self.discord.start()
        self.root.after(100, self._poll_events)
        self.root.after(1000, self._start_gpu_update)
        self.root.after(6000, self._maybe_auto_check_for_updates)
        self.root.after(3000, self._refresh_ae_extension)
        self.root.after(3000, self._refresh_onicaption)
        clear_previews()  # left behind when a player still had one open, or after a crash
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _ensure_offline_license(self) -> None:
        if not OFFLINE_LICENSE_REQUIRED:
            return
        integrity_ok, integrity_message = verify_integrity(
            ROOT, require_manifest=(ROOT / "integrity-manifest.json").is_file()
        )
        if not integrity_ok:
            self._log(f"Security check failed: {integrity_message}")
            self._open_offline_license_window(integrity_message)
            return
        valid, message, payload = verify_license(
            OFFLINE_LICENSE_PATH,
            OFFLINE_PUBLIC_KEY_PATH,
            offline_device_id(),
        )
        if valid:
            licensed_to = str(payload.get("licensed_to", "Oniflow User"))
            self._log(f"Offline license verified for {licensed_to}{license_time_left(payload)}.")
            return
        self._log(f"Offline license required: {message}")
        self._open_offline_license_window(message)

    def _open_offline_license_window(self, reason: str) -> None:
        if self.license_window and self.license_window.winfo_exists():
            self.license_window.focus_force()
            return
        window = ctk.CTkToplevel(self.root)
        self.license_window = window
        window.title("Oniflow Offline License")
        self._apply_window_icon(window)
        # Trials and license codes appear once activation_config.json names a license server.
        online = bool(self._activation_server_url())
        window.geometry("620x560" if online else "620x440")
        window.resizable(False, False)
        window.configure(fg_color="#090d18")
        window.transient(self.root)
        window.grab_set()
        window.protocol("WM_DELETE_WINDOW", self.root.destroy)

        card = ctk.CTkFrame(window, fg_color="#101728", corner_radius=14, border_width=1, border_color="#263552")
        card.pack(fill="both", expand=True, padx=22, pady=22)
        ctk.CTkLabel(
            card, text="ACTIVATE ONIFLOW" if online else "OFFLINE LICENSE REQUIRED", font=("Segoe UI", 20, "bold"), text_color="#f8fafc"
        ).pack(anchor="w", padx=22, pady=(22, 4))
        ctk.CTkLabel(
            card,
            text=(
                "Start the free trial or enter your license code. You can also import a license file made for this computer."
                if online else
                "Send this Device ID to the Oniflow owner. Import the license file created for this computer."
            ),
            font=("Segoe UI", 11),
            text_color="#94a3b8",
            justify="left",
            wraplength=530,
        ).pack(anchor="w", padx=22, pady=(0, 18))
        ctk.CTkLabel(card, text="DEVICE ID", font=("Segoe UI", 11, "bold"), text_color="#64748b").pack(
            anchor="w", padx=22
        )
        device_value = ctk.StringVar(value=offline_device_id())
        ctk.CTkEntry(
            card,
            textvariable=device_value,
            state="readonly",
            fg_color="#162238",
            border_color="#263552",
            text_color="#e2e8f0",
            height=38,
        ).pack(fill="x", padx=22, pady=(5, 10))
        ctk.CTkButton(
            card,
            text="Copy Device ID",
            width=130,
            fg_color="#273449",
            hover_color="#334155",
            command=lambda: self._copy_device_id(device_value.get()),
        ).pack(anchor="w", padx=22)
        ctk.CTkLabel(
            card,
            text=reason,
            font=("Segoe UI", 11),
            text_color="#f87171",
            justify="left",
            wraplength=530,
        ).pack(anchor="w", padx=22, pady=(20, 12))
        self.license_buttons = []
        if online:
            code = ctk.StringVar()
            code_row = ctk.CTkFrame(card, fg_color="transparent")
            code_row.pack(fill="x", padx=22, pady=(0, 12))
            ctk.CTkEntry(
                code_row, textvariable=code, height=38, fg_color="#162238", border_color="#263552", text_color="#e2e8f0"
            ).pack(side="left", fill="x", expand=True)

            def activate_code() -> None:
                if code.get().strip():
                    self._request_license("/license", {"code": code.get().strip()})

            activate = ctk.CTkButton(code_row, text="Activate Code", width=130, height=38, command=activate_code)
            activate.pack(side="left", padx=(8, 0))
            trial = ctk.CTkButton(
                card, text="Start Free Trial", height=38, fg_color="#273449", hover_color="#334155",
                command=lambda: self._request_license("/trial", {}),
            )
            trial.pack(fill="x", padx=22, pady=(0, 12))
            self.license_buttons = [activate, trial]
        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.pack(fill="x", padx=22, pady=(0, 20))
        ctk.CTkButton(
            actions, text="Exit", width=100, fg_color="#7f1d1d", hover_color="#991b1b", command=self.root.destroy
        ).pack(side="right")
        ctk.CTkButton(
            actions, text="Import License", width=150, command=lambda: self._import_offline_license(window)
        ).pack(side="right", padx=(0, 10))
        self._apply_theme(window)

    def _copy_device_id(self, value: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.root.update()

    def _import_offline_license(self, window: ctk.CTkToplevel) -> None:
        selected = filedialog.askopenfilename(
            title="Import Oniflow Offline License",
            filetypes=[("Oniflow License", "*.json"), ("All Files", "*.*")],
            parent=window,
        )
        if not selected:
            return
        try:
            document = Path(selected).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            messagebox.showerror("Offline License", f"The license file could not be read.\n\n{exc}", parent=window)
            return
        self._install_license(document, window)

    def _install_license(self, document: str, window: ctk.CTkToplevel) -> None:
        """Check a license for this computer, save it and close the license window."""
        APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
        temporary = OFFLINE_LICENSE_PATH.with_suffix(".tmp")
        temporary.write_text(document, encoding="utf-8")
        valid, message, payload = verify_license(temporary, OFFLINE_PUBLIC_KEY_PATH, offline_device_id())
        if not valid:
            temporary.unlink(missing_ok=True)
            messagebox.showerror("Offline License", message, parent=window)
            return
        temporary.replace(OFFLINE_LICENSE_PATH)
        self._log(f"License activated for {payload.get('licensed_to', 'Oniflow User')}{license_time_left(payload)}.")
        messagebox.showinfo("Offline License", "License activated successfully.", parent=window)
        window.grab_release()
        window.destroy()
        self.license_window = None

    def _request_license(self, endpoint: str, fields: dict[str, object]) -> None:
        """Ask the license server for a trial or a license; the answer comes back as an event."""
        for button in self.license_buttons:
            button.configure(state="disabled")

        def work() -> None:
            try:
                response = self._activation_request(endpoint, {
                    "device_id": offline_device_id(),
                    "device_name": os.environ.get("COMPUTERNAME", "Windows PC"),
                    **fields,
                })
                self.events.put(("license", json.dumps(response["license"], indent=2)))
            except (ValueError, OSError, KeyError) as exc:
                message = "The license server gave an unexpected answer." if isinstance(exc, KeyError) else str(exc)
                self.events.put(("license_error", message))

        threading.Thread(target=work, daemon=True).start()

    def _apply_theme(self, widget: object) -> None:
        if widget is None or not widget.winfo_exists():
            return
        media = self.settings.get("bg_mode") in ("image", "video") and backdrop_active(self.settings)
        mapping = media_theme_map() if media else theme_color_map(
            str(self.settings.get("theme_color", DEFAULT_THEME_COLOR))
        )
        if widget.winfo_toplevel() is self.root and backdrop_active(self.settings):
            # The main window's own background turns see-through to show the backdrop window.
            mapping = {**mapping, "#090d18": BACKDROP_KEY}
        apply_theme_tree(widget, mapping)
        drop = getattr(self, "drop", None)
        if isinstance(drop, DropZone) and widget.winfo_toplevel() is self.root:
            drop.set_colors(mapping)

    def _restyle(self, widget, **colors: str) -> None:
        """Change a widget's Oniflow colours; the current theme then recolours them like the rest."""
        widget._oniflow_theme_base = {**(getattr(widget, "_oniflow_theme_base", None) or {}), **colors}
        applied = dict(getattr(widget, "_oniflow_theme_applied", None) or {})
        widget._oniflow_theme_applied = {**applied, **{option: None for option in colors}}  # force a repaint
        self._apply_theme(widget)

    def _light_progress(self, lit: bool) -> None:
        """The bar's fill shows only once there is progress, so an idle bar is a plain track."""
        self._restyle(self.progress, progress_color="#38bdf8" if lit else "#162238")

    def _set_job_running(self, running: bool) -> None:
        """Pause and Stop show their colours only while a job runs; idle they stay muted."""
        self.activity_job = f"{self.model_name.get()} {self._frame_rate_choice()}" if running else ""
        self.activity_since = int(time.time())
        self._update_discord()
        self.start_button.configure(state="disabled" if running else "normal")
        self.preview_button.configure(state="disabled" if running else "normal")
        self.cancel_button.configure(state="normal" if running else "disabled")
        self.pause_button.configure(state="normal" if running else "disabled", text="Pause")
        if running:
            self._restyle(self.pause_button, fg_color="#92400e", hover_color="#b45309")
            self._restyle(self.cancel_button, fg_color="#7f1d1d", hover_color="#991b1b")
        else:
            for button in (self.pause_button, self.cancel_button):
                self._restyle(button, fg_color="#1b2940", hover_color="#273449")

    def _apply_appearance(self, *windows: object) -> None:
        """Recolour the open windows and redraw the background after an Appearance change."""
        self._apply_theme(self.root)
        for window in windows:
            self._apply_theme(window)
        if self.status_window and self.status_window.winfo_exists():
            self._apply_theme(self.status_window)
        backdrop = getattr(self, "backdrop", None)
        if backdrop:
            backdrop.refresh()

    @staticmethod
    def _apply_window_icon(window: ctk.CTk | ctk.CTkToplevel) -> None:
        logo_path = ROOT / "assets" / "oniflow-logo.png"
        icon_path = ROOT / "assets" / "oniflow.ico"
        icon_refs = getattr(window, "_oniflow_icon_refs", [])
        window._oniflow_icon_refs = icon_refs  # type: ignore[attr-defined]

        def apply_icon() -> None:
            if icon_path.is_file():
                try:
                    window.iconbitmap(str(icon_path))
                except Exception:
                    pass
            if logo_path.is_file():
                try:
                    # Apply per window and as the default for child dialogs. The logo is
                    # 1080 px; decoding it for every window took ~0.6 s, so decode a small copy once.
                    icon = _window_icon_image(logo_path)
                    window.iconphoto(False, icon)
                    window.iconphoto(True, icon)
                    icon_refs.append(icon)
                except Exception:
                    pass

        def apply_identity() -> None:
            executable = ROOT / "Oniflow.exe"
            if sys.platform == "win32" and executable.is_file():
                try:
                    handle = window.winfo_id()
                    set_taskbar_identity(ctypes.windll.user32.GetParent(handle) or handle, executable)
                except Exception:
                    pass  # only the pinned icon depends on it

        apply_icon()
        window.after(50, apply_identity)
        window.after(50, apply_icon)
        window.after(250, apply_icon)

    def _register_main_drop_targets(self) -> None:
        """Allow video and folder drops anywhere in the main window."""
        pending = [self.root]
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self.handle_drop)
            except Exception:
                continue

    @staticmethod
    def _save_settings_file(settings: dict[str, object]) -> None:
        save_settings_file(settings)

    def _lock_window_resize(self) -> None:
        """Disable drag-resizing on Windows while keeping minimize and maximize."""
        if sys.platform != "win32":
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            get_style = ctypes.windll.user32.GetWindowLongW
            set_style = ctypes.windll.user32.SetWindowLongW
            style = get_style(hwnd, -16)
            ws_thickframe = 0x00040000
            ws_minimizebox = 0x00020000
            ws_maximizebox = 0x00010000
            style = (style & ~ws_thickframe) | ws_minimizebox | ws_maximizebox
            set_style(hwnd, -16, style)
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020
            )
        except Exception as exc:
            self._log(f"Window resize lock unavailable: {exc}")

    def _build(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        shell = ctk.CTkFrame(self.root, fg_color="#090d18", corner_radius=0)
        shell.pack(fill="both", expand=True)
        self.shell = shell
        shell.grid_columnconfigure(0, weight=1)
        shell.grid_rowconfigure(1, weight=1)

        header_height = 70 if self.compact_layout else 82
        header = ctk.CTkFrame(shell, fg_color="#101728", corner_radius=0, height=header_height)
        header.grid(row=0, column=0, sticky="ew")
        header.pack_propagate(False)
        logo_path = ROOT / "assets" / "oniflow-logo.png"
        if logo_path.is_file():
            self.brand_logo = ctk.CTkImage(Image.open(logo_path), size=(52, 52))
            ctk.CTkLabel(header, text="", image=self.brand_logo).pack(
                side="left", padx=(24, 8), pady=14
            )
        ctk.CTkLabel(header, text="ONIFLOW", font=("Segoe UI", 25, "bold"), text_color="#f8fafc").pack(
            side="left", padx=(0, 8) if logo_path.is_file() else (26, 8), pady=20
        )
        ctk.CTkLabel(
            header, text=f"v{APP_VERSION}", font=("Segoe UI", 10, "bold"), text_color="#94a3b8",
            fg_color="#1b2940", corner_radius=8, height=20, padx=8,
        ).pack(side="left", padx=(2, 28))
        ctk.CTkLabel(
            header, text="AI VIDEO INTERPOLATION", font=("Segoe UI", 11, "bold"), text_color="#38bdf8"
        ).pack(side="left")
        creator_link = ctk.CTkLabel(
            header, text="by Oniven", font=("Segoe UI", 11), text_color="#94a3b8", cursor="hand2"
        )
        creator_link.pack(side="left", padx=(10, 0))
        creator_link.bind("<Button-1>", lambda _event: webbrowser.open("https://www.instagram.com/oniven.tt/"))
        ctk.CTkLabel(header, textvariable=self.gpu, font=("Segoe UI", 12), text_color="#94a3b8").pack(
            side="right", padx=26
        )
        ctk.CTkButton(
            header, text="\u2699  Settings", width=104, fg_color="#273449", hover_color="#334155",
            command=self.open_settings
        ).pack(side="right")
        if ACCESS_FEATURE_ENABLED:
            ctk.CTkButton(
                header,
                textvariable=self.access_summary,
                width=112,
                fg_color="#7f1d1d",
                hover_color="#991b1b",
                border_width=1,
                border_color="#ef4444",
                command=self.open_access,
            ).pack(side="right", padx=(0, 8))

        body = ctk.CTkFrame(shell, fg_color="#090d18", corner_radius=0)
        body.grid(row=1, column=0, sticky="nsew", padx=20, pady=14)
        self.body = body
        # Room for PROCESS LOG and its button; Tk takes minsize in screen pixels.
        body.grid_columnconfigure(0, weight=1, minsize=round(214 * ctk.ScalingTracker.get_widget_scaling(body)))
        body.grid_columnconfigure(1, weight=4)
        body.grid_rowconfigure(1, weight=3, minsize=220 if self.compact_layout else 270)
        body.grid_rowconfigure(2, weight=1, minsize=95 if self.compact_layout else 105)

        drop_height = 72 if self.compact_layout else 92
        # Same box as before (CustomTkinter sizes it); the glowing drop area fills it.
        drop_box = ctk.CTkFrame(body, fg_color="#090d18", corner_radius=0, height=drop_height)
        drop_box.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        drop_box.grid_propagate(False)
        drop_box.pack_propagate(False)
        self.drop = DropZone(self, drop_box, drop_height)
        self.drop.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.drop.bind("<Button-1>", lambda _event: self.choose_files())
        self.drop.drop_target_register(DND_FILES)
        self.drop.dnd_bind("<<Drop>>", self.handle_drop)

        self.log_panel = ctk.CTkFrame(
            body, fg_color="#0e1525", corner_radius=12, border_width=1, border_color="#18243a"
        )
        self.log_panel.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        log_header = ctk.CTkFrame(self.log_panel, fg_color="transparent")
        log_header.pack(fill="x", padx=12, pady=(10, 5))
        ctk.CTkLabel(
            log_header, text="PROCESS LOG", font=("Segoe UI", 13, "bold"), text_color="#cbd5e1"
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            log_header, text="Open Logs", width=78, height=26, fg_color="#273449", hover_color="#334155",
            command=lambda: os.startfile(APP_DATA_ROOT / "logs"),
        ).pack(side="right")
        self.log = ctk.CTkTextbox(
            self.log_panel, fg_color="#070b14", text_color="#94a3b8", font=("Consolas", 10)
        )
        self.log.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        right = ctk.CTkFrame(body, fg_color="#0e1525", corner_radius=12, border_width=1, border_color="#18243a")
        right.grid(row=1, column=1, sticky="nsew")
        self._settings(right)

        queue_panel = ctk.CTkFrame(body, fg_color="#0e1525", corner_radius=12, border_width=1, border_color="#18243a")
        queue_panel.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(12, 0))
        queue_header = ctk.CTkFrame(queue_panel, fg_color="transparent", height=42)
        queue_header.pack(fill="x", padx=14, pady=(3, 3))
        queue_header.pack_propagate(False)
        queue_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            queue_header, text="PROCESS QUEUE", font=("Segoe UI", 12, "bold"), text_color="#cbd5e1"
        ).grid(row=0, column=0, sticky="w")
        queue_actions = ctk.CTkFrame(queue_header, fg_color="transparent")
        queue_actions.grid(row=0, column=1, sticky="e")
        queue_button_height = 34
        ctk.CTkButton(
            queue_actions,
            text="Clear Queue",
            width=100,
            height=queue_button_height,
            fg_color="#273449",
            hover_color="#334155",
            command=self.clear_files,
        ).pack(side="left")
        ctk.CTkButton(
            queue_actions,
            text="Process Status",
            width=110,
            height=queue_button_height,
            fg_color="#273449",
            hover_color="#334155",
            command=self.open_process_status,
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            queue_actions,
            text="Add Video",
            width=100,
            height=queue_button_height,
            command=self.choose_files,
        ).pack(side="left", padx=(8, 0))
        self.queue_box = ctk.CTkScrollableFrame(
            queue_panel,
            fg_color="#0b1120",
            height=32,
            orientation="horizontal",
            scrollbar_fg_color="#0b1120",
            scrollbar_button_color="#1d5f8c",
            scrollbar_button_hover_color="#38bdf8",
        )
        self.queue_box.pack(fill="both", expand=True, padx=12, pady=(0, 5))
        self._log("Oniflow is ready.")

        bottom = ctk.CTkFrame(shell, fg_color="#101728", corner_radius=0, height=95 if self.compact_layout else 105)
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.pack_propagate(False)
        self.progress = ctk.CTkProgressBar(
            bottom,
            height=6,
            corner_radius=3,
            fg_color="#162238",
            progress_color="#38bdf8",
            border_width=0,
        )
        self.progress.set(0)
        self.progress.pack(fill="x", padx=22, pady=(14, 5))
        info = ctk.CTkFrame(bottom, fg_color="transparent")
        info.pack(fill="x", padx=22)
        ctk.CTkLabel(info, textvariable=self.status, text_color="#cbd5e1").pack(side="left")
        ctk.CTkLabel(info, textvariable=self.eta_text, text_color="#94a3b8").pack(side="right", padx=12)
        ctk.CTkLabel(info, textvariable=self.progress_text, text_color="#38bdf8", font=("Segoe UI", 12, "bold")).pack(
            side="right"
        )
        controls = ctk.CTkFrame(bottom, fg_color="transparent")
        controls.pack(fill="x", padx=22, pady=(7, 14))
        self.cancel_button = ctk.CTkButton(
            controls, text="Stop", width=110, fg_color="#7f1d1d", hover_color="#991b1b", command=self.cancel, state="disabled"
        )
        self.cancel_button.pack(side="right")
        self.pause_button = ctk.CTkButton(
            controls, text="Pause", width=90, fg_color="#92400e", hover_color="#b45309",
            command=self.toggle_pause, state="disabled",
        )
        self.pause_button.pack(side="right", padx=(0, 8))
        self.start_button = ctk.CTkButton(
            controls, text="START INTERPOLATION", width=210, fg_color="#2563eb", hover_color="#1d4ed8", command=self.start
        )
        self.start_button.pack(side="right", padx=8)
        self.preview_button = ctk.CTkButton(
            controls, text="Preview 2s", width=100, fg_color="#273449", hover_color="#334155",
            command=lambda: self.start(preview=True),
        )
        self.preview_button.pack(side="right")
        self._render_queue()
        self._apply_theme(self.root)
        self._set_job_running(False)
        self._light_progress(False)

    def _settings(self, parent: ctk.CTkFrame) -> None:
        ctk.CTkLabel(parent, text="JOB CONFIGURATION", font=("Segoe UI", 14, "bold"), text_color="#f8fafc").pack(
            anchor="w", padx=16, pady=(10, 6)
        )
        profile_card = ctk.CTkFrame(parent, fg_color="#111a2e", corner_radius=9)
        profile_card.pack(fill="x", padx=12, pady=(0, 6))
        # Model is GMFSS or RIFE; picking RIFE shows which RIFE version to run.
        labels = list(self.backend_labels.values())
        families = list(dict.fromkeys(split_model_label(label)[0] for label in labels))
        versions = [version for family, version in map(split_model_label, labels) if family == "RIFE"]
        self.model_family = ctk.StringVar()
        self.rife_version = ctk.StringVar(value=versions[0] if versions else "")
        self._syncing_model = False
        model_row = ctk.CTkFrame(profile_card, fg_color="transparent")
        model_row.pack(fill="x", padx=8, pady=(6, 0))
        model_row.grid_columnconfigure((0, 1), weight=1, uniform="model_fields")
        self.model_family_field = ctk.CTkFrame(model_row, fg_color="transparent")
        self._field(self.model_family_field, "Model", variable=self.model_family, options=families, compact=True)
        self.rife_version_field = ctk.CTkFrame(model_row, fg_color="transparent")
        if versions:
            self._field(self.rife_version_field, "RIFE Version", variable=self.rife_version, options=versions, compact=True)
        self._model_name_changed()
        self.model_family.trace_add("write", self._model_parts_changed)
        self.rife_version.trace_add("write", self._model_parts_changed)
        self.model_name.trace_add("write", self._model_name_changed)

        interpolation_row = ctk.CTkFrame(profile_card, fg_color="transparent")
        interpolation_row.pack(fill="x", padx=8, pady=(0, 6))
        interpolation_row.grid_columnconfigure((0, 1, 2), weight=1, uniform="interpolation_fields")
        multiplier_field = ctk.CTkFrame(interpolation_row, fg_color="transparent")
        multiplier_field.grid(row=0, column=0, sticky="ew")
        quality_field = ctk.CTkFrame(interpolation_row, fg_color="transparent")
        quality_field.grid(row=0, column=1, sticky="ew")
        self._field(
            multiplier_field, "Frame Rate", variable=self.multiplier,
            options=[*FRAME_RATE_CHOICES, CUSTOM_FRAME_RATE], compact=True,
        )
        self._field(
            quality_field, "Interpolation Quality", variable=self.quality,
            options=["Fast", "Normal", "Quality"], compact=True,
        )
        duplicate_field = ctk.CTkFrame(interpolation_row, fg_color="transparent")
        duplicate_field.grid(row=0, column=2, sticky="ew")
        self._field(
            duplicate_field, "Remove Duplicates", variable=self.duplicate_frames,
            options=list(DUPLICATE_FRAME_MODES), compact=True,
        )
        # Shown only while Frame Rate is set to Custom.
        self.custom_fps_field = ctk.CTkFrame(interpolation_row, fg_color="transparent")
        ctk.CTkLabel(
            self.custom_fps_field, text="CUSTOM FPS", font=("Segoe UI", 11, "bold"), text_color="#64748b"
        ).pack(anchor="w", padx=8, pady=(4, 2))
        ctk.CTkEntry(
            self.custom_fps_field,
            textvariable=self.custom_fps,
            fg_color="#162238",
            border_color="#263552",
            text_color="#e2e8f0",
            height=28,
        ).pack(fill="x", padx=8)
        self.multiplier.trace_add("write", self._frame_rate_mode_changed)
        self._frame_rate_mode_changed()

        output_card = ctk.CTkFrame(parent, fg_color="#111a2e", corner_radius=9)
        output_card.pack(fill="x", padx=12, pady=(0, 6))
        output_grid = ctk.CTkFrame(output_card, fg_color="transparent")
        output_grid.pack(fill="x", padx=8, pady=(0, 5))
        output_grid.grid_columnconfigure(0, weight=1, uniform="output_fields")
        output_grid.grid_columnconfigure(1, weight=1, uniform="output_fields")
        output_grid.grid_columnconfigure(2, weight=1, uniform="output_fields")
        output_grid.grid_columnconfigure(3, weight=3, uniform="output_fields")

        format_field = ctk.CTkFrame(output_grid, fg_color="transparent")
        format_field.grid(row=0, column=0, sticky="ew")
        self._field(format_field, "Output Format", variable=self.output_format, options=OUTPUT_FORMATS, compact=True)

        playback_field = ctk.CTkFrame(output_grid, fg_color="transparent")
        playback_field.grid(row=0, column=1, sticky="ew")
        self._field(
            playback_field,
            "Slow Motion",
            variable=self.slow_motion,
            options=["Off", "2x", "4x", "6x", "8x", "10x"],
            compact=True,
        )

        upscale_field = ctk.CTkFrame(output_grid, fg_color="transparent")
        upscale_field.grid(row=0, column=2, sticky="ew")
        self._field(upscale_field, "Upscale", variable=self.upscale, options=list(UPSCALE_FACTORS), compact=True)

        directory_field = ctk.CTkFrame(output_grid, fg_color="transparent")
        directory_field.grid(row=0, column=3, sticky="ew")
        ctk.CTkLabel(directory_field, text="OUTPUT DIRECTORY", font=("Segoe UI", 11, "bold"), text_color="#64748b").pack(
            anchor="w", padx=8, pady=(4, 2)
        )
        output_row = ctk.CTkFrame(directory_field, fg_color="transparent")
        output_row.pack(fill="x", padx=8)
        output_entry = ctk.CTkEntry(
            output_row,
            textvariable=self.output_dir,
            fg_color="#162238",
            border_color="#263552",
            text_color="#e2e8f0",
        )
        output_entry.pack(side="left", fill="x", expand=True)
        # CustomTkinter hides placeholder text on an entry with a variable, so the hint is a label on top.
        hint = ctk.CTkLabel(output_entry, text="Same folder as the video", text_color="#64748b",
                            fg_color="#162238", height=18, cursor="xterm")
        hint.bind("<Button-1>", lambda _event: output_entry.focus_set())

        def show_hint(*_args) -> None:
            if self.output_dir.get() or self.root.focus_get() is output_entry._entry:
                hint.place_forget()
            else:
                hint.place(x=8, rely=0.5, anchor="w")

        self.output_dir.trace_add("write", show_hint)
        output_entry._entry.bind("<FocusIn>", show_hint, add="+")
        output_entry._entry.bind("<FocusOut>", lambda _event: self.root.after(1, show_hint), add="+")
        show_hint()
        ctk.CTkButton(output_row, text="Browse", width=70, command=self.choose_output).pack(side="left", padx=(7, 0))

    def open_settings(self) -> None:
        window = ctk.CTkToplevel(self.root)
        window.title("Oniflow Settings")
        self._apply_window_icon(window)
        window.geometry("820x700")
        window.minsize(720, 600)
        window.configure(fg_color="#090d18")
        window.transient(self.root)
        window.grab_set()
        settings_header = ctk.CTkFrame(window, fg_color="#101728", corner_radius=12, height=76)
        settings_header.pack(fill="x", padx=16, pady=(16, 0))
        settings_header.pack_propagate(False)
        ctk.CTkLabel(
            settings_header, text="SETTINGS", font=("Segoe UI", 20, "bold"), text_color="#f8fafc"
        ).pack(anchor="w", padx=18, pady=(14, 0))
        ctk.CTkLabel(
            settings_header, text="Configure output, interpolation protection, and application behavior.",
            font=("Segoe UI", 11), text_color="#64748b",
        ).pack(anchor="w", padx=18)
        tabs = ctk.CTkTabview(
            window,
            fg_color="#0e1525",
            border_width=1,
            border_color="#18243a",
            segmented_button_fg_color="#1b2940",
            segmented_button_selected_color="#287bb5",
            segmented_button_selected_hover_color="#3292d0",
            segmented_button_unselected_color="#1b2940",
            segmented_button_unselected_hover_color="#273b59",
            text_color="#e2e8f0",
        )
        tabs.pack(fill="both", expand=True, padx=16, pady=(12, 10))
        variables: dict[str, ctk.Variable] = {}
        tab_content: dict[str, ctk.CTkScrollableFrame] = {}

        def option(tab: str, key: str, label: str, values: list[str]) -> None:
            frame = tab_content[tab]
            ctk.CTkLabel(frame, text=label, anchor="w").pack(fill="x", padx=14, pady=(12, 4))
            var = ctk.StringVar(value=str(self.settings[key]))
            variables[key] = var
            ctk.CTkOptionMenu(
                frame,
                variable=var,
                values=values,
                fg_color="#287bb5",
                button_color="#1d5f8c",
                button_hover_color="#3292d0",
                dropdown_fg_color="#162238",
                dropdown_hover_color="#273b59",
                text_color="#f1f5f9",
            ).pack(fill="x", padx=14)

        def entry(tab: str, key: str, label: str) -> None:
            frame = tab_content[tab]
            ctk.CTkLabel(frame, text=label, anchor="w").pack(fill="x", padx=14, pady=(12, 4))
            var = ctk.StringVar(value=str(self.settings[key]))
            variables[key] = var
            ctk.CTkEntry(
                frame,
                textvariable=var,
                fg_color="#162238",
                border_color="#263552",
                text_color="#e2e8f0",
            ).pack(fill="x", padx=14)

        def toggle(tab: str, key: str, label: str) -> None:
            var = ctk.BooleanVar(value=bool(self.settings[key]))
            variables[key] = var
            ctk.CTkSwitch(
                tab_content[tab],
                text=label,
                variable=var,
                fg_color="#1b2940",
                progress_color="#287bb5",
                button_color="#dbeafe",
                button_hover_color="#ffffff",
            ).pack(anchor="w", padx=14, pady=9)

        def guide(tab: str, title: str, text: str) -> None:
            card = ctk.CTkFrame(tab_content[tab], fg_color="#111a2e", border_width=1, border_color="#263552")
            card.pack(fill="x", padx=14, pady=(12, 4))
            ctk.CTkLabel(card, text=title, font=("Segoe UI", 12, "bold"), text_color="#38bdf8").pack(
                anchor="w", padx=12, pady=(9, 2)
            )
            ctk.CTkLabel(card, text=text, text_color="#b6c2d2", wraplength=620, justify="left").pack(
                anchor="w", padx=12, pady=(0, 10)
            )

        for name in ("Job Defaults", "Video Output", "Interpolation", "Performance", "Application", "Advanced"):
            tabs.add(name)
            tabs.tab(name).configure(fg_color="#0e1525")
            content = ctk.CTkScrollableFrame(
                tabs.tab(name),
                fg_color="#0b1120",
                corner_radius=8,
                scrollbar_button_color="#334155",
                scrollbar_button_hover_color="#475569",
            )
            content.pack(fill="both", expand=True, padx=4, pady=4)
            tab_content[name] = content

        option("Job Defaults", "default_backend", "Default Model", list(self.backend_labels.values()))
        option("Job Defaults", "default_multiplier", "Default Frame Rate", FRAME_RATE_CHOICES)
        option(
            "Job Defaults",
            "default_interpolation_quality",
            "Default Interpolation Quality",
            ["Fast", "Normal", "Quality"],
        )
        option("Job Defaults", "default_output_format", "Default Output Format", OUTPUT_FORMATS)
        option("Job Defaults", "default_duplicate_frames", "Default Remove Duplicates", list(DUPLICATE_FRAME_MODES))
        option("Job Defaults", "default_upscale", "Default Upscale", list(UPSCALE_FACTORS))
        option(
            "Job Defaults",
            "default_slow_motion",
            "Default Slow Motion",
            ["Off", "2x", "4x", "6x", "8x", "10x"],
        )
        guide(
            "Job Defaults",
            "How job defaults work",
            "These values are loaded into Job Configuration when Oniflow starts. Saving changes also applies "
            "them to the current job. You can still change each value from the main window at any time. "
            "Output Directory remains automatic and follows the first added video or folder.",
        )

        option("Video Output", "video_codec", "Video Codec", ["AV1", "HEVC", "H.264"])
        option(
            "Video Output",
            "quality_value",
            "Encoding Quality",
            ["High Quality (CQ 14)", "Balanced (CQ 18)", "Small File (CQ 23)"],
        )
        option("Video Output", "bit_depth", "Bit Depth", ["8-bit", "10-bit"])
        option("Video Output", "audio_mode", "Audio", ["Keep Audio", "Mute Audio"])
        toggle("Video Output", "preserve_metadata", "Preserve metadata")
        toggle("Video Output", "preserve_subtitles", "Preserve subtitles for MKV")
        guide(
            "Video Output",
            "How output settings work",
            "Output Format selects the file container. Video Codec controls compatibility and compression. "
            "Encoding Quality controls output detail and file size. It does not change AI interpolation accuracy. "
            "H.264 is always 8-bit. "
            "MOV exports ProRes 422 HQ for editing workflows.",
        )
        guide(
            "Video Output",
            "Upscale",
            "Enlarges the finished video 2x or 4x with an AI model made for anime (Real-ESRGAN). "
            "It works on every new frame, so it adds a lot of time, most of all with high multipliers. "
            "1920x1080 becomes 3840x2160 with 2x. The largest result is 8192 pixels a side.",
        )
        guide(
            "Video Output",
            "Recommended combinations",
            "Best Quality: AV1 + High Quality (CQ 14) + 10-bit\n"
            "Recommended: AV1 + Balanced (CQ 18) + 10-bit\n"
            "Fast and Compatible: H.264 + Balanced (CQ 18) + 8-bit\n"
            "Small File: AV1 + Small File (CQ 23) + 10-bit",
        )
        guide(
            "Video Output",
            "Audio handling",
            "Keep Audio copies the original audio without quality loss. If the source audio is not compatible "
            "with MP4, Oniflow automatically converts it to AAC. Mute Audio removes audio completely.",
        )

        toggle("Interpolation", "scene_protection", "Enable scene-change protection")
        toggle("Interpolation", "held_frame_protection", "Enable held-frame protection")
        entry("Interpolation", "scene_threshold", "Scene-change threshold")
        entry("Interpolation", "static_threshold", "Held-frame threshold")
        guide(
            "Interpolation",
            "Interpolation Quality",
            "Fast is the quickest and uses less VRAM. Normal provides the best balance. "
            "Quality calculates motion at full scale for the highest accuracy.",
        )
        guide(
            "Interpolation",
            "Remove Duplicates",
            "Anime often repeats each drawing for 2 or 3 frames, so the result still stutters. This moves evenly "
            "from one drawing to the next instead. Length and audio timing stay the same.\n"
            "Auto: repeats of up to 3 frames that are nearly identical.\n"
            "Strong: longer repeats and noisier video, but small movements may be skipped.\n"
            "Longer pauses stay still. Scenes where only the background keeps moving are not changed.",
        )
        guide(
            "Interpolation",
            "Protection guide",
            "Keep Scene-Change Protection enabled to prevent mixed frames between cuts. "
            "Cuts are found by following the motion between frames, so fast action is not mistaken for a cut. "
            "Keep Held-Frame Protection enabled for anime and static shots. "
            "Only adjust thresholds when default protection incorrectly skips real motion.",
        )
        guide(
            "Interpolation",
            "Threshold reference",
            "Frame difference <= Held-Frame Threshold: repeat the original frame.\n"
            "Difference left after following the motion >= Scene-Change Threshold: "
            "protect the cut and do not blend frames.\n"
            "Anything else: run AI interpolation.\n\n"
            "Lower Scene-Change Threshold: detects more cuts, but may hold very fast motion.\n"
            "Higher Scene-Change Threshold: detects fewer cuts, but may blend scene changes.\n"
            "Higher Held-Frame Threshold: treats more subtle motion as static.\n"
            "Recommended defaults: Scene 0.12, Held Frame 0.002.",
        )
        performance_frame = tab_content["Performance"]
        ctk.CTkLabel(performance_frame, text="Temporary Cache Folder", anchor="w").pack(
            fill="x", padx=14, pady=(12, 4)
        )
        temp_var = ctk.StringVar(value=str(self.settings["temp_dir"]))
        variables["temp_dir"] = temp_var
        temp_row = ctk.CTkFrame(performance_frame, fg_color="transparent")
        temp_row.pack(fill="x", padx=14)
        ctk.CTkEntry(
            temp_row,
            textvariable=temp_var,
            state="disabled",
            fg_color="#162238",
            border_color="#263552",
            text_color="#e2e8f0",
        ).pack(side="left", fill="x", expand=True)

        def browse_temp() -> None:
            selected = filedialog.askdirectory(
                title="Select Temporary Cache Folder",
                initialdir=temp_var.get() or str(ROOT),
                parent=window,
            )
            if selected:
                temp_var.set(selected)

        ctk.CTkButton(temp_row, text="Browse", width=72, command=browse_temp).pack(side="left", padx=(7, 0))
        ctk.CTkButton(temp_row, text="Clear", width=58, fg_color="#475569", command=lambda: temp_var.set("")).pack(
            side="left", padx=(7, 0)
        )
        ctk.CTkLabel(
            performance_frame,
            text="Leave empty to use the automatic Windows temporary folder.",
            text_color="#94a3b8",
            anchor="w",
        ).pack(fill="x", padx=14, pady=(4, 2))
        toggle("Performance", "delete_cache", "Delete cache after completion")
        toggle("Performance", "mixed_precision", "Enable mixed precision acceleration")
        self._build_tensorrt_card(tab_content["Performance"], window)
        option(
            "Performance",
            "uhd_mode",
            "4K Processing Mode",
            ["Auto (Recommended)", "Full Resolution", "Memory Saver"],
        )
        option("Performance", "gpu_usage_limit", "GPU Usage Limit", ["100%", "80%", "60%", "40%"])
        ctk.CTkLabel(
            tab_content["Performance"],
            text="The active GPU is selected automatically. Queue items run one at a time to keep VRAM usage stable.",
            text_color="#94a3b8",
            wraplength=620,
            justify="left",
        ).pack(anchor="w", padx=14, pady=16)
        guide(
            "Performance",
            "Performance presets",
            "Use Fast on lower-VRAM GPUs. Use Normal for most RTX GPUs. Use Quality when output accuracy matters most.",
        )
        guide(
            "Performance",
            "Mixed precision acceleration",
            "Keep mixed precision enabled on RTX GPUs for faster interpolation and lower VRAM usage. "
            "Disable it only when an older GPU produces errors or corrupted frames.",
        )
        guide(
            "Performance",
            "4K processing",
            "Auto protects 4K jobs from VRAM errors while preserving full output resolution. "
            "Full Resolution calculates motion at the selected quality scale and requires more VRAM. "
            "Memory Saver uses a reduced motion scale for difficult videos. Output resolution does not change.",
        )
        guide(
            "Performance",
            "GPU usage limit",
            "Lower limits add a short delay between processed frames. This keeps the computer more responsive, "
            "but increases total processing time.",
        )

        toggle("Application", "open_output", "Open output folder after completion")
        toggle("Application", "notify_complete", "Show completion notification")
        toggle("Application", "confirm_exit", "Confirm before closing during processing")
        toggle("Application", "save_logs", "Save process logs")
        toggle("Application", "auto_check_updates", "Check for updates automatically")
        if DISCORD_APP_ID:
            toggle("Application", "discord_activity", "Show Oniflow on my Discord profile (never the video names)")
        self._build_theme_card(tab_content["Application"], window)
        self._build_ae_extension_card(tab_content["Application"], window)
        self._build_onicaption_card(tab_content["Application"], window)
        creator_card = ctk.CTkFrame(
            tab_content["Application"], fg_color="#111a2e", border_width=1, border_color="#263552"
        )
        creator_card.pack(fill="x", padx=14, pady=(18, 8))
        ctk.CTkLabel(
            creator_card, text="CREATOR", font=("Segoe UI", 12, "bold"), text_color="#38bdf8"
        ).pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(
            creator_card,
            text="Created by Oniven. Follow the creator or send suggestions through email.",
            text_color="#b6c2d2",
            wraplength=620,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 10))
        creator_actions = ctk.CTkFrame(creator_card, fg_color="transparent")
        creator_actions.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkButton(
            creator_actions,
            text="TikTok @oniven",
            command=lambda: webbrowser.open("https://www.tiktok.com/@oniven"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            creator_actions,
            text="Instagram @oniven.tt",
            command=lambda: webbrowser.open("https://www.instagram.com/oniven.tt/"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            creator_actions,
            text="Email Suggestions",
            fg_color="#475569",
            hover_color="#64748b",
            command=lambda: webbrowser.open("mailto:oniven1507@gmail.com?subject=Oniflow%20Suggestion"),
        ).pack(side="left")

        ctk.CTkLabel(
            tab_content["Advanced"],
            text=f"Oniflow {APP_VERSION}\nDevice compatibility is checked automatically at startup. "
            "Technical logs are stored in the logs folder.",
            text_color="#94a3b8",
            wraplength=620,
            justify="left",
        ).pack(anchor="w", padx=14, pady=18)
        ctk.CTkButton(
            tab_content["Advanced"], text="Open Help", command=lambda: os.startfile(ROOT / "HELP.md")
        ).pack(anchor="w", padx=14, pady=8)
        ctk.CTkButton(
            tab_content["Advanced"], text="Open Third-Party Notices",
            command=lambda: os.startfile(ROOT / "THIRD_PARTY_NOTICES.md"),
        ).pack(anchor="w", padx=14, pady=8)
        ctk.CTkButton(
            tab_content["Advanced"],
            text="Check for Updates",
            fg_color="#287bb5",
            hover_color="#3292d0",
            command=lambda: self.check_for_updates(window),
        ).pack(anchor="w", padx=14, pady=8)

        def save() -> None:
            try:
                updated = dict(self.settings)
                for key, var in variables.items():
                    value = var.get()
                    if key in {"scene_threshold", "static_threshold"}:
                        value = float(value)
                    updated[key] = value
                scene_threshold = float(updated["scene_threshold"])
                static_threshold = float(updated["static_threshold"])
                if not 0 < scene_threshold <= 1:
                    raise ValueError("Scene-change threshold must be greater than 0 and no higher than 1.")
                if not 0 <= static_threshold < scene_threshold:
                    raise ValueError("Held-frame threshold must be lower than the scene-change threshold.")
                self.settings = updated
                self._save_settings_file(self.settings)
                self._apply_job_defaults()
                self._log("Settings saved.")
                window.destroy()
            except ValueError as exc:
                messagebox.showerror("Settings", str(exc) or "Threshold values must be valid numbers.", parent=window)
            except OSError as exc:
                messagebox.showerror("Settings", f"Oniflow could not save the settings.\n\n{exc}", parent=window)

        actions = ctk.CTkFrame(window, fg_color="#101728", corner_radius=10)
        actions.pack(fill="x", padx=16, pady=(0, 16))
        ctk.CTkButton(actions, text="Save Changes", width=130, command=save).pack(side="right", padx=(8, 12), pady=10)
        ctk.CTkButton(
            actions, text="Reset to Default", width=130, fg_color="#475569", hover_color="#64748b",
            command=lambda: self._reset_settings(window)
        ).pack(side="right", pady=10)
        self._apply_theme(window)

    def open_access(self) -> None:
        if not ACCESS_FEATURE_ENABLED:
            return
        if self.access_window and self.access_window.winfo_exists():
            self.access_window.focus()
            return
        try:
            self._sync_server_access()
        except (ValueError, OSError) as exc:
            self._log(f"Activation server status unavailable: {exc}")
        self.access_state = normalize_access_state(self.access_state)
        self._save_access_state()
        pro_active = is_pro_access(self.access_state)
        clips_used = int(self.access_state["clips_used"])
        clips_available = max(0, FREE_DAILY_CLIP_LIMIT - clips_used)
        expiry = pro_expiry(self.access_state)
        window = ctk.CTkToplevel(self.root)
        self.access_window = window
        window.title("Oniflow Access & Subscription")
        self._apply_window_icon(window)
        window.geometry("680x600")
        window.resizable(False, False)
        window.configure(fg_color="#090d18")
        window.transient(self.root)
        window.grab_set()

        header = ctk.CTkFrame(window, fg_color="#101728", corner_radius=12, height=88)
        header.pack(fill="x", padx=18, pady=(18, 12))
        header.pack_propagate(False)
        ctk.CTkLabel(
            header, text="ACCESS & SUBSCRIPTION", font=("Segoe UI", 20, "bold"), text_color="#f8fafc"
        ).pack(anchor="w", padx=18, pady=(14, 0))
        ctk.CTkLabel(
            header,
            text="Manage daily access and redeem Oniflow Pro codes.",
            font=("Segoe UI", 11),
            text_color="#94a3b8",
        ).pack(anchor="w", padx=18, pady=(2, 0))

        status_card = ctk.CTkFrame(window, fg_color="#111a2e", border_width=1, border_color="#263552")
        status_card.pack(fill="x", padx=18, pady=(0, 10))
        ctk.CTkLabel(
            status_card,
            text="ONIFLOW PRO" if pro_active else "FREE PLAN",
            font=("Segoe UI", 14, "bold"),
            text_color="#c4b5fd" if pro_active else "#38bdf8",
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 2))
        ctk.CTkLabel(
            status_card,
            text=(
                "Unlimited clips available"
                if pro_active
                else f"{clips_available} of {FREE_DAILY_CLIP_LIMIT} clips available today"
            ),
            font=("Segoe UI", 13, "bold"),
            text_color="#e2e8f0",
        ).grid(row=1, column=0, sticky="w", padx=16)
        ctk.CTkLabel(
            status_card,
            text=(
                f"Pro access is active until {expiry.astimezone().strftime('%B %d, %Y')}."
                if pro_active and expiry
                else "Only successfully processed clips count toward the daily quota."
            ),
            text_color="#94a3b8",
        ).grid(row=2, column=0, sticky="w", padx=16, pady=(2, 14))
        ctk.CTkLabel(
            status_card,
            text="ACTIVE\nPRO" if pro_active else "RESETS\nDAILY",
            font=("Segoe UI", 12, "bold"),
            text_color="#c4b5fd" if pro_active else "#f59e0b",
        ).grid(row=0, column=1, rowspan=3, padx=20)
        status_card.grid_columnconfigure(0, weight=1)

        plans = ctk.CTkFrame(window, fg_color="transparent")
        plans.pack(fill="x", padx=18, pady=4)
        plans.grid_columnconfigure((0, 1), weight=1, uniform="plan")
        free_card = ctk.CTkFrame(plans, fg_color="#0e1525", border_width=1, border_color="#263552")
        free_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        pro_card = ctk.CTkFrame(plans, fg_color="#0e1525", border_width=1, border_color="#7c3aed")
        pro_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ctk.CTkLabel(free_card, text="FREE", font=("Segoe UI", 15, "bold"), text_color="#e2e8f0").pack(
            anchor="w", padx=14, pady=(14, 4)
        )
        ctk.CTkLabel(
            free_card, text="15 clips per day\nWait for daily cooldown\nCore interpolation features",
            justify="left", text_color="#94a3b8",
        ).pack(anchor="w", padx=14, pady=(0, 14))
        ctk.CTkLabel(pro_card, text="ONIFLOW PRO", font=("Segoe UI", 15, "bold"), text_color="#c4b5fd").pack(
            anchor="w", padx=14, pady=(14, 4)
        )
        ctk.CTkLabel(
            pro_card, text="Unlimited clips\nNo cooldown\nPriority features",
            justify="left", text_color="#94a3b8",
        ).pack(anchor="w", padx=14, pady=(0, 8))
        ctk.CTkButton(
            pro_card,
            text="Subscribe (Coming Soon)",
            state="disabled",
            fg_color="#7c3aed",
        ).pack(fill="x", padx=14, pady=(0, 14))

        redeem = ctk.CTkFrame(window, fg_color="#111a2e", border_width=1, border_color="#263552")
        redeem.pack(fill="x", padx=18, pady=(10, 8))
        ctk.CTkLabel(
            redeem, text="REDEEM ACCESS CODE", font=("Segoe UI", 13, "bold"), text_color="#e2e8f0"
        ).pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(
            redeem,
            text="Enter a valid access code to unlock Oniflow Pro for a limited period.",
            text_color="#94a3b8",
        ).pack(anchor="w", padx=14)
        code_row = ctk.CTkFrame(redeem, fg_color="transparent")
        code_row.pack(fill="x", padx=14, pady=(10, 14))
        code_entry = ctk.CTkEntry(
            code_row, placeholder_text="Enter access code", fg_color="#162238", border_color="#263552"
        )
        code_entry.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            code_row,
            text="Redeem Code",
            width=140,
            command=lambda: self._redeem_code(code_entry.get(), window),
        ).pack(side="left", padx=(8, 0))
        ctk.CTkLabel(
            window,
            text="Subscriptions through online payment are not available yet. Redeem codes are active.",
            text_color="#64748b",
            wraplength=620,
        ).pack(padx=18, pady=(6, 0))
        self._apply_theme(window)

    def _redeem_code(self, code: str, window: ctk.CTkToplevel) -> None:
        try:
            server_url = self._activation_server_url()
            if not server_url:
                raise ValueError("The activation server is not configured.")
            response = self._activation_request(
                "/activate",
                {
                    "code": code,
                    "device_id": self._device_id(),
                    "device_name": os.environ.get("COMPUTERNAME", "Windows PC"),
                },
            )
            self._apply_server_access(response)
            expiry = pro_expiry(self.access_state)
            expiry_text = expiry.astimezone().strftime("%B %d, %Y") if expiry else "unknown"
            self._log(f"Oniflow Pro access activated until {expiry_text}.")
            messagebox.showinfo("Access Code", f"Oniflow Pro is active until {expiry_text}.", parent=window)
            window.destroy()
            self.access_window = None
        except (ValueError, OSError) as exc:
            messagebox.showerror("Access Code", str(exc), parent=window)

    def _reset_settings(self, window: ctk.CTkToplevel) -> None:
        if not messagebox.askyesno(
            "Reset to Default",
            "Put every setting back to its default, including the colour and background?",
            parent=window,
        ):
            return
        # When updates were last checked is a record, not a choice, so it stays.
        self.settings = {**DEFAULT_SETTINGS, "last_update_check": self.settings.get("last_update_check", "")}
        self._save_settings_file(self.settings)
        self._apply_job_defaults()
        window.destroy()
        self._apply_appearance()
        self._log("Settings restored to defaults.")

    def _apply_job_defaults(self) -> None:
        default_backend = str(self.settings.get("default_backend", self.backend_labels[self.available_backend_ids[0]]))
        if default_backend not in self.backend_labels.values():
            default_backend = self.backend_labels[self.available_backend_ids[0]]
        self.model_name.set(default_backend)
        self.multiplier.set(str(self.settings["default_multiplier"]))
        self.quality.set(str(self.settings["default_interpolation_quality"]))
        self.output_format.set(str(self.settings["default_output_format"]))
        self.slow_motion.set(str(self.settings["default_slow_motion"]))
        self.duplicate_frames.set(str(self.settings["default_duplicate_frames"]))
        self.upscale.set(str(self.settings["default_upscale"]))

    @staticmethod
    def _load_settings() -> dict[str, object]:
        return load_settings()

    @staticmethod
    def _load_access_state() -> dict[str, object]:
        if ACCESS_PATH.exists():
            try:
                return normalize_access_state(json.loads(ACCESS_PATH.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass
        return normalize_access_state()

    def _save_access_state(self) -> None:
        APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
        temporary = ACCESS_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.access_state, indent=2), encoding="utf-8")
        temporary.replace(ACCESS_PATH)

    @staticmethod
    def _activation_server_url() -> str:
        if not ACTIVATION_CONFIG_PATH.exists():
            return ""
        try:
            config = json.loads(ACTIVATION_CONFIG_PATH.read_text(encoding="utf-8"))
            url = str(config.get("server_url", "")).strip().rstrip("/")
            local = urllib.parse.urlparse(url).hostname in {"127.0.0.1", "localhost"}
            return url if url.startswith("https://") or local else ""
        except (OSError, json.JSONDecodeError):
            return ""

    @staticmethod
    def _device_id() -> str:
        raw = f"{os.environ.get('COMPUTERNAME', '')}|{uuid.getnode()}"
        if sys.platform == "win32":
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                    raw = str(winreg.QueryValueEx(key, "MachineGuid")[0])
            except OSError:
                pass
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def _activation_request(cls, endpoint: str, payload: dict[str, object]) -> dict[str, object]:
        server_url = cls._activation_server_url()
        if not server_url:
            raise ValueError("The activation server is not configured.")
        request = urllib.request.Request(
            f"{server_url}{endpoint}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=8, context=https_context()) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                result = json.loads(exc.read().decode("utf-8"))
                raise ValueError(str(result.get("error", "Activation request failed."))) from exc
            except json.JSONDecodeError:
                raise ValueError("Activation request failed.") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise OSError("The activation server is unavailable. Check your internet connection.") from exc
        if not result.get("ok"):
            raise ValueError(str(result.get("error", "Activation request failed.")))
        return result

    def _apply_server_access(self, response: dict[str, object]) -> None:
        self.access_state = normalize_access_state(self.access_state)
        if response.get("token"):
            self.access_state["server_token"] = str(response["token"])
        self.access_state["clips_used"] = int(response.get("clips_used", 0))
        self.access_state["pro_until"] = str(response.get("pro_until", ""))
        self._save_access_state()
        self._update_access_summary()

    def _sync_server_access(self) -> None:
        if not self._activation_server_url():
            return
        token = str(self.access_state.get("server_token", ""))
        if not token:
            response = self._activation_request(
                "/register",
                {
                    "device_id": self._device_id(),
                    "device_name": os.environ.get("COMPUTERNAME", "Windows PC"),
                },
            )
            self._apply_server_access(response)
            token = str(self.access_state["server_token"])
        response = self._activation_request(
            "/status", {"device_id": self._device_id(), "token": token}
        )
        self._apply_server_access(response)

    def _update_access_summary(self) -> None:
        self.access_state = normalize_access_state(self.access_state)
        if is_pro_access(self.access_state):
            expiry = pro_expiry(self.access_state)
            label = expiry.astimezone().strftime("%b %d") if expiry else "ACTIVE"
            self.access_summary.set(f"PRO  {label}")
            return
        available = max(0, FREE_DAILY_CLIP_LIMIT - int(self.access_state["clips_used"]))
        self.access_summary.set(f"FREE  {available}/{FREE_DAILY_CLIP_LIMIT}")

    def _record_successful_clip(self) -> None:
        if not ACCESS_FEATURE_ENABLED:
            return
        token = str(self.access_state.get("server_token", ""))
        if self._activation_server_url() and token:
            try:
                response = self._activation_request(
                    "/consume", {"device_id": self._device_id(), "token": token}
                )
                self._apply_server_access(response)
            except (ValueError, OSError) as exc:
                self._log(f"Access server update failed: {exc}")
            return
        self.access_state = normalize_access_state(self.access_state)
        if not is_pro_access(self.access_state):
            self.access_state["clips_used"] = int(self.access_state["clips_used"]) + 1
            self._save_access_state()
        self._update_access_summary()

    def _has_queue_access(self) -> bool:
        if not ACCESS_FEATURE_ENABLED:
            return True
        try:
            self._sync_server_access()
        except (ValueError, OSError) as exc:
            messagebox.showwarning("Activation Server", str(exc))
            return False
        self.access_state = normalize_access_state(self.access_state)
        self._save_access_state()
        self._update_access_summary()
        if is_pro_access(self.access_state):
            return True
        available = max(0, FREE_DAILY_CLIP_LIMIT - int(self.access_state["clips_used"]))
        if len(self.items) <= available:
            return True
        messagebox.showwarning(
            "Daily Clip Limit",
            f"This queue contains {len(self.items)} clips, but only {available} free clips remain today.\n\n"
            "Reduce the queue, wait for the daily reset, or redeem an Oniflow Pro access code.",
        )
        return False

    def _field(
        self,
        parent: ctk.CTkFrame,
        label: str,
        value: str | None = None,
        variable: ctk.StringVar | None = None,
        options: list[str] | None = None,
        compact: bool = False,
    ) -> None:
        horizontal_padding = 8 if compact else 16
        label_padding = (4, 2) if compact else (17, 5)
        ctk.CTkLabel(parent, text=label.upper(), font=("Segoe UI", 11, "bold"), text_color="#64748b").pack(
            anchor="w", padx=horizontal_padding, pady=label_padding
        )
        if options and variable:
            ctk.CTkOptionMenu(
                parent,
                values=options,
                variable=variable,
                fg_color="#287bb5",
                button_color="#1d5f8c",
                button_hover_color="#3292d0",
                dropdown_fg_color="#162238",
                dropdown_hover_color="#273b59",
                text_color="#f1f5f9",
                height=28 if compact else 32,
            ).pack(fill="x", padx=horizontal_padding)
        elif variable:
            ctk.CTkEntry(
                parent,
                textvariable=variable,
                state="disabled",
                fg_color="#162238",
                border_color="#263552",
                text_color="#e2e8f0",
                height=28 if compact else 32,
            ).pack(fill="x", padx=horizontal_padding)
        else:
            entry = ctk.CTkEntry(
                parent, fg_color="#162238", border_color="#263552", text_color="#e2e8f0"
            )
            entry.insert(0, value or "")
            entry.configure(state="disabled")
            entry.pack(fill="x", padx=horizontal_padding)

    def _model_parts_changed(self, *_args: object) -> None:
        if self._syncing_model:
            return
        label = join_model_label(self.model_family.get(), self.rife_version.get())
        if label in self.backend_labels.values():
            self.model_name.set(label)
        self._layout_model_fields()

    def _model_name_changed(self, *_args: object) -> None:
        # Keeps the two menus in step when the model is set elsewhere (job defaults, settings reset).
        family, version = split_model_label(self.model_name.get())
        self._syncing_model = True
        self.model_family.set(family)
        if version:
            self.rife_version.set(version)
        self._syncing_model = False
        self._layout_model_fields()

    def _layout_model_fields(self) -> None:
        if self.model_family.get() == "RIFE":
            self.model_family_field.grid(row=0, column=0, columnspan=1, sticky="ew")
            self.rife_version_field.grid(row=0, column=1, sticky="ew")
        else:
            self.model_family_field.grid(row=0, column=0, columnspan=2, sticky="ew")
            self.rife_version_field.grid_remove()

    def _frame_rate_mode_changed(self, *_args: object) -> None:
        if self.multiplier.get() == CUSTOM_FRAME_RATE:
            self.custom_fps_field.grid(row=1, column=0, sticky="ew")
        else:
            self.custom_fps_field.grid_remove()

    def _frame_rate_choice(self) -> str:
        """The selected frame rate, e.g. "4x" or "60 fps"; raises ValueError for a bad custom value."""
        choice = self.multiplier.get()
        if choice == CUSTOM_FRAME_RATE:
            return custom_frame_rate_choice(self.custom_fps.get())
        return choice

    def _model_changed(self, *_args: object) -> None:
        self._log(f"Model selected: {self.model_name.get()}")

    def choose_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Select Video",
            filetypes=[("Video", "*.mkv *.mp4 *.mov *.webm *.avi *.m4v *.ts *.m2ts"), ("All Files", "*.*")],
        )
        self.add_paths([Path(path) for path in paths])

    def choose_output(self) -> None:
        initial_dir = self.output_dir.get() or (str(self.items[0].path.parent) if self.items else str(ROOT))
        selected = filedialog.askdirectory(initialdir=initial_dir)
        if selected:
            self.output_dir.set(selected)

    def handle_drop(self, event: object) -> None:
        self.add_paths([Path(path) for path in self.root.tk.splitlist(event.data)])

    def add_paths(self, paths: list[Path]) -> None:
        current = self.output_dir.get().strip()
        if paths and (not current or current == self.automatic_output and not self.items):
            first_path = paths[0].resolve()
            self.automatic_output = str(first_path if first_path.is_dir() else first_path.parent)
            self.output_dir.set(self.automatic_output)
        candidates: list[Path] = []
        for path in paths:
            candidates.extend(path.iterdir() if path.is_dir() else [path])
        known = {item.path for item in self.items}
        for path in candidates:
            resolved = path.resolve()
            if resolved.is_file() and resolved.suffix.lower() in VIDEO_EXTENSIONS and resolved not in known:
                item = QueueItem(resolved)
                self.items.append(item)
                self.process_status.append(item)
                known.add(resolved)
        self._render_queue()
        self._render_process_status()
        self.status.set(f"{len(self.items)} video(s) in queue")

    def _render_queue(self) -> None:
        for child in self.queue_box.winfo_children():
            child.destroy()
        scrollbar = getattr(self.queue_box, "_scrollbar", None)
        if not self.items:
            ctk.CTkLabel(
                self.queue_box, text="No videos yet. Drop one above or click Add Video.", text_color="#64748b"
            ).pack(side="left", padx=16)
            if scrollbar is not None:
                scrollbar.grid_remove()
        elif scrollbar is not None:
            scrollbar.grid()
        for item in self.items:
            row = ctk.CTkFrame(self.queue_box, fg_color="#111a2e", width=280, height=48)
            row.pack(side="left", fill="y", padx=(0, 8))
            row.pack_propagate(False)
            ctk.CTkLabel(row, text=item.path.name, text_color="#e2e8f0", anchor="w").pack(
                side="left", fill="x", expand=True, padx=12
            )
            ctk.CTkButton(
                row,
                text="X",
                width=28,
                height=26,
                fg_color="#7f1d1d",
                hover_color="#991b1b",
                command=lambda current=item: self.remove_queue_item(current),
            ).pack(side="right", padx=(0, 6))
        self._apply_theme(self.queue_box)

    def remove_queue_item(self, item: QueueItem) -> None:
        if self.start_button.cget("state") == "disabled":
            return
        if item in self.items:
            self.items.remove(item)
            if item in self.process_status:
                self.process_status.remove(item)
            self._render_queue()
            self._render_process_status()
            self.status.set(f"{len(self.items)} video(s) in queue")

    def open_process_status(self) -> None:
        if self.status_window and self.status_window.winfo_exists():
            self.status_window.focus()
            return
        window = ctk.CTkToplevel(self.root)
        self.status_window = window
        window.title("Oniflow Process Status")
        self._apply_window_icon(window)
        window.geometry("760x520")
        window.minsize(620, 420)
        window.configure(fg_color="#090d18")
        window.transient(self.root)
        header = ctk.CTkFrame(window, fg_color="#101728", corner_radius=12)
        header.pack(fill="x", padx=16, pady=(16, 10))
        ctk.CTkLabel(header, text="PROCESS STATUS", font=("Segoe UI", 18, "bold"), text_color="#f8fafc").pack(
            side="left", padx=16, pady=14
        )
        ctk.CTkLabel(
            header, textvariable=self.status_total, font=("Segoe UI", 10), text_color="#64748b"
        ).pack(side="left", pady=16)
        ctk.CTkButton(
            header, text="Clear Status", width=110, fg_color="#7f1d1d", hover_color="#991b1b",
            command=self.clear_process_status,
        ).pack(side="right", padx=14, pady=10)
        ctk.CTkButton(
            header,
            text="Clear Queue",
            width=110,
            fg_color="#273449",
            hover_color="#334155",
            command=self.clear_status_queue,
        ).pack(side="right", pady=10)
        self.status_box = ctk.CTkScrollableFrame(
            window, fg_color="#0b1120", border_width=1, border_color="#18243a"
        )
        self.status_box.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self._render_process_status()
        self._apply_theme(window)

    def _render_process_status(self) -> None:
        self.status_total.set(f"{len(self.process_status)} video{'s' if len(self.process_status) != 1 else ''} total")
        if not self.status_box or not self.status_box.winfo_exists():
            return
        for child in self.status_box.winfo_children():
            child.destroy()
        if not self.process_status:
            ctk.CTkLabel(self.status_box, text="No recent processes", text_color="#64748b").pack(pady=30)
        for item in self.process_status:
            row = ctk.CTkFrame(self.status_box, fg_color="#111a2e", height=66)
            row.pack(fill="x", padx=4, pady=4)
            row.pack_propagate(False)
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="both", expand=True, padx=12, pady=6)
            ctk.CTkLabel(info, text=item.path.name, anchor="w", text_color="#e2e8f0").pack(fill="x")
            ctk.CTkLabel(info, text=str(item.path), anchor="w", text_color="#64748b", font=("Segoe UI", 10)).pack(
                fill="x"
            )
            color = (
                "#22c55e" if item.status == "Success"
                else "#38bdf8" if item.status == "Processing"
                else "#94a3b8" if item.status == "Queued"
                else "#f59e0b" if item.status == "Cancelled"
                else "#ef4444"
            )
            ctk.CTkLabel(row, text=item.status, text_color=color, width=85).pack(side="right", padx=8)
            ctk.CTkButton(
                row, text="X", width=30, height=28, fg_color="#7f1d1d", hover_color="#991b1b",
                command=lambda current=item: self.remove_process_status_item(current),
            ).pack(side="right", padx=(0, 8))
        self._apply_theme(self.status_box)

    def remove_process_status_item(self, item: QueueItem) -> None:
        if item in self.process_status and item.status != "Processing":
            self.process_status.remove(item)
            if item in self.items:
                self.items.remove(item)
                self._render_queue()
            self._render_process_status()

    def clear_process_status(self) -> None:
        self.process_status = [item for item in self.process_status if item.status in {"Queued", "Processing"}]
        self._render_process_status()

    def clear_status_queue(self) -> None:
        if self.start_button.cget("state") == "disabled":
            return
        queued_items = {id(item) for item in self.items}
        self.items.clear()
        self.process_status = [item for item in self.process_status if id(item) not in queued_items]
        self.output_dir.set("")
        self._render_queue()
        self._render_process_status()
        self.status.set("Queue is empty")

    def clear_files(self) -> None:
        if self.start_button.cget("state") == "disabled":
            return
        self.items.clear()
        self.process_status = [item for item in self.process_status if item.status in {"Success", "Failed", "Processing"}]
        self.output_dir.set("")
        self._render_queue()
        self._render_process_status()
        self.status.set("Queue is empty")

    def start(self, preview: bool = False) -> None:
        if not self.items:
            messagebox.showwarning("Empty Queue", "Add at least one video before starting.")
            return
        security_ok, security_message = verify_runtime_access(
            ROOT, require_manifest=(ROOT / "integrity-manifest.json").is_file()
        )
        if not security_ok:
            self._log(f"Security check failed: {security_message}")
            messagebox.showerror("Oniflow Security", security_message)
            return
        if not self._has_queue_access():
            return
        items = self.items[:1] if preview else list(self.items)
        if preview:
            output = PREVIEW_DIR
        else:
            if not self.output_dir.get().strip():
                self.output_dir.set(str(self.items[0].path.parent))
            output = Path(self.output_dir.get())
        try:
            output.mkdir(parents=True, exist_ok=True)
            free_space = shutil.disk_usage(output).free
        except OSError as exc:
            messagebox.showerror("Output Directory", f"Oniflow cannot use the selected output directory.\n\n{exc}")
            return
        if free_space < 1024**3:
            messagebox.showerror("Storage", "Less than 1 GB of free space is available in the output directory.")
            return
        try:
            frame_rate = self._frame_rate_choice()
        except ValueError as exc:
            messagebox.showerror("Custom Frame Rate", str(exc))
            return
        for item in items:
            try:
                info = probe_video(item.path)
            except (PipelineError, subprocess.CalledProcessError, OSError) as exc:
                messagebox.showerror("Invalid Video", f"{item.path.name}\n\n{exc}")
                return
            if frame_rate_target(frame_rate, info.fps) <= info.fps + 0.01:
                messagebox.showerror(
                    "Frame Rate",
                    f"{item.path.name} is already {format_output_fps(info.fps)} fps.\n\n"
                    "Choose a frame rate higher than the source, or a multiplier such as 2x.",
                )
                return
            try:
                check_upscale(info, int(UPSCALE_FACTORS[self.upscale.get()]))
            except PipelineError as exc:
                messagebox.showerror("Upscale", f"{item.path.name}\n\n{exc}")
                return
            if info.width >= 3840 or info.height >= 2160:
                mode = str(self.settings["uhd_mode"])
                self._log(f"4K input detected: {item.path.name} | 4K Processing Mode: {mode}")
        try:
            if not preview:
                self._log_job_estimate()
            runtime_config = self._write_runtime_config()
        except (OSError, KeyError, ValueError) as exc:
            message = f"Oniflow could not prepare the interpolation job.\n\n{exc}"
            self._log(f"ERROR: Job preparation failed: {exc}")
            messagebox.showerror("Cannot Start Processing", message)
            return
        self.cancelled = False
        self.paused = False
        self.started_at = time.monotonic()
        self.previewing = preview
        self.preview_result = None
        if not preview:
            clear_previews()
            for item in self.items:
                item.status = "Queued"
            self._render_process_status()
        self.progress.set(0)  # not the end of the job before
        self._set_job_running(True)
        self._light_progress(False)
        self.progress_text.set("0%")
        self.eta_text.set("ETA --:--")
        job_config = {
            "backend": next(
                (backend for backend, label in self.backend_labels.items() if label == self.model_name.get()),
                self.available_backend_ids[0],
            ),
            "mode": "anime",
            "extension": output_extension(self.output_format.get()),
            "frame_rate": frame_rate,
            "slow_motion_factor": (
                self.slow_motion.get().removesuffix("x") if self.slow_motion.get() != "Off" else "1"
            ),
            "scale": QUALITY_SCALES[self.quality.get()],
            "remove_duplicates": DUPLICATE_FRAME_MODES[self.duplicate_frames.get()],
            "upscale": UPSCALE_FACTORS[self.upscale.get()],
            "runtime_config": runtime_config,
        }
        if preview:
            threading.Thread(target=self._run_preview, args=(items[0].path, output, job_config), daemon=True).start()
        else:
            threading.Thread(target=self._run_queue, args=(items, output, job_config), daemon=True).start()

    def _run_preview(self, source: Path, folder: Path, job_config: dict[str, object]) -> None:
        """Interpolate a short piece of the first video with the current settings, then play it."""
        clip = folder / f"{source.stem}_preview.mkv"
        try:
            clear_previews()
            self.events.put(("log", f"Preview: {PREVIEW_SECONDS:g} seconds from the middle of {source.name}"))
            cut_preview_clip(source, clip)
        except Exception as exc:
            self.events.put(("log", f"ERROR: The preview could not be prepared: {exc}"))
            self.events.put(("done", 1))
            return
        if self.cancelled:
            self.events.put(("done", 0))
            return
        self._run_queue([QueueItem(clip)], folder, job_config, preview=True)
        clip.unlink(missing_ok=True)

    def _run_queue(
        self, queue_snapshot: list[QueueItem], output_dir: Path, job_config: dict[str, object], preview: bool = False
    ) -> None:
        failures = 0
        total_files = len(queue_snapshot)
        mode = str(job_config["mode"])
        backend = str(job_config["backend"])
        extension = str(job_config["extension"])
        frame_rate = str(job_config["frame_rate"])
        slow_motion_factor = str(job_config["slow_motion_factor"])
        runtime_config = Path(job_config["runtime_config"])
        try:
            if total_files > 1:
                batch_jobs: list[dict[str, str]] = []
                batch_outputs: list[tuple[QueueItem, Path]] = []
                manifest: Path | None = None
                for item in queue_snapshot:
                    input_info = probe_video(item.path)
                    # Clips with the same name from different folders must not share an output.
                    output = self._unique_output(
                        output_dir
                        / build_output_filename(
                            item.path.stem,
                            extension,
                            input_info.fps,
                            frame_rate,
                            int(slow_motion_factor),
                        ),
                        {taken for _, taken in batch_outputs},
                    )
                    batch_outputs.append((item, output))
                    batch_jobs.append({"input": str(item.path), "output": str(output)})
                try:
                    APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
                    manifest = APP_DATA_ROOT / f"batch-{uuid.uuid4().hex}.json"
                    manifest.write_text(json.dumps(batch_jobs, indent=2), encoding="utf-8")
                    pipeline = pipeline_script()
                    command = [
                        str(self._pipeline_python()), str(pipeline), "batch", str(manifest),
                        "--backend", backend,
                        "--mode", mode, *frame_rate_arguments(frame_rate),
                        "--scale", str(job_config["scale"]),
                        "--remove-duplicates", str(job_config["remove_duplicates"]),
                        "--upscale", str(job_config["upscale"]),
                        "--config", str(runtime_config),
                        *engine_setting_arguments(self.settings),
                    ]
                    if slow_motion_factor != "1":
                        command.extend(["--slow-motion-factor", slow_motion_factor])
                    self.events.put(("log", f"Starting {backend_label(backend)} batch interpolation for {total_files} video(s)..."))
                    current_index = 0
                    queue_snapshot[0].status = "Processing"
                    self.events.put(("render", None))
                    self.events.put(("render_status", None))
                    self.process = subprocess.Popen(
                        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, encoding="utf-8", errors="replace", bufsize=1,
                        env=engine_environment(),
                        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                    )
                    if self.cancelled:  # while the clips were being read, before there was a process to stop
                        self._stop_process()
                    assert self.process.stdout
                    for line in self.process.stdout:
                        clean = line.strip()
                        if clean:
                            friendly = self._friendly_error(clean)
                            self.events.put(("log", friendly))
                        batch_match = re.search(r"VFI_BATCH_ITEM\s+(\d+)\s+(\d+)", clean)
                        if batch_match:
                            current_index = max(0, int(batch_match.group(1)) - 1)
                            queue_snapshot[current_index].status = "Processing"
                            self.events.put(("status", f"Processing {current_index + 1}/{total_files}: {queue_snapshot[current_index].path.name}"))
                            self.events.put(("render", None))
                            self.events.put(("render_status", None))
                        upscaled = self._report_upscale(clean)
                        if upscaled is not None:
                            self.events.put(("progress", (current_index + 0.5 + upscaled / 2) / total_files))
                        done_match = re.search(r"VFI_BATCH_DONE\s+(\d+)\s+\d+", clean)
                        if done_match:
                            failures += self._finish_batch_item(*batch_outputs[int(done_match.group(1)) - 1])
                        match = PROGRESS_RE.search(clean)
                        if match:
                            current, total = map(int, match.groups())
                            file_progress = min(current / max(total, 1), 1.0)
                            if job_config["upscale"] != "1":
                                file_progress /= 2  # the upscale is the other half
                            overall = (current_index + file_progress) / total_files
                            self.events.put(("progress", overall))
                    return_code = self.process.wait()
                    self.process = None
                    if self.cancelled:
                        for item in queue_snapshot:
                            if item.status in {"Queued", "Processing"}:
                                item.status = "Cancelled"
                        saved = sum(item.status == "Success" for item in queue_snapshot)
                        self.events.put(("log", f"Stopped. {saved} of {total_files} videos were finished and saved."))
                    elif return_code != 0:
                        for item in queue_snapshot:
                            if item.status in {"Queued", "Processing"}:
                                item.status = "Failed"
                                failures += 1
                                self.events.put(("archive", item))
                    self.events.put(("render", None))
                    self.events.put(("render_status", None))
                    return
                finally:
                    if manifest:
                        manifest.unlink(missing_ok=True)
            for index, item in enumerate(queue_snapshot):
                if self.cancelled:
                    break
                item.status = "Processing"
                self.events.put(("render", None))
                self.events.put(("render_status", None))
                input_info = probe_video(item.path)
                output = self._unique_output(
                    output_dir
                    / build_output_filename(
                        item.path.stem,
                        extension,
                        input_info.fps,
                        frame_rate,
                        int(slow_motion_factor),
                    )
                )
                pipeline = pipeline_script()
                command = [
                    str(self._pipeline_python()), str(pipeline), "run", str(item.path), str(output),
                    "--backend", backend,
                    "--mode", mode, *frame_rate_arguments(frame_rate),
                    "--scale", str(job_config["scale"]),
                    "--remove-duplicates", str(job_config["remove_duplicates"]),
                    "--upscale", str(job_config["upscale"]),
                    "--config", str(runtime_config),
                    *engine_setting_arguments(self.settings),
                ]
                if slow_motion_factor != "1":
                    command.extend(["--slow-motion-factor", slow_motion_factor])
                self.events.put(("log", f"Starting {backend_label(backend)} interpolation..."))
                self.events.put(("status", f"Processing {index + 1}/{total_files}: {item.path.name}"))
                self.process = subprocess.Popen(
                    command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                    env=engine_environment(),
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                )
                if self.cancelled:
                    self._stop_process()
                assert self.process.stdout
                for line in self.process.stdout:
                    clean = line.strip()
                    if clean:
                        friendly = self._friendly_error(clean)
                        self.events.put(("log", friendly))
                    match = PROGRESS_RE.search(clean)
                    if match:
                        current, total = map(int, match.groups())
                        file_progress = min(current / max(total, 1), 1.0)
                        if job_config["upscale"] != "1":
                            file_progress /= 2  # the upscale is the other half
                        overall = (index + file_progress) / total_files
                        self.events.put(("progress", overall))
                    upscaled = self._report_upscale(clean)
                    if upscaled is not None:
                        self.events.put(("progress", (index + 0.5 + upscaled / 2) / total_files))
                return_code = self.process.wait()
                self.process = None
                if self.cancelled:
                    item.status = "Cancelled"
                elif return_code == 0:
                    item.status = "Success"
                    if preview:
                        self.preview_result = output
                    elif ACCESS_FEATURE_ENABLED:
                        self.events.put(("access_success", None))
                    try:
                        result_info = probe_video(output)
                        elapsed = time.monotonic() - self.started_at
                        size_mb = output.stat().st_size / 1024**2
                        self.events.put((
                            "log",
                            f"Result: {output.name} | {result_info.width}x{result_info.height} | "
                            f"{result_info.fps:.3f} FPS | {result_info.duration:.2f}s | {size_mb:.1f} MB | "
                            f"elapsed {elapsed:.1f}s | {output}",
                        ))
                    except Exception as exc:
                        self.events.put(("log", f"Result created, but verification failed: {exc}"))
                else:
                    item.status = "Failed"
                    failures += 1
                self.events.put(("archive", item))
        except Exception as exc:
            failures += 1
            self.events.put(("log", f"ERROR: Queue worker stopped unexpectedly: {exc}"))
            for item in queue_snapshot:
                if item.status in {"Queued", "Processing"}:
                    item.status = "Failed"
            self.events.put(("render", None))
            self.events.put(("render_status", None))
        finally:
            self.process = None
            if self.cancelled:
                temp_dir = str(self.settings["temp_dir"])
                remove_abandoned_temp(Path(temp_dir) if temp_dir else None)
            self.events.put(("done", failures))

    def _report_upscale(self, line: str) -> float | None:
        """Show an upscale progress line in the status bar; returns the finished share."""
        match = UPSCALE_RE.search(line)
        if not match:
            return None
        share = min(int(match[1]) / max(int(match[2]), 1), 1.0)
        self.events.put(("status", f"Upscaling {share * 100:.0f}%"))
        return share

    def _finish_batch_item(self, item: QueueItem, output: Path) -> int:
        """Report a clip the batch has saved; returns 1 when its file turns out to be unreadable."""
        failed = 0
        try:
            result_info = probe_video(output)
            elapsed = time.monotonic() - self.started_at
            size_mb = output.stat().st_size / 1024**2
            item.status = "Success"
            if ACCESS_FEATURE_ENABLED:
                self.events.put(("access_success", None))
            self.events.put((
                "log",
                f"Result: {output.name} | {result_info.width}x{result_info.height} | "
                f"{result_info.fps:.3f} FPS | {result_info.duration:.2f}s | {size_mb:.1f} MB | "
                f"elapsed {elapsed:.1f}s | {output}",
            ))
        except Exception as exc:
            item.status = "Failed"
            failed = 1
            self.events.put(("log", f"Result verification failed: {exc}"))
        self.events.put(("archive", item))
        return failed

    def _write_runtime_config(self) -> Path:
        output_format_value = (
            self.output_format.get() if hasattr(self, "output_format") else str(self.settings["default_output_format"])
        )
        config = build_runtime_config(
            self.settings, output_format_value, self.device_caps.get("encoders", []), self._log
        )
        APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
        path = APP_DATA_ROOT / "runtime-config.json"
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return path

    def _build_theme_card(self, parent: ctk.CTkScrollableFrame, window: ctk.CTkToplevel) -> None:
        card = ctk.CTkFrame(parent, fg_color="#111a2e", border_width=1, border_color="#263552")
        card.pack(fill="x", padx=14, pady=(18, 4))
        ctk.CTkLabel(card, text="APPEARANCE", font=("Segoe UI", 12, "bold"), text_color="#38bdf8").pack(
            anchor="w", padx=14, pady=(12, 2)
        )
        ctk.CTkLabel(
            card, text="Background of Oniflow: a colour, a picture or a video. Changes apply right away.",
            text_color="#b6c2d2", anchor="w",
        ).pack(anchor="w", padx=14, pady=(0, 8))

        def segmented(master, values: dict[str, str], key: str) -> ctk.CTkSegmentedButton:
            labels = {label: value for value, label in values.items()}
            control = ctk.CTkSegmentedButton(
                master, values=list(values.values()), fg_color="#1b2940", unselected_color="#1b2940",
                unselected_hover_color="#273b59", selected_color="#287bb5", selected_hover_color="#3292d0",
                text_color="#f1f5f9", command=lambda label: change(key, labels[label]),
            )
            control.set(values.get(str(self.settings.get(key)), next(iter(values.values()))))
            return control

        def change(key: str, value: object) -> None:
            self.settings[key] = value
            self._save_settings_file(self.settings)
            layout()
            self._apply_appearance(window)

        def row(master, label: str) -> ctk.CTkFrame:
            line = ctk.CTkFrame(master, fg_color="transparent")
            line.pack(fill="x", padx=14, pady=(0, 8))
            ctk.CTkLabel(line, text=label, width=90, anchor="w", text_color="#94a3b8").pack(side="left")
            return line

        segmented(row(card, "Background"), {"color": "Colour", "image": "Picture", "video": "Video"}, "bg_mode").pack(
            side="left", fill="x", expand=True
        )
        holder = ctk.CTkFrame(card, fg_color="transparent")
        holder.pack(fill="x", padx=2, pady=(0, 6))

        # Colour: presets, any colour, and a faint texture.
        color_box = ctk.CTkFrame(holder, fg_color="transparent")
        swatch_row = row(color_box, "Colour")
        swatches: dict[str, ctk.CTkButton] = {}

        def choose(color: str) -> None:
            change("theme_color", color.lower())
            mark()

        def pick_custom() -> None:
            if picker.winfo_ismapped():
                picker.pack_forget()
            else:
                picker.show()
                picker.pack(fill="x", padx=(104, 14), pady=(0, 10), after=swatch_row)

        def mark() -> None:
            current = str(self.settings.get("theme_color", DEFAULT_THEME_COLOR)).lower()
            for color, button in swatches.items():
                # Swatches show their own colours, so they stay out of the theme.
                button.configure(border_color="#ffffff" if color == current else theme_parts(color)[1])
            custom.configure(border_color="#ffffff" if current not in swatches else "#475569")

        for color, glow, *_rest in THEME_PRESETS.values():
            button = ctk.CTkButton(
                swatch_row, text="", width=30, height=30, corner_radius=15, border_width=2,
                fg_color=mix_color(color, glow, 0.25), hover_color=mix_color(color, glow, 0.4),
                border_color=glow, command=lambda value=color: choose(value),
            )
            button.pack(side="left", padx=(0, 6))
            button._oniflow_theme_base = {}  # type: ignore[attr-defined]
            swatches[color] = button
        custom = ctk.CTkButton(
            swatch_row, text="+", width=30, height=30, corner_radius=15, border_width=2, fg_color="#1f2937",
            hover_color="#374151", border_color="#475569", text_color="#f8fafc", command=pick_custom,
        )
        custom.pack(side="left")
        custom._oniflow_theme_base = {}  # type: ignore[attr-defined]
        picker = ColorPicker(color_box, on_pick=choose,
                             current=lambda: str(self.settings.get("theme_color", DEFAULT_THEME_COLOR)))
        segmented(
            row(color_box, "Texture"),
            {"none": "Plain", "grunge": "Grunge", "contour": "Contour", "crystal": "Crystal"},
            "bg_texture",
        ).pack(side="left", fill="x", expand=True)

        # Picture or video: the file, Blur or Liquid Glass and how strong, and how dark.
        media_box = ctk.CTkFrame(holder, fg_color="transparent")
        file_row = row(media_box, "File")
        path_label = ctk.CTkLabel(file_row, text="", anchor="w", text_color="#cbd5e1")
        ctk.CTkButton(
            file_row, text="Browse", width=78, fg_color="#273449", hover_color="#334155", command=lambda: browse()
        ).pack(side="right")
        path_label.pack(side="left", fill="x", expand=True, padx=(0, 8))
        segmented(row(media_box, "Effect"), {"none": "None", "blur": "Blur", "glass": "Liquid Glass"}, "bg_effect").pack(
            side="left", fill="x", expand=True
        )
        amount_row = row(media_box, "Strength")

        def slider(master, key: str, top: int) -> None:
            value_label = ctk.CTkLabel(master, text="", width=44, anchor="e", text_color="#cbd5e1")
            control = ctk.CTkSlider(
                master, from_=0, to=top, number_of_steps=top, button_color="#dbeafe", button_hover_color="#ffffff",
                progress_color="#287bb5", fg_color="#1b2940",
                command=lambda value: value_label.configure(text=f"{round(value)}%"),
            )
            control.set(int(self.settings.get(key, 0)))
            value_label.configure(text=f"{int(self.settings.get(key, 0))}%")
            # Redrawing a large picture or restarting a video is slow, so apply on release.
            control.bind("<ButtonRelease-1>", lambda _event: change(key, round(control.get())))
            control.pack(side="left", fill="x", expand=True)
            value_label.pack(side="left")

        slider(amount_row, "bg_amount", 100)
        slider(row(media_box, "Darken"), "bg_dim", 90)

        def browse() -> None:
            video = self.settings.get("bg_mode") == "video"
            picked = filedialog.askopenfilename(
                parent=window,
                title="Choose a background video" if video else "Choose a background picture",
                filetypes=[("Videos", "*.mp4 *.webm *.mov *.mkv *.m4v")] if video
                else [("Pictures", "*.png *.jpg *.jpeg *.webp *.bmp *.gif")],
            )
            if picked:
                change("bg_video" if video else "bg_image", str(Path(picked)))

        def layout() -> None:
            mode = self.settings.get("bg_mode")
            media = mode in ("image", "video")
            color_box.pack_forget()
            media_box.pack_forget()
            (media_box if media else color_box).pack(fill="x")
            if media:
                file = str(self.settings.get("bg_image" if mode == "image" else "bg_video", "") or "")
                text = file if file and Path(file).is_file() else (f"Not found: {file}" if file else "No file chosen")
                path_label.configure(text=text if len(text) < 60 else "…" + text[-58:])
                if self.settings.get("bg_effect") == "none":
                    amount_row.pack_forget()
                elif not amount_row.winfo_ismapped():
                    amount_row.pack(fill="x", padx=14, pady=(0, 8), after=amount_row.master.winfo_children()[1])

        layout()
        mark()

    def _build_tensorrt_card(self, parent: ctk.CTkScrollableFrame, window: ctk.CTkToplevel) -> None:
        card = ctk.CTkFrame(parent, fg_color="#111a2e", border_width=1, border_color="#263552")
        card.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(card, text="TENSORRT (NVIDIA)", font=("Segoe UI", 12, "bold"), text_color="#38bdf8").pack(
            anchor="w", padx=14, pady=(12, 2)
        )
        ctk.CTkLabel(
            card,
            text="Makes GMFSS faster, most of all with high multipliers such as 8x. The picture stays the same. "
            "The first video of every size takes about 10 seconds longer to start. Needs mixed precision.",
            text_color="#b6c2d2",
            wraplength=620,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 6))
        enabled = ctk.BooleanVar(value=bool(self.settings["tensorrt"]))
        switch = ctk.CTkSwitch(
            card, text="Use TensorRT for GMFSS", variable=enabled, fg_color="#1b2940", progress_color="#287bb5",
            button_color="#dbeafe", button_hover_color="#ffffff",
        )
        switch.pack(anchor="w", padx=14, pady=(4, 6))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 12))
        status = ctk.CTkLabel(row, text="Checking the graphics card...", text_color="#94a3b8", anchor="w",
                              justify="left", wraplength=500)
        status.pack(side="left", fill="x", expand=True)
        button = ctk.CTkButton(row, text="", width=90, fg_color="#475569", hover_color="#64748b")
        name = capability = ""

        def set_enabled(value: bool) -> None:
            enabled.set(value)
            self.settings["tensorrt"] = value
            try:
                self._save_settings_file(self.settings)
            except OSError as exc:
                messagebox.showerror("TensorRT", f"Oniflow could not save the settings.\n\n{exc}", parent=window)

        def show_button(text: str, command) -> None:
            button.configure(text=text, command=command, state="normal")
            button.pack(side="right", padx=(10, 0))

        def remove() -> None:
            if self.process:
                messagebox.showinfo("TensorRT", "Wait until the current job is finished.", parent=window)
                return
            if not messagebox.askyesno("TensorRT", "Remove the downloaded TensorRT files?", parent=window):
                return
            set_enabled(False)
            shutil.rmtree(TENSORRT_DIR.parent, ignore_errors=True)
            self._log("TensorRT removed.")

        def toggle() -> None:
            if not enabled.get() or tensorrt_ready():
                set_enabled(enabled.get())
                return
            size = sum(file.packed for file in tensorrt_files(capability)) / 1e6
            if messagebox.askyesno(
                "TensorRT",
                f"{name} supports TensorRT.\n\nOniflow will download {size:.0f} MB from NVIDIA. It is used under "
                f"NVIDIA's TensorRT license, which you accept by continuing:\n{TENSORRT_LICENSE_URL}\n\nDownload now?",
                parent=window,
            ):
                self._start_tensorrt_download(tensorrt_files(capability))
            else:
                enabled.set(False)

        def refresh() -> None:
            if not window.winfo_exists():
                return
            download = self.tensorrt_download
            supported = bool(tensorrt_files(capability))
            if download["active"]:
                switch.configure(state="disabled")
                enabled.set(True)
                status.configure(text=f"Downloading: {download['done'] / 1e6:.0f} of {download['total'] / 1e6:.0f} MB. "
                                      "You can keep using Oniflow.")
                show_button("Cancel", download["cancel"].set)
            else:
                enabled.set(bool(self.settings["tensorrt"]) and tensorrt_ready())
                switch.configure(state="normal" if supported else "disabled")
                if not supported:
                    card_name = name or "This graphics card"
                    status.configure(text=f"Not supported: {card_name}. TensorRT needs an NVIDIA GeForce GTX 16-series, "
                                          "RTX 20-series or newer card.")
                    button.pack_forget()
                elif tensorrt_ready():
                    status.configure(text=f"Supported: {name}. Downloaded, {'on' if enabled.get() else 'off'}.")
                    show_button("Remove", remove)
                else:
                    size = sum(file.packed for file in tensorrt_files(capability)) / 1e6
                    problem = f"Download failed: {download['error']}\n" if download["error"] else ""
                    status.configure(text=f"{problem}Supported: {name}. Turn it on to download {size:.0f} MB.")
                    button.pack_forget()
            window.after(400, refresh)

        def detected(worker: threading.Thread) -> None:
            nonlocal name, capability
            if not window.winfo_exists():
                return
            if worker.is_alive():
                window.after(100, detected, worker)
                return
            name, capability = tensorrt_card()
            refresh()

        switch.configure(command=toggle, state="disabled")
        worker = threading.Thread(target=tensorrt_card, daemon=True)
        worker.start()
        detected(worker)

    def _start_tensorrt_download(self, files: list[TensorrtFile]) -> None:
        """Runs on when Settings is closed; the card in Settings follows self.tensorrt_download."""
        download = self.tensorrt_download
        if download["active"]:
            return
        download.update(active=True, done=0, total=sum(file.packed for file in files), error="", cancel=threading.Event())

        def progress(done: int, total: int) -> None:
            download["done"] = done

        def finished(error: str | None) -> None:
            if error is None:
                self.settings["tensorrt"] = True
                try:
                    self._save_settings_file(self.settings)
                except OSError as exc:
                    error = str(exc)
            download.update(active=False, error=error or "")
            self._log(f"TensorRT was not downloaded: {error}" if error else
                      "TensorRT is ready and on." if self.settings["tensorrt"] else "TensorRT download cancelled.")

        def work() -> None:
            try:
                download_tensorrt(files, TENSORRT_DIR, progress, download["cancel"])
                error = None
            except TensorrtCancelled:
                error = ""
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            self.root.after(0, finished, error)

        self._log("Downloading TensorRT from NVIDIA...")
        threading.Thread(target=work, daemon=True).start()

    def _build_ae_extension_card(self, parent: ctk.CTkScrollableFrame, window: ctk.CTkToplevel) -> None:
        card = ctk.CTkFrame(parent, fg_color="#111a2e", border_width=1, border_color="#263552")
        card.pack(fill="x", padx=14, pady=(18, 4))
        ctk.CTkLabel(card, text="AFTER EFFECTS PANEL", font=("Segoe UI", 12, "bold"), text_color="#38bdf8").pack(
            anchor="w", padx=14, pady=(12, 2)
        )
        ctk.CTkLabel(
            card,
            text="Interpolate selected layers directly inside After Effects with the Oniflow engine and your "
            "settings here, or use Time Remap and Dedupe + Remap without rendering first. Both update together "
            "with Oniflow. Time Remap needs After Effects 2021 to 2027, and Windows asks for permission once. "
            "After turning it on, restart "
            "After Effects and open Window > Extensions > Oniflow.",
            text_color="#b6c2d2",
            wraplength=620,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 6))
        enabled = ctk.BooleanVar(value=bool(ae_extension_installed_version()))
        switch = ctk.CTkSwitch(
            card,
            text="Enable Oniflow panel in After Effects",
            variable=enabled,
            fg_color="#1b2940",
            progress_color="#287bb5",
            button_color="#dbeafe",
            button_hover_color="#ffffff",
        )
        switch.pack(anchor="w", padx=14, pady=(4, 6))
        status = ctk.CTkLabel(card, text="", text_color="#94a3b8", anchor="w", justify="left")
        status.pack(fill="x", padx=14, pady=(0, 12))
        # For people who had the panel before it came with an effect, or refused the permission.
        add_effect = ctk.CTkButton(card, text="Add the Time Remap effect")

        def refresh() -> None:
            versions = installed_after_effects()
            found = ", ".join(versions) if versions else "After Effects was not found on this PC"
            installed = ae_extension_installed_version()
            state = f"Installed (v{installed})" if installed else "Not installed"
            status.configure(text=f"{state}  |  {found}")
            enabled.set(bool(installed))
            if installed and ae_effect_missing():
                add_effect.pack(anchor="w", padx=14, pady=(0, 14))
            else:
                add_effect.pack_forget()

        def change_effect(install: bool) -> bool:
            try:
                set_ae_effect(install)
            except Exception as exc:
                self._log(f"After Effects effect not changed: {exc}")
                messagebox.showerror(
                    "After Effects Panel",
                    f"The Time Remap effect could not be {'added' if install else 'removed'}.\n\n{exc}",
                    parent=window,
                )
                return False
            return True

        def add() -> None:
            if change_effect(True):
                messagebox.showinfo("After Effects Panel", "The effect is added.\n\nRestart After Effects to use it.", parent=window)
            refresh()

        add_effect.configure(command=add)

        def toggle() -> None:
            if enabled.get():
                try:
                    target = install_ae_extension()
                except Exception as exc:
                    messagebox.showerror("After Effects Panel", f"The panel could not be installed.\n\n{exc}", parent=window)
                    refresh()
                    return
                self._log(f"After Effects panel installed: {target}")
                change_effect(True)
                messagebox.showinfo(
                    "After Effects Panel",
                    "The Oniflow panel is installed.\n\nRestart After Effects, then open Window > Extensions > Oniflow.",
                    parent=window,
                )
            else:
                remove_ae_extension()
                change_effect(False)
                self._log("After Effects panel removed.")
            refresh()

        switch.configure(command=toggle)
        refresh()

    def _refresh_ae_extension(self) -> None:
        """Keep an installed panel in step with this Oniflow version after an update."""
        if ae_extension_installed_version() in ("", APP_VERSION):
            return
        try:
            install_ae_extension()
            self._log(f"After Effects panel updated to {APP_VERSION}.")
        except Exception as exc:
            self._log(f"After Effects panel update failed: {exc}")

    def _build_onicaption_card(self, parent: ctk.CTkScrollableFrame, window: ctk.CTkToplevel) -> None:
        card = ctk.CTkFrame(parent, fg_color="#111a2e", border_width=1, border_color="#263552")
        card.pack(fill="x", padx=14, pady=(18, 4))

        def text(master, words: str, colour: str = "#b6c2d2", width: int = 620) -> ctk.CTkLabel:
            return ctk.CTkLabel(master, text=words, text_color=colour, wraplength=width, justify="left", anchor="w",
                                height=20)

        ctk.CTkLabel(card, text="ONICAPTION", font=("Segoe UI", 12, "bold"), text_color="#38bdf8").pack(
            anchor="w", padx=14, pady=(12, 2)
        )
        text(card, "Automatic captions in After Effects: it listens to a layer, also to songs, and writes its words as "
             "styled captions. Everything runs on this PC; only Find Lyrics searches the internet. After turning it on, "
             "restart After Effects and open Window > Extensions > OniCaption. A card with 8 GB of memory or more is "
             "recommended.").pack(anchor="w", padx=14, pady=(0, 6))
        enabled = ctk.BooleanVar(value=onicaption_installed())
        switch = ctk.CTkSwitch(
            card, text="Enable OniCaption panel in After Effects", variable=enabled, fg_color="#1b2940",
            progress_color="#287bb5", button_color="#dbeafe", button_hover_color="#ffffff",
        )
        switch.pack(anchor="w", padx=14, pady=(4, 6))
        status = text(card, "Checking the graphics card...", "#94a3b8")
        status.pack(fill="x", padx=14, pady=(0, 8))
        rows: dict[str, tuple[ctk.CTkLabel, ctk.CTkButton]] = {}
        for part, (title, about) in ONICAPTION_PARTS.items():
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=(0, 8))
            button = ctk.CTkButton(row, text="", width=90, fg_color="#475569", hover_color="#64748b")
            button.pack(side="right", padx=(10, 0))
            words = ctk.CTkFrame(row, fg_color="transparent")
            words.pack(side="left", fill="x", expand=True)
            text(words, title, "#e2e8f0", 500).pack(fill="x")
            text(words, about, "#94a3b8", 500).pack(fill="x")
            state = text(words, "", "#94a3b8", 500)
            state.pack(fill="x")
            rows[part] = state, button
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 12))
        change = ctk.CTkButton(row, text="Change", width=90, fg_color="#475569", hover_color="#64748b")
        change.pack(side="right", padx=(10, 0))
        folder = text(row, "", "#94a3b8", 500)
        folder.pack(side="left", fill="x", expand=True)
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 12))
        repair = ctk.CTkButton(row, text="Repair", width=90, fg_color="#475569", hover_color="#64748b",
                               command=lambda: self._start_onicaption_download(repair=True))
        repair.pack(side="left")
        ctk.CTkButton(row, text="Open log folder", width=130, fg_color="#475569", hover_color="#64748b",
                      command=self._open_onicaption_logs).pack(side="left", padx=(10, 0))
        reason: str | None = None  # why this PC cannot use it; None until that is known

        def size(part: str) -> str:
            return f"{sum(file.size for file in onicaption.missing(part)) / 1e9:.1f} GB"

        def toggle() -> None:
            try:
                if enabled.get():
                    self._log(f"OniCaption panel installed: {onicaption.masked(install_onicaption())}")
                else:
                    remove_onicaption()
                    self._log("OniCaption panel removed.")
            except Exception as exc:
                messagebox.showerror("OniCaption", f"The panel could not be changed.\n\n{exc}", parent=window)
                show()
                return
            show()
            if not enabled.get():
                return
            if onicaption.ready("base") or self.onicaption_download["part"]:
                messagebox.showinfo(
                    "OniCaption",
                    "The OniCaption panel is installed.\n\nRestart After Effects, then open Window > Extensions > "
                    "OniCaption.", parent=window,
                )
            else:
                download("base")

        def choose_folder() -> bool:
            """Asks for another folder; False when it cannot be used."""
            chosen = filedialog.askdirectory(parent=window, title="Folder for the OniCaption models")
            if not chosen:
                return False
            path = Path(chosen)
            try:
                if problem := onicaption.check_folder(path):
                    raise OSError(problem)
                onicaption.use_folder(None if path == onicaption.home() else path)
            except OSError as exc:
                messagebox.showerror("OniCaption", str(exc), parent=window)
                return False
            finally:
                show()
            return True

        def download(part: str) -> None:
            title = ONICAPTION_PARTS[part][0]
            question = f"{title}: Oniflow will download {size(part)}.\n\nModels folder: {onicaption.models_folder()}"
            if onicaption.can_choose_folder():
                question += "\nTo keep them on another drive, choose No and click Change first."
            if part == "base":
                question += (
                    "\n\nAbout 1.9 GB of it always goes to your user folder."
                    "\n\nThe files come from their makers (Hugging Face, Meta, PyPI, PyTorch) under their own licenses, "
                    "listed in THIRD_PARTY_NOTICES.md. The word timing model (MMS, by Meta) is CC BY-NC 4.0: "
                    "for non-commercial use only."
                )
            if messagebox.askyesno("OniCaption", question + "\n\nDownload now?", parent=window):
                self._start_onicaption_download(part)
            show()

        def remove(part: str) -> None:
            if not messagebox.askyesno(
                "OniCaption", f"Delete the downloaded files of {ONICAPTION_PARTS[part][0]}?\n\nYour transcripts stay.",
                parent=window,
            ):
                return
            try:
                onicaption.remove(part)
                self._log(f"OniCaption: {ONICAPTION_PARTS[part][0]} removed.")
            except OSError as exc:
                messagebox.showerror("OniCaption", str(exc), parent=window)
            show()

        def show() -> None:
            """Writes down how things are. It looks at the files, so not at every step of a download."""
            running = self.onicaption_download["part"]
            installed = onicaption_installed()
            enabled.set(installed)
            switch.configure(state="normal" if installed or reason == "" else "disabled")
            if reason is not None:
                version = ae_extension_installed_version(ONICAPTION_ID)
                panel = (f"Panel installed (with Oniflow {version})" if version else "Panel installed, not by Oniflow: "
                         "it is left as it is") if installed else "Panel not installed"
                found = ", ".join(installed_after_effects()) or "After Effects was not found on this PC"
                status.configure(text=reason or f"{panel}  |  {found}")
            for part, (state, button) in rows.items():
                if running == part:
                    button.configure(text="Cancel", state="normal", command=self.onicaption_download["cancel"].set)
                    continue
                failed = self.onicaption_download["error"] if self.onicaption_download["last"] == part else ""
                if onicaption.ready(part):
                    own = onicaption.removable(part)
                    state.configure(text="Downloaded." if own else "Already on this PC.")
                    button.configure(text="Remove", state="normal" if own and not running else "disabled",
                                     command=functools.partial(remove, part))
                    continue
                state.configure(text=(f"{failed}\n" if failed else "") + f"Not downloaded: {size(part)}.")
                allowed = reason == "" and not running and (part == "base" or onicaption.ready("base"))
                button.configure(text="Download", state="normal" if allowed else "disabled",
                                 command=functools.partial(download, part))
            folder.configure(text=f"Models folder: {onicaption.models_folder()}")
            change.configure(state="normal" if onicaption.can_choose_folder() and not running else "disabled")
            there = any(onicaption.have(file) for file in onicaption.FILES["base"]) or onicaption.have_python()
            repair.configure(state="normal" if reason == "" and there and not running else "disabled")

        def follow(before: str) -> None:
            if not window.winfo_exists():
                return
            running = str(self.onicaption_download["part"])
            if running != before:
                show()
            if running:
                done, total = self.onicaption_download["done"], self.onicaption_download["total"]
                rows[running][0].configure(
                    text=f"{self.onicaption_download['stage']}: {done / 1e9:.2f} of {total / 1e9:.2f} GB "
                         f"({100 * done // max(1, total)}%). You can keep using Oniflow.")
            window.after(400, follow, running)

        def detected(worker: threading.Thread) -> None:
            nonlocal reason
            if not window.winfo_exists():
                return
            if worker.is_alive():
                window.after(100, detected, worker)
                return
            reason = onicaption.unsupported(*tensorrt_card(), ONICAPTION_RUNTIME)
            show()

        switch.configure(command=toggle)
        change.configure(command=choose_folder)
        show()
        follow(str(self.onicaption_download["part"]))
        worker = threading.Thread(target=tensorrt_card, daemon=True)
        worker.start()
        detected(worker)

    def _open_onicaption_logs(self) -> None:
        folder = onicaption.home() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def _start_onicaption_download(self, part: str = "base", repair: bool = False) -> None:
        """Runs on when Settings is closed; the card in Settings follows self.onicaption_download.

        repair: checks every file of what was downloaded, and gets the damaged and missing ones again."""
        download = self.onicaption_download
        if download["part"]:
            return
        download.update(part=part, last=part, done=0, total=0, stage="Starting", error="", cancel=threading.Event())
        parts = [part]
        if repair:
            parts += [name for name in ("translate", "lyrics") if onicaption.ready(name) or onicaption.removable(name)]

        def log(text: str) -> None:
            self.events.put(("log", f"OniCaption: {onicaption.masked(text)}"))

        def progress(done: int, total: int, stage: str) -> None:
            download.update(done=done, total=total, stage=stage)

        def finished(error: str | None) -> None:
            title = ONICAPTION_PARTS[str(download["last"])][0]
            download.update(part="", error=error or "")
            log(f"{title} is ready." if error is None else f"{title} is not complete: {error or 'cancelled'}")

        def work() -> None:
            try:
                for name in parts:
                    download.update(part=name, last=name, done=0, total=0, stage="Starting")
                    log(f"{'repairing' if repair else 'downloading'} {ONICAPTION_PARTS[name][0]}")
                    onicaption.install(
                        name, lambda request: urllib.request.urlopen(request, timeout=30, context=https_context()),
                        progress, download["cancel"], ONICAPTION_RUNTIME, ONICAPTION_PYTHON, log, repair,
                    )
                error = None
            except onicaption.Cancelled:
                error = ""
            except urllib.error.URLError as exc:
                error = f"Download stopped: {exc.reason}. Check your internet connection. Download goes on where it stopped."
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            self.root.after(0, finished, error)

        threading.Thread(target=work, daemon=True).start()

    def _refresh_onicaption(self) -> None:
        """Keeps an installed OniCaption in step with this Oniflow, after an update or when it was moved."""
        try:
            if ae_extension_installed_version(ONICAPTION_ID) not in ("", APP_VERSION):
                install_onicaption()
                self._log(f"OniCaption panel updated with Oniflow {APP_VERSION}.")
            if onicaption.reconnect(ONICAPTION_RUNTIME):
                self._log("OniCaption now uses this Oniflow folder.")
            if onicaption.removable("base") and not onicaption.ready("base"):
                self._log("OniCaption is not complete. Settings > Application > OniCaption downloads what is missing.")
        except Exception as exc:
            self._log(f"OniCaption update failed: {onicaption.masked(exc)}")

    def _maybe_auto_check_for_updates(self) -> None:
        if not self.settings.get("auto_check_updates", True):
            return
        last_check = parse_iso_datetime(self.settings.get("last_update_check"))
        interval_hours = max(1, int(self.settings.get("update_check_interval_hours", 24)))
        now = datetime.now(timezone.utc)
        if last_check and now - last_check < timedelta(hours=interval_hours):
            return
        self.check_for_updates(automatic=True)

    def _record_update_check(self) -> None:
        self.settings["last_update_check"] = datetime.now(timezone.utc).isoformat()
        self._save_settings_file(self.settings)

    def check_for_updates(self, parent: ctk.CTkToplevel | None = None, automatic: bool = False) -> None:
        self._log("Checking for updates..." if not automatic else "Checking for updates automatically...")
        threading.Thread(target=self._check_for_updates_worker, args=(parent, automatic), daemon=True).start()

    def _check_for_updates_worker(self, parent: ctk.CTkToplevel | None, automatic: bool = False) -> None:
        try:
            config = load_update_config()
            release_api_url = config["release_api_url"]
            manifest_url = config["manifest_url"]
            if release_api_url:
                try:
                    update = fetch_github_release_update(release_api_url, config["channel"])
                except Exception as exc:
                    if not manifest_url:
                        raise
                    self.events.put(("log", f"GitHub release update check failed, using manifest fallback: {exc}"))
                    update = fetch_update_manifest(manifest_url)
            else:
                if not manifest_url:
                    raise RuntimeError("Update source is not configured.")
                update = fetch_update_manifest(manifest_url)
            self._record_update_check()
            if not update_is_newer(update["latest_version"]):
                if not automatic:
                    self.root.after(0, lambda: messagebox.showinfo(
                        "Oniflow Update", f"Oniflow {APP_VERSION} is already up to date.", parent=self._dialog_parent(parent)
                    ))
                self.events.put(("log", "No update available."))
                return
            self.root.after(0, lambda: self._confirm_update(update, parent))
        except Exception as exc:
            self._record_update_check()
            message = friendly_update_error(exc)
            self.events.put(("log", f"Update check failed: {message}"))
            if not automatic:
                self.root.after(0, lambda: messagebox.showerror(
                "Oniflow Update", message, parent=self._dialog_parent(parent)))

    def _dialog_parent(self, window: ctk.CTkToplevel | None):
        """The window that asked, or the main one if it was closed in the meantime.

        Tk refuses to show a message on a closed window, which used to cancel the
        update without a word when Settings was closed during the download.
        """
        return window if window is not None and window.winfo_exists() else self.root

    def _confirm_update(self, update: dict[str, str], parent: ctk.CTkToplevel | None) -> None:
        notes = update.get("release_notes") or "No release notes were provided."
        update_label = "small patch update" if update.get("update_kind") == "patch" else "full installer update"
        message = (
            f"Oniflow {update['latest_version']} is available.\n\n"
            f"{notes}\n\n"
            f"This will use a {update_label}.\n\n"
            "Download and start the updater now?"
        )
        if not messagebox.askyesno("Oniflow Update", message, parent=self._dialog_parent(parent)):
            self._log("Update cancelled by user.")
            return
        if update.get("update_kind") == "patch":
            self._log(f"Downloading Oniflow {update['latest_version']} patch...")
        else:
            self._log(f"Downloading Oniflow {update['latest_version']} installer...")
        threading.Thread(target=self._download_update_worker, args=(update, parent), daemon=True).start()

    def _download_update_worker(self, update: dict[str, str], parent: ctk.CTkToplevel | None) -> None:
        try:
            progress = lambda downloaded, total: self.events.put(("update_progress", (downloaded, total)))
            if update.get("update_kind") == "patch":
                target = download_update_patch(update, APP_DATA_ROOT / "updates", progress)
            else:
                target = download_update_installer(update, APP_DATA_ROOT / "updates", progress)
            self.root.after(0, lambda: self._start_update(target, update, parent))
        except Exception as exc:
            message = str(exc)
            self.events.put(("log", f"Update download failed: {message}"))
            self.events.put(("status", "Update download failed"))
            self.root.after(0, lambda: messagebox.showerror(
                "Oniflow Update", message, parent=self._dialog_parent(parent)))

    def _start_update(self, target: Path, update: dict[str, str], parent: ctk.CTkToplevel | None) -> None:
        parent = self._dialog_parent(parent)
        try:
            if update.get("update_kind") == "patch":
                self._launch_patch_updater(target, parent)
            else:
                self._launch_update_installer(target, parent)
        except (OSError, RuntimeError) as exc:
            self._log(f"Update was not installed: {exc}")
            self.status.set("Update was not installed")
            messagebox.showerror("Oniflow Update", f"The update was not installed.\n\n{exc}", parent=parent)

    def _launch_update_installer(self, installer: Path, parent) -> None:
        self._log(f"Starting update installer: {installer}")
        messagebox.showinfo(
            "Oniflow Update",
            "The updater will start now. Windows may ask for administrator permission.",
            parent=parent,
        )
        subprocess.Popen([
            str(installer),
            "/SP-",
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
        ])
        self.root.after(1000, self.root.destroy)

    def _launch_patch_updater(self, patch: Path, parent) -> None:
        script = self._write_patch_updater_script()
        exe_path = self._app_executable_path()
        updater_dir = APP_DATA_ROOT / "updates"
        updater_dir.mkdir(parents=True, exist_ok=True)
        request = updater_dir / "patch-request.json"
        request.write_text(
            json.dumps(
                {
                    "zip_path": str(patch.resolve()),
                    "app_dir": str(ROOT.resolve()),
                    "exe_path": str(exe_path.resolve()),
                    "process_id": os.getpid(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        self._log(f"Starting patch updater: {patch}")
        messagebox.showinfo(
            "Oniflow Update",
            "The patch updater will start now. Windows may ask for administrator permission.",
            parent=parent,
        )
        powershell_args = (
            f'-NoProfile -ExecutionPolicy Bypass -File "{script}" '
            f'-RequestPath "{request}"'
        )
        result = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "powershell.exe",
            powershell_args,
            None,
            0,
        )
        if result == 5:
            raise RuntimeError("Windows permission was not given. Check for updates again and choose Yes.")
        if result <= 32:
            raise RuntimeError(f"Windows could not start the patch updater (code {result}).")
        self.root.after(1000, self.root.destroy)

    @staticmethod
    def _write_patch_updater_script() -> Path:
        updater_dir = APP_DATA_ROOT / "updates"
        updater_dir.mkdir(parents=True, exist_ok=True)
        script = updater_dir / "apply-oniflow-patch.ps1"
        script.write_text(
            """param(
    [Parameter(Mandatory=$true)][string]$RequestPath
)
$ErrorActionPreference = 'Stop'
$UpdateDir = Join-Path $env:LOCALAPPDATA 'Oniflow\\updates'
$LogPath = Join-Path $UpdateDir 'patch-update.log'
try {
    New-Item -ItemType Directory -Force -Path $UpdateDir | Out-Null
    "Patch updater started: $(Get-Date -Format o)" | Set-Content -Path $LogPath -Encoding utf8
    if (-not (Test-Path -LiteralPath $RequestPath)) {
        throw "Patch request file was not found: $RequestPath"
    }
    $request = Get-Content -LiteralPath $RequestPath -Raw | ConvertFrom-Json
    $zipPath = [string]$request.zip_path
    $appDir = [string]$request.app_dir
    $exePath = [string]$request.exe_path
    $processId = [int]$request.process_id
    if (-not (Test-Path -LiteralPath $zipPath)) {
        throw "Patch archive was not found: $zipPath"
    }
    if (-not (Test-Path -LiteralPath $appDir)) {
        throw "Oniflow folder was not found: $appDir"
    }
    "Waiting for Oniflow process $processId" | Out-File -FilePath $LogPath -Encoding utf8 -Append
    Wait-Process -Id $processId -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    # An open After Effects keeps its effect files in use. They can be renamed, though, which makes
    # room for the new ones; it uses those after a restart.
    $effect = Join-Path $appDir 'ae-effect'
    if (Test-Path -LiteralPath $effect) {
        Get-ChildItem -LiteralPath $effect -Filter '*.in-use' | Remove-Item -Force -ErrorAction SilentlyContinue
        Get-ChildItem -LiteralPath $effect -File | Where-Object { $_.Extension -in '.aex', '.dll', '.onnx' } | ForEach-Object {
            $old = "$($_.FullName).$(Get-Date -Format yyyyMMddHHmmss).in-use"
            Move-Item -LiteralPath $_.FullName -Destination $old
            Copy-Item -LiteralPath $old -Destination $_.FullName
        }
        Get-ChildItem -LiteralPath $effect -Filter '*.in-use' | Remove-Item -Force -ErrorAction SilentlyContinue
    }
    Expand-Archive -LiteralPath $zipPath -DestinationPath $appDir -Force
    "Patch applied from $zipPath" | Out-File -FilePath $LogPath -Encoding utf8 -Append
    # This script runs elevated; launching through Explorer restarts Oniflow
    # as the normal user, otherwise Windows blocks drag and drop from Explorer.
    & (Join-Path $env:WINDIR 'explorer.exe') $exePath
    "Oniflow restarted: $exePath" | Out-File -FilePath $LogPath -Encoding utf8 -Append
} catch {
    New-Item -ItemType Directory -Force -Path $UpdateDir | Out-Null
    $_.Exception.Message | Out-File -FilePath $LogPath -Encoding utf8 -Append
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show($_.Exception.Message, 'Oniflow Patch Update Failed') | Out-Null
}
""",
            encoding="utf-8",
        )
        return script

    @staticmethod
    def _app_executable_path() -> Path:
        if getattr(sys, "frozen", False):
            return Path(sys.executable)
        candidate = ROOT / "Oniflow.exe"
        return candidate if candidate.is_file() else Path(sys.executable)

    @staticmethod
    def _pipeline_python() -> Path:
        return pipeline_python()

    def cancel(self) -> None:
        self.cancelled = True
        self.status.set("Stopping process...")
        self._stop_process()

    def _stop_process(self) -> None:
        process = self.process
        if process and process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

    def toggle_pause(self) -> None:
        if not self.process or self.process.poll() is not None:
            return
        try:
            suspend_process_tree(self.process.pid, not self.paused)
            if self.paused:
                self.paused = False
                self.pause_button.configure(text="Pause")
                self.status.set("Processing resumed")
                self._log("Processing resumed.")
            else:
                self.paused = True
                self.pause_button.configure(text="Resume")
                self.status.set("Processing paused")
                self._log("Processing paused.")
        except Exception as exc:
            self._log(f"Pause or resume failed: {exc}")

    def _log_job_estimate(self) -> None:
        total_frames = 0
        total_bytes = 0
        for item in self.items:
            info = probe_video(item.path)
            multiplier = frame_rate_target(self._frame_rate_choice(), info.fps) / info.fps
            output_frames = int(info.frame_count * multiplier)
            total_frames += output_frames
            # Near-lossless HEVC intermediate measured at ~0.055 bytes/pixel per
            # frame; budget 0.12 to cover detailed footage and the final file.
            working_bytes = output_frames * info.width * info.height * 0.12
            working_bytes *= 1 + (int(UPSCALE_FACTORS[self.upscale.get()]) ** 2 if self.upscale.get() != "Off" else 0)
            total_bytes += max(item.path.stat().st_size * multiplier, working_bytes)
        estimated_gb = total_bytes / 1024**3
        free_gb = shutil.disk_usage(self.output_dir.get()).free / 1024**3
        self._log(
            f"Estimate: {len(self.items)} video(s) | approximately {total_frames:,} output frames | "
            f"up to {estimated_gb:.2f} GB working/output data | {free_gb:.1f} GB free"
        )

    def _startup_device_check(self) -> None:
        try:
            local_ffmpeg = ROOT / "tools" / "ffmpeg.exe"
            ffmpeg = str(local_ffmpeg) if local_ffmpeg.is_file() else "ffmpeg"
            gpu_result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if gpu_result.returncode:
                raise RuntimeError(gpu_result.stderr.strip() or "nvidia-smi failed")
            name, memory, driver = [part.strip() for part in gpu_result.stdout.split(",")]
            encoder_result = subprocess.run(
                [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if encoder_result.returncode:
                raise RuntimeError(encoder_result.stderr.strip() or "FFmpeg encoder check failed")
            encoders = encoder_result.stdout
            supported = [label for label, codec in (("AV1", "av1_nvenc"), ("HEVC", "hevc_nvenc"), ("H.264", "h264_nvenc")) if codec in encoders]
            self.events.put(("device", {
                "gpu": name,
                "vram_mb": int(memory),
                "driver": driver,
                "encoders": supported,
            }))
        except FileNotFoundError:
            # nvidia-smi comes with every NVIDIA driver, so this PC has none.
            cards = [name for name in self._graphics_card_names()
                     if any(maker in name.lower() for maker in ("radeon", "amd", "intel"))]
            rocm = next((name for name in cards if "radeon rx 90" in name.lower()), None)
            if rocm:
                self.other_gpu = rocm
                self.events.put(("log", f"Device check: {rocm} | AMD support is experimental: every model runs on "
                                 "this card, videos are encoded with AMD AMF."))
            elif cards:
                self.other_gpu = cards[0]
                self.events.put(("log", f"Device check: {', '.join(cards)} | This PC runs the RIFE 4.6 Vulkan model. "
                                 "GMFSS and the other RIFE versions need an NVIDIA GeForce GTX 10-series or newer "
                                 "card, or an AMD Radeon RX 9000-series card."))
            else:
                self.events.put(("log", "WARNING: No NVIDIA graphics driver was found. Oniflow needs an NVIDIA "
                                 "GeForce GTX 10-series or newer card, or an AMD Radeon RX 9000-series card, "
                                 "with a current graphics driver."))
        except Exception as exc:
            self.events.put(("log", f"Device compatibility check failed: {exc}"))

    @staticmethod
    def _graphics_card_names() -> list[str]:
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_VideoController).Name"],
                capture_output=True, text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    @staticmethod
    def _friendly_error(line: str) -> str:
        lowered = line.lower()
        if "out of memory" in lowered:
            return "ERROR: GPU VRAM is insufficient. Use 4K Memory Saver, Fast quality, or a lower multiplier."
        if "no space left" in lowered or "not enough space" in lowered:
            return "ERROR: The selected drive does not have enough free space."
        if "permission denied" in lowered or "access is denied" in lowered:
            return "ERROR: Oniflow cannot access a required file or folder. Select another output directory."
        if line.startswith("ERROR: Command"):
            return "ERROR: Interpolation engine stopped unexpectedly. Review the preceding log messages."
        return line

    def _poll_events(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._log(str(payload))
            elif kind == "status":
                self.status.set(str(payload))
            elif kind in {"license", "license_error"}:
                window = self.license_window
                if window and window.winfo_exists():
                    for button in self.license_buttons:
                        button.configure(state="normal")
                    if kind == "license":
                        self._install_license(str(payload), window)
                    else:
                        messagebox.showerror("Oniflow License", str(payload), parent=window)
            elif kind == "device":
                caps = payload
                if isinstance(caps, dict):
                    self.device_caps = caps
                    supported = caps.get("encoders", [])
                    self._log(
                        f"Device check: {caps.get('gpu')} | {caps.get('vram_mb')} MB VRAM | "
                        f"Driver {caps.get('driver')} | Encoders: {', '.join(supported)}"
                    )
                    if not supported:
                        messagebox.showerror("Unsupported GPU", "No supported NVIDIA NVENC encoder was detected.")
            elif kind == "gpu":
                self.gpu.set(str(payload).replace("NVIDIA GeForce ", ""))  # the full name pushed Settings aside
                self.root.after(2000, self._start_gpu_update)
            elif kind == "render":
                self._render_queue()
            elif kind == "render_status":
                self._render_process_status()
            elif kind == "archive":
                item = payload
                if isinstance(item, QueueItem):
                    if item in self.items:
                        self.items.remove(item)
                    self._render_queue()
                    self._render_process_status()
            elif kind == "access_success":
                self._record_successful_clip()
            elif kind == "progress":
                value = float(payload)
                self.progress.set(value)
                self._light_progress(value > 0)
                self.progress_text.set(f"{value * 100:.1f}%")
                elapsed = time.monotonic() - self.started_at
                remaining = elapsed * (1 - value) / value if value > 0 else 0
                self.eta_text.set(f"ETA {int(remaining // 60):02d}:{int(remaining % 60):02d}")
            elif kind == "update_progress":
                downloaded, total = payload
                downloaded_mb = int(downloaded) / (1024 * 1024)
                if total:
                    total_mb = int(total) / (1024 * 1024)
                    value = min(max(int(downloaded) / int(total), 0.0), 1.0)
                    self.progress.set(value)
                    self._light_progress(value > 0)
                    self.progress_text.set(f"{value * 100:.1f}%")
                    self.status.set(f"Downloading update {downloaded_mb:.0f}/{total_mb:.0f} MB")
                else:
                    self.status.set(f"Downloading update {downloaded_mb:.0f} MB")
                    self.progress_text.set("Downloading")
                self.eta_text.set("ETA --:--")
            elif kind == "done":
                self._set_job_running(False)
                self.status.set("Stopped" if self.cancelled else f"Completed. {payload} failed.")
                if not self.cancelled:
                    self.progress.set(1)
                    self.progress_text.set("100%")
                    if self.previewing:
                        self.status.set("Preview ready" if self.preview_result else "Preview failed. See Process Log.")
                        if self.preview_result:
                            os.startfile(self.preview_result)
                    elif self.settings["open_output"]:
                        os.startfile(self.output_dir.get())
                    if self.settings["notify_complete"] and not self.previewing:
                        messagebox.showinfo("Oniflow", f"Processing completed. {payload} failed.")
        self._update_discord()
        self.root.after(100, self._poll_events)

    def _update_discord(self) -> None:
        self.discord.wanted = discord_activity(
            self.activity_job, self.progress.get(), self.paused, self.activity_since
        ) if DISCORD_APP_ID and self.settings["discord_activity"] else None

    def _start_gpu_update(self) -> None:
        threading.Thread(target=self._update_gpu, daemon=True).start()

    def _update_gpu(self) -> None:
        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            name, util, used, total = [part.strip() for part in result.stdout.split(",")]
            text = f"{name}  |  GPU {util}%  |  VRAM {used}/{total} MB"
        except Exception:
            text = self.other_gpu or "GPU unavailable"
        self.events.put(("gpu", text))

    def _log(self, text: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}\n"
        self.log.insert("end", line)
        self.log.see("end")
        if self.settings["save_logs"]:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line)

    @staticmethod
    def _unique_output(path: Path, taken: set[Path] = frozenset()) -> Path:
        if not path.exists() and path not in taken:
            return path
        counter = 2
        while True:
            candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
            if not candidate.exists() and candidate not in taken:
                return candidate
            counter += 1

    def _close(self) -> None:
        if self.process and self.settings["confirm_exit"] and not messagebox.askyesno(
            "Exit", "Processing is still active. Stop it and exit?"
        ):
            return
        self.cancel()
        backdrop = getattr(self, "backdrop", None)
        if backdrop:
            backdrop.stop_video()
        clear_previews()
        self.root.destroy()


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--ae-job":
        sys.exit(run_ae_job(Path(sys.argv[2])))
    if sys.platform == "win32":  # all windows of the app under one taskbar button
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(TASKBAR_ID)
    root = CTkDnD()
    AnimeVfiPro(root)
    root.mainloop()


if __name__ == "__main__":
    main()
