#!/usr/bin/env python3
"""Anime-focused video interpolation pipeline with a pluggable GMFSS engine."""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from runtime_security import verify_runtime_access


SCENE_RE = re.compile(r"pts_time:(?P<time>[0-9.]+)")
# A job's temporary folder carries the process ID of the job, see remove_abandoned_temp().
JOB_TEMP_RE = re.compile(r"anime-vfi-job(\d+)-")
BATCH_ITEM_RE = re.compile(r"VFI_BATCH_ITEM (\d+) ")
WINDOWS_CREATION_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class PipelineError(RuntimeError):
    pass


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: float
    duration: float
    frame_count: int
    codec: str
    pixel_format: str
    has_audio: bool
    has_subtitles: bool
    stream_index: int = 0
    pixel_shape: str = "1:1"  # width to height of one pixel; DVD video is not square
    start_offset: float = 0.0  # seconds from the start of the file to the first picture
    subtitle_codecs: tuple[str, ...] = ()


def backend_label(backend: str) -> str:
    labels = {
        "gmfss": "GMFSS",
        "rife425": "RIFE 4.25",
        "rife46": "RIFE 4.6",
        "rife46vulkan": "RIFE 4.6 Vulkan",
    }
    return labels.get(backend.lower(), backend.replace("_", " ").upper())


def torch_installed() -> bool:
    """False when Setup left PyTorch out: on graphics cards that can only run RIFE Vulkan."""
    site_packages = Path(__file__).resolve().parent / "work" / "python-runtime" / "Lib" / "site-packages"
    return not site_packages.is_dir() or (site_packages / "torch").is_dir()


def available_backends(config: dict[str, Any]) -> list[str]:
    found: list[str] = []
    needs_torch = torch_installed()
    for key, value in config.items():
        if not isinstance(value, dict):
            continue
        if key.endswith("_anime"):
            backend = key[: -len("_anime")]
            if not needs_torch and not backend.endswith("vulkan"):
                continue
            if f"{backend}_live_action" in config and backend not in found:
                found.append(backend)
    return found or ["gmfss"]


