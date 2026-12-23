"""Video reading and writing shared by the engines (inference_video.py and rife_vulkan.py).

Kept free of PyTorch: PCs that only run RIFE Vulkan do not have it installed.
"""
import os
import re
import subprocess
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

# scikit-video still references aliases removed from modern NumPy.
np.float = float
np.int = int

import skvideo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = PROJECT_ROOT / "tools"
FFMPEG_EXE = TOOLS_DIR / "ffmpeg.exe"
FFPROBE_EXE = TOOLS_DIR / "ffprobe.exe"
if FFMPEG_EXE.is_file() and FFPROBE_EXE.is_file():
    os.environ["PATH"] = str(TOOLS_DIR) + os.pathsep + os.environ.get("PATH", "")
    skvideo.setFFmpegPath(str(TOOLS_DIR))

import skvideo.io

# The intermediate is re-encoded by Oniflow's mux step, so it must be close to
# lossless: OpenCV's mp4v writer cost about 2.5 VMAF points in the final file.
# Measured at 1080p 8x: HEVC NVENC qp 8 gives final VMAF 97.9 vs 95.5 for mp4v.
INTERMEDIATE_ENCODERS = (
    ["-c:v", "hevc_nvenc", "-preset", "p1", "-rc", "constqp", "-qp", "8"],
    ["-c:v", "hevc_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "8", "-qp_p", "8"],
    ["-c:v", "mpeg4", "-q:v", "1", "-qmin", "1"],  # on the processor; x264 is not in the LGPL FFmpeg
)
_intermediate_encoder = None


def ffmpeg_command():
    return str(FFMPEG_EXE) if FFMPEG_EXE.is_file() else "ffmpeg"


def pick_intermediate_encoder():
    """First encoder from INTERMEDIATE_ENCODERS that works here, else None."""
    global _intermediate_encoder
    if _intermediate_encoder is None:
        _intermediate_encoder = []
        for encoder in INTERMEDIATE_ENCODERS:
            probe = [ffmpeg_command(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=1280x720:d=0.1",
                     *encoder, "-pix_fmt", "yuv420p", "-f", "null", "-"]
            try:
                result = subprocess.run(probe, capture_output=True, timeout=60, text=True, errors="replace")
            except (OSError, subprocess.TimeoutExpired):
                break
            if result.returncode == 0:
                _intermediate_encoder = encoder
                print(f"VFI_NOTICE intermediate encoder: {encoder[1]}", flush=True)
                break
            reason = next((line for line in result.stderr.splitlines() if line.strip()), "no message")
            print(f"VFI_NOTICE {encoder[1]} is not usable here: {reason.strip()[:160]}", flush=True)
    return _intermediate_encoder or None


def exact_rate(fps):
    """ffmpeg rate for fps: exact NTSC fraction (e.g. 192000/1001) when fps is one.

    --fps arrives rounded to 6 decimals; passing that on made ffmpeg store an
    approximation (871001/4541 instead of 192000/1001), and editors such as
    After Effects then showed the previous frame and never the last one.
    """
    for denominator in (1, 1001):
        numerator = round(fps * denominator)
        if abs(numerator / denominator - fps) < 1e-4:
            return f"{numerator}/{denominator}"
    rate = Fraction(fps).limit_denominator(1000000)
    return f"{rate.numerator}/{rate.denominator}"


class PipeVideoWriter:
    """cv2.VideoWriter-compatible writer that streams BGR frames into ffmpeg.

    4:2:0 video needs even dimensions, so an odd width or height loses its last
    pixel column or row (as OpenCV's writer did); Oniflow's mux step expects it.
    """

    def __init__(self, path, fps, width, height, encoder):
        self.width = width - width % 2
        self.height = height - height % 2
        command = [
            ffmpeg_command(), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{self.width}x{self.height}", "-r", exact_rate(fps),
            "-i", "-", "-an", *encoder, "-pix_fmt", "yuv420p", path,
        ]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE)

    def write(self, frame):
        self.process.stdin.write(np.ascontiguousarray(frame[:self.height, :self.width]).tobytes())

    def release(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        if self.process.wait() != 0:
            raise RuntimeError(f"ffmpeg failed to write the intermediate video (exit {self.process.returncode})")


def open_video_writer(path, fps, width, height, fourcc):
    encoder = pick_intermediate_encoder()
    if encoder is None:
        print("VFI_NOTICE ffmpeg intermediate encoder unavailable; using OpenCV mp4v", flush=True)
        return cv2.VideoWriter(path, fourcc, fps, (width, height))
    return PipeVideoWriter(path, fps, width, height, encoder)


class EngineError(RuntimeError):
    """A failure the engine can explain to the user."""


_gpus_shown = False


def run_image_program(command, on_image):
    """Run a ncnn-vulkan program (RIFE, Real-ESRGAN) on a folder of images: (exit code, messages).
    Raises MemoryError when the graphics card ran out of memory."""
    global _gpus_shown
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    messages, gpus, out_of_memory = [], [], False
    for line in process.stdout:
        line = line.strip()
        name = re.match(r"\[\d+ (.+?)\]", line)
        if line.endswith(" done"):
            on_image()
        elif name:
            if name[1] not in gpus:
                gpus.append(name[1])
        elif line and not re.fullmatch(r"[\d.,]+%", line):
            messages.append(line)
            out_of_memory = out_of_memory or line.startswith(("vkAllocateMemory", "vkCreateBuffer", "vkQueueSubmit"))
    code = process.wait()
    if gpus and not _gpus_shown:
        _gpus_shown = True
        print(f"VFI_NOTICE Vulkan graphics: {', '.join(gpus)}", flush=True)
    if out_of_memory:
        raise MemoryError
    return code, messages


# A cut also changes the colours on screen; fast motion in the same shot mostly does not.
SCENE_COLOR_CHANGE = 0.4

def color_change(previous_frame, next_frame):
    """Share of the colour distribution that differs: 0 = same colours, 1 = none in common."""
    def histogram(frame):
        small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA).astype(np.int32) // 32
        bins = small[..., 0] * 64 + small[..., 1] * 8 + small[..., 2]
        return np.bincount(bins.ravel(), minlength=512) / bins.size
    return 0.5 * float(np.abs(histogram(previous_frame) - histogram(next_frame)).sum())


def is_scene_cut(motion_difference, color_difference, threshold):
    return motion_difference >= threshold or (
        motion_difference >= 0.75 * threshold and color_difference >= SCENE_COLOR_CHANGE
    )


# Anime is often drawn on twos or threes: every drawing stays for 2-3 frames. Removing the
# repeats lets the motion run evenly from one drawing to the next.
# mode: (largest difference between repeats, most frames from one drawing to the next).
# A drawing held longer than that is a pause the animator wanted, and stays one.
DUPLICATE_MODES = {"off": None, "auto": (0.012, 4), "strong": (0.024, 6)}


def duplicate_signature(frame):
    """Small copy of the frame to compare; averaging hides compression noise."""
    return cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA).astype(np.int16)