def run_command(
    command: list[str],
    capture: bool = False,
    cwd: Path | None = None,
    on_line: Callable[[str], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    print(f"VFI_TASK {Path(command[0]).name}", flush=True)
    # We decode child output as UTF-8, so child Python processes (the engine)
    # must encode as UTF-8 too; otherwise Windows defaults to cp1252 and the
    # engine crashes printing paths with characters such as "：".
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    if capture:
        return subprocess.run(
            command,
            check=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            cwd=cwd,
            env=env,
            creationflags=WINDOWS_CREATION_FLAGS,
        )

    process = subprocess.Popen(
        command,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=cwd,
        env=env,
        creationflags=WINDOWS_CREATION_FLAGS,
    )
    output: list[str] = []
    assert process.stdout
    for line in process.stdout:
        output.append(line)
        print(line, end="", flush=True)
        if on_line:
            on_line(line)
    return_code = process.wait()
    combined_output = "".join(output)
    if return_code:
        raise subprocess.CalledProcessError(return_code, command, output=combined_output)
    return subprocess.CompletedProcess(command, return_code, stdout=combined_output, stderr=None)


def failure_reason(exc: Exception) -> str:
    """What to tell the user: what a failed program said last, not its whole command."""
    lines = [line.strip() for line in str(getattr(exc, "output", None) or "").splitlines() if line.strip()]
    said = [line.removeprefix("ERROR:").strip() for line in lines if line.startswith("ERROR:")]
    return (said or [line for line in lines if "%|" not in line] or [str(exc)])[-1]


def require_tool(name: str) -> str:
    local_tool = Path(__file__).resolve().parent / "tools" / f"{name}.exe"
    path = str(local_tool) if local_tool.is_file() else shutil.which(name)
    if not path:
        raise PipelineError(f"{name} tidak ditemukan di PATH.")
    return path


def choose_amd_library(clips: list[tuple[VideoInfo, float]]) -> None:
    """Pick the matrix library for the next engine start. Only AMD's PyTorch reads these settings.

    hipBLASLt takes about 8 s to start on an RX 9060 XT, but then saves 0.16 s per Full HD source
    frame, so it pays off after about 48 of them. Shorter jobs run without it.
    """
    work = sum(info.frame_count * info.width * info.height * scale**2 for info, scale in clips)
    for name in ("TORCH_BLAS_PREFER_HIPBLASLT", "ROCBLAS_USE_HIPBLASLT"):
        os.environ.pop(name, None)
        if work <= 40 * 1920 * 1080:
            os.environ[name] = "0"


def parse_rate(value: str) -> float:
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError) as exc:
        raise PipelineError(f"Frame rate tidak valid: {value}") from exc


def engine_multiplier(source_fps: float, target_fps: float) -> int:
    """Whole multiplier for the engine: exact for 2x/4x/..., else the next one up.

    The engine places frames at their true times for any target FPS (for
    example 23.976 -> 60); the multiplier only sizes the motion scale.
    """
    multiplier = round(target_fps / source_fps)
    if multiplier >= 2 and abs(source_fps * multiplier - target_fps) <= 0.02:
        return multiplier
    return max(2, math.ceil(target_fps / source_fps))


def resolve_motion_scale(
    width: int,
    height: int,
    requested_scale: float,
    uhd_mode: str,
    multiplier: int = 2,
    motion_profile: str = "standard",
) -> float:
    is_4k = width >= 3840 or height >= 2160
    if uhd_mode == "memory" or (uhd_mode == "auto" and is_4k):
        return min(requested_scale, 0.5)

    if motion_profile == "extreme":
        if multiplier >= 10:
            return min(requested_scale, 0.25)
        if multiplier >= 8:
            return min(requested_scale, 0.5)
        if multiplier >= 6:
            return min(requested_scale, 0.5)
        return min(requested_scale, 0.75)

    return requested_scale


def probe_video(path: Path) -> VideoInfo:
    ffprobe = require_tool("ffprobe")
    try:
        result = run_command(
            [
                ffprobe,
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(path),
            ],
            capture=True,
        )
    except subprocess.CalledProcessError as exc:
        details = str(exc.stderr or exc.output or "").strip()
        if details:
            details = "\n" + details[-1200:]
        raise PipelineError(f"ffprobe gagal membaca video: {path}{details}") from exc
    data = json.loads(result.stdout)
    # Cover art also counts as a video stream.
    video = next((s for s in data["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise PipelineError("Input tidak memiliki stream video.")
    duration = float(video.get("duration") or data["format"].get("duration") or 0)
    fps = parse_rate(video.get("avg_frame_rate") or video["r_frame_rate"])
    frame_count = int(video.get("nb_frames") or round(duration * fps))
    types = {stream["codec_type"] for stream in data["streams"]}
    width, height = int(video["width"]), int(video["height"])
    if not width or not height:
        raise PipelineError(f"No picture of this video can be read, it is damaged: {path}")
    pixel_shape = video.get("sample_aspect_ratio", "1:1")
    if pixel_shape.startswith("0:") or pixel_shape == "N/A":
        pixel_shape = "1:1"
    rotation = next((side["rotation"] for side in video.get("side_data_list", []) if "rotation" in side), 0)
    if round(abs(rotation) / 90) % 2:  # phones store upright videos on their side
        width, height = height, width
        pixel_shape = ":".join(reversed(pixel_shape.split(":")))
    return VideoInfo(
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        frame_count=frame_count,
        codec=video["codec_name"],
        pixel_format=video.get("pix_fmt", "unknown"),
        has_audio="audio" in types,
        has_subtitles="subtitle" in types,
        stream_index=video["index"],
        pixel_shape=pixel_shape,
        start_offset=max(0.0, float(video.get("start_time") or 0) - float(data["format"].get("start_time") or 0)),
        subtitle_codecs=tuple(s.get("codec_name", "") for s in data["streams"] if s["codec_type"] == "subtitle"),
    )


def exact_rate(fps: float) -> str:
    """ffmpeg rate for fps: the exact NTSC fraction (24000/1001) when fps is one,
    so editors place every frame on its own frame boundary."""
    for denominator in (1, 1001):
        numerator = round(fps * denominator)
        if abs(numerator / denominator - fps) < 1e-4:
            return f"{numerator}/{denominator}"
    rate = Fraction(fps).limit_denominator(1000000)
    return f"{rate.numerator}/{rate.denominator}"


def video_size(info: VideoInfo) -> tuple[int, int]:
    """Output size for a source: 4:2:0 video needs even dimensions, so an odd
    width or height drops its last pixel column or row."""
    return info.width - info.width % 2, info.height - info.height % 2


def half_size(info: VideoInfo) -> VideoInfo:
    """What the engine reads with --half-size."""
    return replace(info, width=info.width // 4 * 2, height=info.height // 4 * 2)


def check_engine_resolution(silent_info: VideoInfo, info: VideoInfo) -> None:
    if (silent_info.width, silent_info.height) != video_size(info):
        raise PipelineError(
            "Engine menghasilkan resolusi yang berbeda dari input: "
            f"{silent_info.width}x{silent_info.height} != {info.width}x{info.height}"
        )
    if video_size(info) != (info.width, info.height):
        print(
            f"VFI_NOTICE odd resolution {info.width}x{info.height}; output is "
            f"{silent_info.width}x{silent_info.height} (video needs even dimensions)",
            flush=True,
        )


def detect_scenes(path: Path, threshold: float) -> list[float]:
    ffmpeg = require_tool("ffmpeg")
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-i",
            str(path),
            "-vf",
            f"select='gt(scene,{threshold})',metadata=print",
            "-an",
            "-f",
            "null",
            "-",
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        creationflags=WINDOWS_CREATION_FLAGS,
    )
    if result.returncode:
        raise PipelineError("Deteksi scene gagal.\n" + result.stderr[-1200:])
    return [float(match.group("time")) for match in SCENE_RE.finditer(result.stderr)]


def analyze(input_path: Path, report_path: Path, scene_threshold: float) -> None:
    info = probe_video(input_path)
    scenes = detect_scenes(input_path, scene_threshold)
    report = {
        "input": str(input_path.resolve()),
        "video": asdict(info),
        "analysis": {
            "scene_threshold": scene_threshold,
            "scene_changes": len(scenes),
            "scene_change_times": scenes,
        },
        "recommendation": {
            "engine": "gmfss",
            "target_fps": 60,
            "protect_scene_changes": True,
            "preserve_held_frames": True,
            "encoder": "av1_nvenc",
            "pixel_format": "p010le",
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Laporan tersimpan: {report_path}")


def render_template(template: list[str], values: dict[str, str]) -> list[str]:
    try:
        return [part.format(**values) for part in template]
    except KeyError as exc:
        raise PipelineError(f"Placeholder konfigurasi tidak dikenal: {exc}") from exc


def resolve_engine_python(command: list[str]) -> list[str]:
    """Use current Python for source checkouts without bundled runtime."""
    if not command:
        return command
    executable = Path(command[0])
    if executable.is_file():
        return command
    if executable.name.lower() == "python.exe":
        fallback = Path(sys.executable).resolve()
        print(
            f"VFI_NOTICE bundled Python not found; using current Python: {fallback}",
            flush=True,
        )
        return [str(fallback), *command[1:]]
    return command


def validate_engine_command(command: list[str], cwd: Path | None) -> None:
    """Allow only the bundled engine entry points."""
    project_root = Path(__file__).resolve().parent
    allowed_python = {
        (project_root / "work" / "python-runtime" / "python.exe").resolve(),
        (project_root / "work" / "gmfss-venv" / "Scripts" / "python.exe").resolve(),
        Path(sys.executable).resolve(),
    }
    allowed_cwd = (project_root / "work" / "GMFSS_Fortuna").resolve()
    if len(command) < 2:
        raise PipelineError("GMFSS engine command is incomplete.")
    executable = Path(command[0]).resolve()
    script = Path(command[1])
    resolved_script = ((cwd or project_root) / script).resolve() if not script.is_absolute() else script.resolve()
    allowed_scripts = {(allowed_cwd / name).resolve() for name in ("inference_video.py", "rife_vulkan.py", "upscale_vulkan.py")}
    if executable not in allowed_python or resolved_script not in allowed_scripts or cwd != allowed_cwd:
        raise PipelineError("Unsafe GMFSS engine command was blocked.")


def load_config(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PipelineError(f"Konfigurasi tidak ditemukan: {path}") from exc
    except json.JSONDecodeError as exc:
        raise PipelineError(f"JSON konfigurasi tidak valid: {exc}") from exc


def interpolate_preview(input_path: Path, output_path: Path, target_fps: int) -> None:
    ffmpeg = require_tool("ffmpeg")
    run_command(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-i",
            str(input_path),
            "-vf",
            f"minterpolate=fps={target_fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p6",
            "-cq",
            "16",
            "-c:a",
            "copy",
            str(output_path),
        ]
    )


def atempo_filter(speed: float) -> str:
    """Build a valid FFmpeg atempo chain for speeds outside the 0.5 to 2.0 range."""
    if speed <= 0:
        raise PipelineError("Kecepatan audio harus lebih besar dari nol.")
    factors: list[float] = []
    while speed < 0.5:
        factors.append(0.5)
        speed /= 0.5
    while speed > 2.0:
        factors.append(2.0)
        speed /= 2.0
    factors.append(speed)
    return ",".join(f"atempo={factor:.8f}".rstrip("0").rstrip(".") for factor in factors)


def nvidia_driver_present() -> bool:
    """NVENC needs nvcuda.dll, which every NVIDIA driver installs."""
    try:
        ctypes.WinDLL("nvcuda.dll")
    except (AttributeError, OSError):
        return False
    return True


def mux_final(
    silent_video: Path,
    source: Path,
    output: Path,
    config: dict[str, Any],
    slow_motion_factor: int = 1,
    source_info: VideoInfo | None = None,
) -> None:
    print("VFI_STAGE mux", flush=True)
    ffmpeg = require_tool("ffmpeg")
    encoder = config.get("encoder", {})
    audio = config.get("audio", {})
    mute_audio = audio.get("mute", False)
    preserve_metadata = config.get("preserve_metadata", True)
    preserve_subtitles = config.get("preserve_subtitles", True)
    is_mp4 = output.suffix.lower() == ".mp4"
    slow_motion = slow_motion_factor > 1
    source_available = source.is_file()
    if source_info is None:
        source_info = probe_video(source)
    silent_info = probe_video(silent_video)
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-i",
        str(silent_video),
    ]
    if source_available:
        if source_info.start_offset > 0.03:
            # The new video starts at its first picture, so the sound starts there too.
            command.extend(["-ss", f"{source_info.start_offset:.6f}"])
        command.extend(["-i", str(source)])
    elif not mute_audio or preserve_metadata:
        print("VFI_NOTICE source video is unavailable during mux; output will omit source audio and metadata", flush=True)
    command.extend([
        "-map",
        "0:v:0",
    ])
    codec = encoder.get("codec", "prores_ks")
    if codec == "h264_nvenc" and max(video_size(source_info)) > 4096:
        codec = "hevc_nvenc"  # NVENC H.264 stops at 4096 pixels a side
        print("VFI_NOTICE video is larger than 4096 pixels; encoding HEVC instead of H.264", flush=True)
    pixel_format = encoder.get("pixel_format", "p010le")
    if codec == "h264_nvenc" and pixel_format != "yuv420p":
        pixel_format = "yuv420p"  # only RTX 50-series cards encode 10-bit H.264, and few players show it
        print("VFI_NOTICE H.264 is always 8-bit; choose AV1 or HEVC for 10-bit", flush=True)
    command.extend(["-c:v", codec])
    if codec == "prores_ks":
        command.extend([
            "-profile:v",
            str(encoder.get("profile", "4444xq")),
            "-pix_fmt",
            encoder.get("pixel_format", "yuv444p10le"),
        ])
        if encoder.get("bits_per_mb"):
            command.extend(["-bits_per_mb", str(encoder["bits_per_mb"])])
    else:
        command.extend([
            "-preset",
            encoder.get("preset", "p7"),
            "-cq",
            str(encoder.get("cq", 10)),
            "-pix_fmt",
            pixel_format,
            # Without this a whole clip has one keyframe, and an editor that jumps in it (a fast
            # speed ramp) decodes from the start again: 60 s instead of 7.5 s in After Effects.
            "-g",
            "16",
        ])
        if encoder.get("tune"):
            command.extend(["-tune", str(encoder["tune"])])
        if encoder.get("multipass"):
            command.extend(["-multipass", str(encoder["multipass"])])
        if encoder.get("bitrate"):
            command.extend(["-b:v", str(encoder["bitrate"])])
        if encoder.get("maxrate"):
            command.extend(["-maxrate", str(encoder["maxrate"])])
        if encoder.get("bufsize"):
            command.extend(["-bufsize", str(encoder["bufsize"])])
    video_filters: list[str] = []
    target_width, target_height = video_size(source_info)
    if (silent_info.width, silent_info.height) != (target_width, target_height):
        video_filters.append(f"scale={target_width}:{target_height}:flags=lanczos")
    if source_info.pixel_shape != "1:1":
        video_filters.append(f"setsar={source_info.pixel_shape.replace(':', '/')}")
    if slow_motion:  # the same frames, shown longer
        video_filters.append(f"setpts={slow_motion_factor}*PTS")
        command.extend(["-r", exact_rate(silent_info.fps / slow_motion_factor)])
    if video_filters:
        command.extend(["-filter:v", ",".join(video_filters)])
    if not mute_audio and source_available:
        command.extend(["-map", "1:a?"])
    if preserve_metadata and source_available:
        command.extend(["-map_metadata", "1"])
    if slow_motion or not preserve_metadata:
        command.extend(["-map_chapters", "-1"])
    if mute_audio or not source_available:
        command.append("-an")
        if is_mp4:
            command.extend(["-movflags", "+faststart"])
    elif slow_motion:
        command.extend(["-filter:a", atempo_filter(1 / slow_motion_factor), "-c:a", "aac", "-b:a", str(audio.get("slowmo_bitrate", "320k"))])
    elif is_mp4:
        command.extend(["-c:a", "copy", "-movflags", "+faststart"])
    elif output.suffix.lower() == ".mov":
        command.extend(["-c:a", "pcm_s16le"])
    else:
        if preserve_subtitles and not slow_motion:
            command.extend(["-map", "1:s?", "-c:s", "copy"])
            for number, subtitle_codec in enumerate(source_info.subtitle_codecs):
                if subtitle_codec == "mov_text":  # MP4's own kind, which MKV cannot hold
                    command.extend([f"-c:s:{number}", "srt"])
            command.extend(["-map", "1:t?"])  # the fonts of the subtitles
        command.extend(["-c:a", "copy" if audio.get("copy_for_mkv", True) else "aac"])
    if output.suffix.lower() in (".mp4", ".mov"):
        # Lengths are stored in milliseconds otherwise. That cut a little off the last frame, and
        # After Effects read a clip of 57 frames at 480 fps as 483.185 fps.
        ticks = int(exact_rate(silent_info.fps / max(slow_motion_factor, 1)).partition("/")[0])
        ticks *= math.ceil(90000 / ticks)
        if ticks < 2**31:
            command.extend(["-movie_timescale", str(ticks)])
    # Keep every interpolated frame: end at the video's length rather than at
    # the shortest stream, which cut the video when the audio was shorter.
    video_duration = silent_info.frame_count / silent_info.fps * max(slow_motion_factor, 1)
    command.extend(["-t", f"{video_duration:.6f}", str(output)])

    def replace_option(arguments: list[str], option: str, value: str) -> list[str]:
        updated = list(arguments)
        if option in updated:
            index = updated.index(option) + 1
            if index < len(updated):
                updated[index] = value
        return updated

    def run_mux_attempt(arguments: list[str]) -> None:
        try:
            run_command(arguments)
        except subprocess.CalledProcessError as exc:
            if "while opening encoder" in str(exc.output or "") and "[aac " not in str(exc.output or ""):
                raise  # The video encoder failed; the audio is not to blame.
            if not is_mp4 or mute_audio or slow_motion or not source_available or "-c:a" not in arguments:
                raise
            print("VFI_NOTICE source audio is not MP4-compatible; falling back to AAC", flush=True)
            fallback = list(arguments)
            audio_codec_index = fallback.index("-c:a") + 1
            fallback[audio_codec_index] = audio.get("mp4_fallback_codec", "aac")
            fallback[audio_codec_index + 1:audio_codec_index + 1] = ["-q:a", "2"]
            run_command(fallback)

    def amf_variant(nvenc_command: list[str], nvenc_codec: str) -> list[str]:
        """The same codec on an AMD card's encoder (AMF), at the same quality number."""
        amf_command = replace_option(nvenc_command, "-c:v", nvenc_codec.replace("_nvenc", "_amf"))
        amf_command = remove_command_options(amf_command, {"-preset", "-cq", "-multipass", "-tune"})
        quality = str(encoder.get("cq", 10))
        output_argument = amf_command.pop()
        amf_command.extend(["-quality", "quality", "-rc", "cqp", "-qp_i", quality, "-qp_p", quality, output_argument])
        return amf_command

    attempts = [("configured encoder", command)]
    if codec.endswith("_nvenc"):
        attempts.append(("AMD AMF encoder", amf_variant(command, codec)))
        h264_command = replace_option(command, "-c:v", "h264_nvenc")
        h264_command = replace_option(h264_command, "-pix_fmt", "yuv420p")
        if codec == "av1_nvenc":
            attempts.append(("H.264 NVENC fallback", h264_command))
            # AMD cards before the RX 7000-series have no AV1 encoder.
            attempts.append(("H.264 AMD AMF fallback", amf_variant(h264_command, "h264_nvenc")))

        # Windows' own encoder: the bundled FFmpeg is the LGPL build, without x264.
        # Measured at 1080p: quality 90 is slightly better than x264 at crf 16, in a larger file.
        software_command = replace_option(h264_command, "-c:v", "h264_mf")
        software_command = replace_option(software_command, "-pix_fmt", "nv12")
        software_command = remove_command_options(software_command, {"-preset", "-cq", "-multipass", "-tune"})
        output_argument = software_command.pop()
        software_command.extend(["-rate_control", "quality", "-quality", "90", output_argument])
        attempts.append(("H.264 software fallback", software_command))
        # Windows' encoder refuses high frame rates (1080p: from about 180 fps); OpenH264 takes them.
        openh264_command = replace_option(h264_command, "-c:v", "libopenh264")
        openh264_command = remove_command_options(
            openh264_command, {"-preset", "-cq", "-multipass", "-tune", "-b:v", "-maxrate", "-bufsize"})
        output_argument = openh264_command.pop()
        openh264_command.extend(["-rc_mode", "quality", "-b:v", "200M", "-qmin", "10", "-qmax", "18", output_argument])
        attempts.append(("OpenH264 software fallback", openh264_command))
        if not nvidia_driver_present():
            attempts = [(name, arguments) for name, arguments in attempts
                        if not arguments[arguments.index("-c:v") + 1].endswith("_nvenc")]

    last_error: subprocess.CalledProcessError | None = None
    for attempt_name, attempt_command in attempts:
        try:
            if attempt_name != "configured encoder":
                print(f"VFI_NOTICE using {attempt_name}", flush=True)
            run_mux_attempt(attempt_command)
            break
        except subprocess.CalledProcessError as exc:
            last_error = exc
            if attempt_command is not attempts[-1][1]:
                output.unlink(missing_ok=True)
                continue
            raise
    output_info = probe_video(output)
    if (output_info.width, output_info.height) != video_size(source_info):
        output.unlink(missing_ok=True)
        raise PipelineError(
            "Resolusi output tidak cocok dengan input: "
            f"{output_info.width}x{output_info.height} != {source_info.width}x{source_info.height}"
        )


def process_running(process_id: int) -> bool:
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x00100000, False, process_id)  # SYNCHRONIZE
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such process
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 0  # 0: it has ended
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def remove_abandoned_temp(temp_root: Path | None) -> None:
    """Delete the temporary folders of jobs that were stopped or crashed: their process is gone."""
    for folder in Path(temp_root or tempfile.gettempdir()).glob("anime-vfi-job*"):
        match = JOB_TEMP_RE.match(folder.name)
        if not match or process_running(int(match[1])):
            continue
        for _ in range(10):  # A process that was just killed can hold its files a moment longer.
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(0.2)


def make_job_temp(temp_root: Path | None, keep: bool) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    """The job's temporary folder, and the object that deletes it unless it is to be kept."""
    if temp_root:
        temp_root.mkdir(parents=True, exist_ok=True)
    remove_abandoned_temp(temp_root)
    if keep:
        return Path(tempfile.mkdtemp(prefix="anime-vfi-kept-", dir=temp_root)), None
    owner = tempfile.TemporaryDirectory(prefix=f"anime-vfi-job{os.getpid()}-", dir=temp_root)
    return Path(owner.name), owner


MAX_VIDEO_SIDE = 8192  # the longest side HEVC and AV1 graphics card encoders take


def check_upscale(info: VideoInfo, factor: int) -> None:
    width, height = video_size(info)
    if factor > 1 and max(width, height) * factor > MAX_VIDEO_SIDE:
        raise PipelineError(
            f"Upscale {factor}x would make {width * factor}x{height * factor}; "
            f"the limit is {MAX_VIDEO_SIDE} pixels a side. Use a lower Upscale."
        )


def upscale(silent_video: Path, info: VideoInfo, factor: int, engine_python: str, cwd: Path) -> tuple[Path, VideoInfo]:
    """The interpolated video enlarged, and the source's info with the new size for the final file."""
    if factor <= 1:
        return silent_video, info
    print("VFI_STAGE upscale", flush=True)
    enlarged = silent_video.with_name(f"upscaled{silent_video.suffix}")
    command = [engine_python, "upscale_vulkan.py"]
    validate_engine_command(command, cwd)
    run_command([*command, "--video", str(silent_video), "--output", str(enlarged), "--factor", str(factor)], cwd=cwd)
    width, height = video_size(info)
    info = replace(info, width=width * factor, height=height * factor)
    check_engine_resolution(probe_video(enlarged), info)
    return enlarged, info


def interpolate_gmfss(
    input_path: Path,
    output_path: Path,
    target_fps: float,
    config: dict[str, Any],
    backend: str,
    mode: str,
    scale: float,
    scene_threshold: float | None,
    static_threshold: float | None,
    temp_root: Path | None,
    keep_temp: bool,
    slow_motion_factor: int,
    uhd_mode: str,
    throttle_ms: int,
    motion_profile: str,
    remove_duplicates: str = "off",
    upscale_factor: int = 1,
) -> None:
    profile_name = f"{backend}_{'anime' if mode == 'anime' else 'live_action'}"
    engine = config.get(profile_name) or config.get(backend, {})
    template = engine.get("command")
    if not isinstance(template, list) or not template:
        raise PipelineError(
            f"Isi {profile_name}.command di config.json dengan perintah implementasi {backend_label(backend)} Anda."
        )
    info = probe_video(input_path)
    check_upscale(info, upscale_factor)
    temp_dir, temp_owner = make_job_temp(temp_root, keep_temp)
    multiplier = engine_multiplier(info.fps, target_fps)
    requested_scale = scale
    scale = resolve_motion_scale(info.width, info.height, requested_scale, uhd_mode, multiplier, motion_profile)
    if uhd_mode == "memory" and scale != requested_scale:
        print("VFI_NOTICE memory-saver processing uses motion scale 0.5", flush=True)
    elif scale != requested_scale:
        if info.width >= 3840 or info.height >= 2160:
            print("VFI_NOTICE 4K input detected; using protected motion scale 0.5", flush=True)
        elif motion_profile == "extreme" and multiplier >= 10:
            print("VFI_NOTICE extreme motion profile detected; using protected motion scale 0.25", flush=True)
        elif motion_profile == "extreme" and multiplier >= 6:
            print("VFI_NOTICE extreme motion profile detected; using protected motion scale 0.5", flush=True)
    silent_video = temp_dir / f"gmfss_silent.{engine.get('output_extension', 'mp4')}"
    values = {
        "project_root": str(Path(__file__).resolve().parent),
        "input": str(input_path.resolve()),
        "output": str(silent_video.resolve()),
        "target_fps": f"{target_fps:.6f}".rstrip("0").rstrip("."),
        "multiplier": str(multiplier),
        "scale": str(scale),
        "temp_dir": str(temp_dir.resolve()),
    }
    cwd_value = engine.get("cwd")
    cwd = None
    if cwd_value:
        cwd_path = Path(str(cwd_value).format(**values))
        if not cwd_path.is_absolute():
            cwd_path = Path(__file__).resolve().parent / cwd_path
        cwd = cwd_path.resolve()
    print("VFI_STAGE interpolate", flush=True)
    command = resolve_engine_python(render_template(template, values))
    validate_engine_command(command, cwd)
    options = ["--remove-duplicates", remove_duplicates]
    if scene_threshold is not None:
        options.extend(["--scene-threshold", str(scene_threshold)])
    if static_threshold is not None:
        options.extend(["--static-threshold", str(static_threshold)])
    if throttle_ms > 0:
        options.extend(["--throttle-ms", str(throttle_ms)])
    command.extend(options)
    choose_amd_library([(info, scale)])
    made = info  # the size the engine works at
    while True:
        try:
            run_command(command, cwd=cwd)
            break
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 3:
                raise  # The engine found no GPU it can use and said why; another try would too.
            amp = "--amp" in command
            if "out of memory" in str(exc.output or "").lower():
                if scale > 0.5:
                    scale = 0.5
                    print("VFI_NOTICE GPU memory limit reached; retrying at motion scale 0.5", flush=True)
                elif made is info and any(Path(part).name == "inference_video.py" for part in command):
                    # The picture itself takes the memory: a lower motion scale does not change that.
                    made = half_size(info)
                    scale = min(requested_scale, 0.5) if uhd_mode == "memory" else requested_scale
                    options.append("--half-size")
                    print(f"VFI_NOTICE GPU memory limit reached; interpolating at half size, {made.width}x{made.height}", flush=True)
                else:
                    raise PipelineError(
                        f"This graphics card does not have enough memory for {info.width}x{info.height}. Use a "
                        "smaller video or the RIFE 4.25 model, and close other programs that use the card."
                    ) from exc
                values["scale"] = str(scale)
                command = [*resolve_engine_python(render_template(template, values)), *options]
                if not amp and "--amp" in command:
                    command.remove("--amp")
            elif amp:
                print("VFI_NOTICE mixed precision failed; retrying with full precision", flush=True)
                command = [argument for argument in command if argument != "--amp"]
            else:
                raise
            silent_video.unlink(missing_ok=True)
    if not silent_video.exists():
        raise PipelineError(f"GMFSS tidak membuat output yang diharapkan: {silent_video}")
    check_engine_resolution(probe_video(silent_video), made)
    silent_video, _ = upscale(silent_video, made, upscale_factor, command[0], cwd)
    if upscale_factor > 1:
        width, height = video_size(info)
        info = replace(info, width=width * upscale_factor, height=height * upscale_factor)
    # In the temporary folder until complete: stopping the job must not leave a broken video.
    partial = silent_video.with_name(f"final{output_path.suffix}")
    mux_final(silent_video, input_path, partial, config, slow_motion_factor, info)
    shutil.move(partial, output_path)
    if keep_temp:
        print(f"File sementara dipertahankan: {temp_dir}")
    if temp_owner:
        temp_owner.cleanup()


def remove_command_options(command: list[str], option_names: set[str]) -> list[str]:
    result: list[str] = []
    index = 0
    while index < len(command):
        argument = command[index]
        if argument in option_names:
            index += 2
            continue
        result.append(argument)
        index += 1
    return result


def interpolate_gmfss_batch(
    jobs: list[tuple[Path, Path, float]],
    config: dict[str, Any],
    backend: str,
    mode: str,
    scale: float,
    scene_threshold: float | None,
    static_threshold: float | None,
    temp_root: Path | None,
    keep_temp: bool,
    slow_motion_factor: int,
    uhd_mode: str,
    throttle_ms: int,
    motion_profile: str,
    remove_duplicates: str = "off",
    upscale_factor: int = 1,
) -> None:
    if not jobs:
        return
    if upscale_factor > 1:
        # Clips are normally finished while the engine works on the next one. The upscaler needs
        # the graphics card itself, and both at once can run out of memory, so go one by one.
        failed: list[str] = []
        for number, (input_path, output_path, target_fps) in enumerate(jobs, start=1):
            print(f"VFI_BATCH_ITEM {number} {len(jobs)}", flush=True)
            try:
                interpolate_gmfss(
                    input_path, output_path, target_fps, config, backend, mode, scale, scene_threshold,
                    static_threshold, temp_root, keep_temp, slow_motion_factor, uhd_mode, throttle_ms,
                    motion_profile, remove_duplicates, upscale_factor,
                )
            except (PipelineError, subprocess.CalledProcessError) as exc:
                failed.append(f"{input_path.name}: {failure_reason(exc)}")
                print(f"VFI_NOTICE {failed[-1]}", flush=True)
                continue
            print(f"VFI_BATCH_DONE {number} {len(jobs)}", flush=True)
        if failed:
            raise PipelineError("; ".join(failed))
        return
    profile_name = f"{backend}_{'anime' if mode == 'anime' else 'live_action'}"
    engine = config.get(profile_name) or config.get(backend, {})
    template = engine.get("command")
    if not isinstance(template, list) or not template:
        raise PipelineError(
            f"Isi {profile_name}.command di config.json dengan perintah implementasi {backend_label(backend)} Anda."
        )
    batch_temp, temp_owner = make_job_temp(temp_root, keep_temp)
    manifest_path = batch_temp / "gmfss-batch.json"
    batch_items: list[dict[str, Any]] = []
    prepared: list[tuple[Path, Path, Path, VideoInfo]] = []
    try:
        first_values: dict[str, str] | None = None
        for index, (input_path, output_path, target_fps) in enumerate(jobs, start=1):
            info = probe_video(input_path)
            multiplier = engine_multiplier(info.fps, target_fps)
            resolved_scale = resolve_motion_scale(
                info.width, info.height, scale, uhd_mode, multiplier, motion_profile
            )
            item_temp = batch_temp / f"item-{index:04d}"
            item_temp.mkdir(parents=True, exist_ok=True)
            silent_video = item_temp / f"gmfss_silent.{engine.get('output_extension', 'mp4')}"
            values = {
                "project_root": str(Path(__file__).resolve().parent),
                "input": str(input_path.resolve()),
                "output": str(silent_video.resolve()),
                "target_fps": f"{target_fps:.6f}".rstrip("0").rstrip("."),
                "multiplier": str(multiplier),
                "scale": str(resolved_scale),
                "temp_dir": str(item_temp.resolve()),
            }
            if first_values is None:
                first_values = values
            batch_items.append(
                {
                    "video": str(input_path.resolve()),
                    "output": str(silent_video.resolve()),
                    "fps": target_fps,
                    "multi": multiplier,
                    "scale": resolved_scale,
                    "scene_threshold": scene_threshold if scene_threshold is not None else 0.12,
                    "static_threshold": static_threshold if static_threshold is not None else 0.002,
                    "throttle_ms": throttle_ms,
                    "remove_duplicates": remove_duplicates,
                }
            )
            prepared.append((input_path, output_path, silent_video, info))
        assert first_values is not None
        cwd_value = engine.get("cwd")
        cwd = None
        if cwd_value:
            cwd_path = Path(str(cwd_value).format(**first_values))
            if not cwd_path.is_absolute():
                cwd_path = Path(__file__).resolve().parent / cwd_path
            cwd = cwd_path.resolve()
        command = resolve_engine_python(render_template(template, first_values))
        command = remove_command_options(command, {"--video", "--output", "--fps", "--multi", "--scale"})
        command.extend(["--batch-manifest", str(manifest_path.resolve())])
        validate_engine_command(command, cwd)
        manifest_path.write_text(json.dumps(batch_items, indent=2), encoding="utf-8")
        print("VFI_STAGE interpolate", flush=True)
        choose_amd_library([(clip[3], item["scale"]) for clip, item in zip(prepared, batch_items)])

        def finish(index: int) -> None:
            input_path, output_path, silent_video, info = prepared[index]
            if not silent_video.exists():
                raise PipelineError(f"GMFSS tidak membuat output yang diharapkan: {silent_video}")
            check_engine_resolution(probe_video(silent_video), info)
            # Under a temporary name until complete: stopping the job must not leave a broken video.
            partial = silent_video.with_name(f"final{output_path.suffix}")
            mux_final(silent_video, input_path, partial, config, slow_motion_factor, info)
            shutil.move(partial, output_path)
            if not keep_temp:
                silent_video.unlink(missing_ok=True)
            print(f"VFI_BATCH_DONE {index + 1} {len(prepared)}", flush=True)

        # Each clip is saved as soon as the engine moves on to the next one, while it works on
        # that, so stopping a long queue keeps every clip that was finished.
        finished: dict[int, Future[None]] = {}
        errors: dict[int, Exception] = {}
        start = 0
        with ThreadPoolExecutor(max_workers=1) as saver:
            while start < len(prepared):
                working = -1  # the clip the engine is on

                def on_line(line: str) -> None:
                    nonlocal working
                    match = BATCH_ITEM_RE.search(line)
                    if match:
                        working = int(match[1]) - 1
                        if working > start:
                            finished[working - 1] = saver.submit(finish, working - 1)

                try:
                    run_command([*command, "--batch-start", str(start + 1)], cwd=cwd, on_line=on_line)
                    finished[working] = saver.submit(finish, working)
                    break
                except subprocess.CalledProcessError:
                    if working < 0:
                        raise  # The engine itself does not start.
                # One clip must not stop the others. It gets another try by itself, with the lighter
                # settings for graphics cards that ran out of memory, and the engine starts again after it.
                input_path, output_path, target_fps = jobs[working]
                print(f"VFI_NOTICE {input_path.name} failed; trying it by itself", flush=True)
                try:
                    interpolate_gmfss(
                        input_path, output_path, target_fps, config, backend, mode, scale, scene_threshold,
                        static_threshold, temp_root, keep_temp, slow_motion_factor, uhd_mode, throttle_ms,
                        motion_profile, remove_duplicates,
                    )
                    print(f"VFI_BATCH_DONE {working + 1} {len(prepared)}", flush=True)
                except (PipelineError, subprocess.CalledProcessError) as exc:
                    errors[working] = exc
                    print(f"VFI_NOTICE {input_path.name} was skipped: {failure_reason(exc)}", flush=True)
                start = working + 1
        errors.update({index: saved.exception() for index, saved in finished.items() if saved.exception()})
        if errors:
            raise PipelineError("; ".join(f"{prepared[index][0].name}: {failure_reason(errors[index])}" for index in sorted(errors)))
        if keep_temp:
            print(f"File sementara batch dipertahankan: {batch_temp}")
    finally:
        if temp_owner:
            temp_owner.cleanup()


def doctor() -> None:
    checks = {
        "ffmpeg": shutil.which("ffmpeg"),
        "ffprobe": shutil.which("ffprobe"),
        "nvidia-smi": shutil.which("nvidia-smi"),
    }
    for name, path in checks.items():
        print(f"{name:12} {'OK' if path else 'MISSING':8} {path or ''}")
    if checks["nvidia-smi"]:
        result = run_command(
            [
                checks["nvidia-smi"],
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader",
            ],
            capture=True,
        )
        print("GPU          ", result.stdout.strip())
    if not all(checks.values()):
        raise PipelineError("Lengkapi alat yang berstatus MISSING.")


def existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"File tidak ditemukan: {value}")
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pipeline interpolasi video anime berbasis GMFSS.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Periksa kesiapan sistem.")

    analyze_parser = sub.add_parser("analyze", help="Analisis scene.")
    analyze_parser.add_argument("input", type=existing_file)
    analyze_parser.add_argument("--report", type=Path, default=Path("outputs/analysis.json"))
    analyze_parser.add_argument("--scene-threshold", type=float, default=0.32)

    run_parser = sub.add_parser("run", help="Jalankan interpolasi.")
    run_parser.add_argument("input", type=existing_file)
    run_parser.add_argument("output", type=Path)
    target_group = run_parser.add_mutually_exclusive_group()
    target_group.add_argument("--fps", type=float, help="FPS tujuan, misalnya 60. Boleh bukan kelipatan FPS sumber.")
    target_group.add_argument("--multiplier", type=int, default=2, help="Pengali FPS. Nilai bawaan: 2.")
    run_parser.add_argument("--engine", choices=["gmfss", "preview"], default="gmfss")
    run_parser.add_argument("--backend", default="gmfss", help="Backend interpolasi yang tersedia di config.json.")
    run_parser.add_argument("--mode", choices=["anime", "live-action"], default="anime")
    run_parser.add_argument("--scale", type=float, choices=[0.5, 0.75, 1.0], default=1.0)
    run_parser.add_argument("--scene-threshold", type=float)
    run_parser.add_argument("--static-threshold", type=float)
    run_parser.add_argument("--remove-duplicates", choices=["off", "auto", "strong"], default="off",
                            help="Ganti frame yang berulang dengan gerakan antar gambar.")
    run_parser.add_argument("--upscale", type=int, choices=[1, 2, 4], default=1, help="Perbesar resolusi hasil.")
    run_parser.add_argument("--temp-dir", type=Path)
    run_parser.add_argument("--throttle-ms", type=int, choices=range(0, 101), default=0)
    run_parser.add_argument("--config", type=Path, default=Path("config.json"))
    run_parser.add_argument("--keep-temp", action="store_true")
    run_parser.add_argument(
        "--slow-motion-factor",
        type=int,
        choices=[1, 2, 4, 6, 8, 10],
        default=1,
        help="Perlambat video dengan membagi FPS hasil interpolasi. Nilai 1 menonaktifkan slow motion.",
    )
    run_parser.add_argument(
        "--uhd-mode",
        choices=["auto", "full", "memory"],
        default="auto",
        help="Strategi VRAM untuk video resolusi tinggi.",
    )
    run_parser.add_argument(
        "--motion-profile",
        choices=["standard", "extreme"],
        default="standard",
        help="Profil proteksi gerak. Extreme lebih agresif menurunkan motion scale untuk mengurangi ghosting.",
    )

    batch_parser = sub.add_parser("batch", help="Jalankan beberapa interpolasi dalam satu proses engine.")
    batch_parser.add_argument("manifest", type=existing_file, help="JSON list berisi input dan output.")
    target_group = batch_parser.add_mutually_exclusive_group()
    target_group.add_argument("--fps", type=float, help="FPS tujuan untuk semua video.")
    target_group.add_argument("--multiplier", type=int, default=2, help="Pengali FPS. Nilai bawaan: 2.")
    batch_parser.add_argument("--engine", choices=["gmfss", "preview"], default="gmfss")
    batch_parser.add_argument("--backend", default="gmfss", help="Backend interpolasi yang tersedia di config.json.")
    batch_parser.add_argument("--mode", choices=["anime", "live-action"], default="anime")
    batch_parser.add_argument("--scale", type=float, choices=[0.5, 0.75, 1.0], default=1.0)
    batch_parser.add_argument("--scene-threshold", type=float)
    batch_parser.add_argument("--static-threshold", type=float)
    batch_parser.add_argument("--remove-duplicates", choices=["off", "auto", "strong"], default="off",
                              help="Ganti frame yang berulang dengan gerakan antar gambar.")
    batch_parser.add_argument("--upscale", type=int, choices=[1, 2, 4], default=1, help="Perbesar resolusi hasil.")
    batch_parser.add_argument("--temp-dir", type=Path)
    batch_parser.add_argument("--throttle-ms", type=int, choices=range(0, 101), default=0)
    batch_parser.add_argument("--config", type=Path, default=Path("config.json"))
    batch_parser.add_argument("--keep-temp", action="store_true")
    batch_parser.add_argument(
        "--slow-motion-factor",
        type=int,
        choices=[1, 2, 4, 6, 8, 10],
        default=1,
        help="Perlambat video dengan membagi FPS hasil interpolasi. Nilai 1 menonaktifkan slow motion.",
    )
    batch_parser.add_argument(
        "--uhd-mode",
        choices=["auto", "full", "memory"],
        default="auto",
        help="Strategi VRAM untuk video resolusi tinggi.",
    )
    batch_parser.add_argument(
        "--motion-profile",
        choices=["standard", "extreme"],
        default="standard",
        help="Profil proteksi gerak. Extreme lebih agresif menurunkan motion scale untuk mengurangi ghosting.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "doctor":
            doctor()
        elif args.command == "analyze":
            analyze(args.input, args.report, args.scene_threshold)
        elif args.command == "run":
            root = Path(__file__).resolve().parent
            access_ok, access_message = verify_runtime_access(root, require_manifest=(root / "integrity-manifest.json").is_file())
            if not access_ok:
                raise PipelineError(f"Oniflow security check failed: {access_message}")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            info = probe_video(args.input)
            target_fps = args.fps if args.fps is not None else info.fps * args.multiplier
            if target_fps <= info.fps:
                raise PipelineError("FPS tujuan harus lebih tinggi daripada FPS sumber.")
            if args.engine == "preview":
                interpolate_preview(args.input, args.output, target_fps)
            else:
                config = load_config(args.config)
                backend = str(args.backend).strip().lower()
                backends = available_backends(config)
                if backend not in backends:
                    supported = ", ".join(backend_label(name) for name in backends)
                    raise PipelineError(f"Backend '{args.backend}' tidak tersedia. Backend aktif: {supported}.")
                interpolate_gmfss(
                    args.input,
                    args.output,
                    target_fps,
                    config,
                    backend,
                    args.mode,
                    args.scale,
                    args.scene_threshold,
                    args.static_threshold,
                    args.temp_dir,
                    args.keep_temp,
                    args.slow_motion_factor,
                    args.uhd_mode,
                    args.throttle_ms,
                    args.motion_profile,
                    args.remove_duplicates,
                    args.upscale,
                )
        elif args.command == "batch":
            root = Path(__file__).resolve().parent
            access_ok, access_message = verify_runtime_access(root, require_manifest=(root / "integrity-manifest.json").is_file())
            if not access_ok:
                raise PipelineError(f"Oniflow security check failed: {access_message}")
            raw_jobs = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
            if not isinstance(raw_jobs, list) or not raw_jobs:
                raise PipelineError("Batch manifest harus berisi list job.")
            jobs: list[tuple[Path, Path, float]] = []
            for raw in raw_jobs:
                if not isinstance(raw, dict):
                    raise PipelineError("Setiap batch job harus berupa object.")
                input_path = existing_file(str(raw["input"]))
                output_path = Path(str(raw["output"]))
                output_path.parent.mkdir(parents=True, exist_ok=True)
                info = probe_video(input_path)
                target_fps = args.fps if args.fps is not None else info.fps * args.multiplier
                if target_fps <= info.fps:
                    raise PipelineError("FPS tujuan harus lebih tinggi daripada FPS sumber.")
                jobs.append((input_path, output_path, target_fps))
            if args.engine == "preview":
                for index, (input_path, output_path, target_fps) in enumerate(jobs, start=1):
                    print(f"VFI_BATCH_ITEM {index} {len(jobs)}", flush=True)
                    interpolate_preview(input_path, output_path, target_fps)
            else:
                config = load_config(args.config)
                backend = str(args.backend).strip().lower()
                backends = available_backends(config)
                if backend not in backends:
                    supported = ", ".join(backend_label(name) for name in backends)
                    raise PipelineError(f"Backend '{args.backend}' tidak tersedia. Backend aktif: {supported}.")
                interpolate_gmfss_batch(
                    jobs,
                    config,
                    backend,
                    args.mode,
                    args.scale,
                    args.scene_threshold,
                    args.static_threshold,
                    args.temp_dir,
                    args.keep_temp,
                    args.slow_motion_factor,
                    args.uhd_mode,
                    args.throttle_ms,
                    args.motion_profile,
                    args.remove_duplicates,
                    args.upscale,
                )
        return 0
    except (PipelineError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {failure_reason(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