def duplicate_difference(first, second):
    """Largest mean difference of any 10x10 tile (1/576 of the picture), 0-1. The mean over
    the whole picture would miss a small movement such as a mouth or an eye."""
    tiles = np.abs(first - second).reshape(18, 10, 32, 10, 3).mean(axis=(1, 3, 4))
    return float(tiles.max()) / 255.0


def drawings(frames, mode="off"):
    """Yield (position, frame) for each frame to interpolate between, without the repeats.

    The first and last frame always stay, so the video keeps its length and timing.
    """
    settings = DUPLICATE_MODES[mode]
    if settings is None:
        yield from enumerate(frames)
        return
    threshold, longest_step = settings
    drawing = None  # signature of the drawing on screen
    start = 0       # position of the last frame handed out
    repeat = None   # latest repeat of it
    for position, frame in enumerate(frames):
        signature = duplicate_signature(frame)
        if drawing is not None and duplicate_difference(drawing, signature) <= threshold:
            repeat = (position, frame)
            continue
        if repeat is not None and position - start > longest_step:
            yield repeat
        yield position, frame
        drawing, start, repeat = signature, position, None
    if repeat is not None:
        yield repeat


def output_frame_step(source_fps, output_fps, multi):
    """Distance between output frames, measured in source frames.

    Integer multipliers keep the exact 1/multi steps. Any other target, such
    as 23.976 -> 60 fps, places each output frame at its true time between two
    source frames and interpolates at that point.
    """
    if abs(source_fps * multi - output_fps) <= 0.02:
        return Fraction(1, multi)
    return Fraction(exact_rate(source_fps)) / Fraction(exact_rate(output_fps))
