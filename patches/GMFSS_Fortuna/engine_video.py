"""Video reading and writing shared by the engines (inference_video.py and rife_vulkan.py).

Kept free of PyTorch: PCs that only run RIFE Vulkan do not have it installed.
"""
import json
import os
import re
import subprocess
from collections import namedtuple
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = PROJECT_ROOT / "tools"
FFMPEG_EXE = TOOLS_DIR / "ffmpeg.exe"
FFPROBE_EXE = TOOLS_DIR / "ffprobe.exe"
if FFMPEG_EXE.is_file() and FFPROBE_EXE.is_file():
    os.environ["PATH"] = str(TOOLS_DIR) + os.pathsep + os.environ.get("PATH", "")

# The intermediate is re-encoded by Oniflow's mux step, so it must be close to
# lossless: OpenCV's mp4v writer cost about 2.5 VMAF points in the final file.
# Measured at 1080p 8x: HEVC NVENC qp 8 gives final VMAF 97.9 vs 95.5 for mp4v.
INTERMEDIATE_ENCODERS = (
    ["-c:v", "hevc_nvenc", "-preset", "p1", "-rc", "constqp", "-qp", "8"],
    ["-c:v", "hevc_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "8", "-qp_p", "8"],
    ["-c:v", "mpeg4", "-q:v", "1", "-qmin", "1"],  # on the processor; x264 is not in the LGPL FFmpeg
)
_intermediate_encoders = {}  # by picture size


def ffmpeg_command():
    return str(FFMPEG_EXE) if FFMPEG_EXE.is_file() else "ffmpeg"


def ffprobe_command():
    return str(FFPROBE_EXE) if FFPROBE_EXE.is_file() else "ffprobe"


def pick_intermediate_encoder(width, height):
    """First encoder from INTERMEDIATE_ENCODERS that works here at this size, else None."""
    size = f"{width}x{height}"
    if size not in _intermediate_encoders:
        _intermediate_encoders[size] = None
        for encoder in INTERMEDIATE_ENCODERS:
            probe = [ffmpeg_command(), "-v", "error", "-f", "lavfi", "-i", f"color=black:s={size}:d=0.1",
                     *encoder, "-pix_fmt", "yuv420p", "-f", "null", "-"]
            try:
                result = subprocess.run(probe, capture_output=True, timeout=60, text=True, errors="replace")
            except (OSError, subprocess.TimeoutExpired):
                break
            if result.returncode == 0:
                _intermediate_encoders[size] = encoder
                print(f"VFI_NOTICE intermediate encoder: {encoder[1]}", flush=True)
                break
            reason = next((line for line in result.stderr.splitlines() if line.strip()), "no message")
            print(f"VFI_NOTICE {encoder[1]} is not usable here: {reason.strip()[:160]}", flush=True)
    return _intermediate_encoders[size]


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


# FFmpeg's default conversion rounds down, which darkens the picture a little on every pass.
EXACT_COLORS = "flags=bicubic+accurate_rnd+full_chroma_int+full_chroma_inp"
# Matrices the writer can use, by ffprobe name; the others are stored as BT.709.
COLOR_MATRICES = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601", "fcc": "fcc",
                  "smpte240m": "smpte240m", "bt2020nc": "bt2020"}
COLOR_LABELS = {
    "color_primaries": {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "bt2020", "smpte431", "smpte432"},
    "color_transfer": {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "linear", "iec61966-2-1",
                       "bt2020-10", "bt2020-12", "smpte2084", "arib-std-b67"},
}


def ffprobe(path, *options):
    result = subprocess.run([ffprobe_command(), "-v", "error", *options, "-of", "json", str(path)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    return json.loads(result.stdout or "{}")


@lru_cache(maxsize=4)
def video_stream(path):
    """ffprobe's description of the video to read. Cover art also counts as a video stream."""
    streams = ffprobe(path, "-show_streams").get("streams", [])
    return next((stream for stream in streams if stream.get("codec_type") == "video"
                 and not stream.get("disposition", {}).get("attached_pic")), {})


def uneven_length(times, fps):
    """Frames at a constant rate that a video with uneven frame times fills, 0 when they are even.
    times: when each frame is shown, in seconds."""
    if len(times) < 3 or fps <= 0:
        return 0
    times = np.sort(np.asarray(times, dtype=np.float64)) - min(times)
    steps = np.diff(times)
    usual = np.median(steps)
    uneven = np.abs(steps - usual) > max(0.2 * usual, 0.002)  # containers round to milliseconds
    drift = np.abs(times - np.arange(len(times)) / fps)
    length = round(times[-1] * fps) + 1
    if not uneven.any() or drift.max() <= 1.5 / fps or length > 10 * len(times):
        return 0  # ten times longer: broken times, not a video that stands still
    return length


VideoDetails = namedtuple("VideoDetails", "stream width height fps frames uneven")


@lru_cache(maxsize=4)
def video_details(path):
    """What read_video gives for a video: its stream, size as shown, frame rate and frame count."""
    video = video_stream(path)
    if not video:
        raise EngineError(f"There is no video in {path}")
    width, height = int(video["width"]), int(video["height"])
    rotation = next((data["rotation"] for data in video.get("side_data_list", []) if "rotation" in data), 0)
    if round(abs(rotation) / 90) % 2:  # phones store upright videos on their side
        width, height = height, width
    rates = (video.get("avg_frame_rate", "0/0"), video.get("r_frame_rate", "0/0"))
    rate = next((rate for rate in rates if not rate.startswith("0/") and not rate.endswith("/0")), "25/1")
    fps = float(Fraction(rate))
    packets = ffprobe(path, "-select_streams", str(video["index"]), "-show_entries", "packet=pts_time,flags").get("packets", [])
    packets = [packet for packet in packets if "D" not in packet.get("flags", "")]
    times = [float(packet["pts_time"]) for packet in packets if "pts_time" in packet]
    length = uneven_length(times, fps) if len(times) == len(packets) else 0
    return VideoDetails(video["index"], width, height, fps, length or len(packets), bool(length))


def read_video(path, half_size=False):
    """The video's frames as RGB, turned the way players show them and evenly spaced in time."""
    details = video_details(path)
    if half_size:  # Oniflow expects these sizes, see half_size in anime_vfi.py
        details = details._replace(width=details.width // 4 * 2, height=details.height // 4 * 2)
    # The fps filter leaves out a last frame without a length, so it is held a little and cut to size.
    even = f"fps={exact_rate(details.fps)},tpad=stop=2:stop_mode=clone," if details.uneven else ""
    if even:
        print("VFI_NOTICE the video has a variable frame rate; reading it at a constant "
              f"{details.fps:.3f} fps", flush=True)
    process = subprocess.Popen(
        [ffmpeg_command(), "-v", "error", "-nostdin", "-i", str(path), "-map", f"0:{details.stream}",
         "-vf", f"{even}scale={details.width}:{details.height}:{EXACT_COLORS},format=rgb24",
         "-fps_mode", "passthrough", "-enc_time_base", "filter", *(["-frames:v", str(details.frames)] if details.uneven else []), "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE, bufsize=0)
    size = details.width * details.height * 3
    try:
        frames = 0
        while True:
            data = bytearray(size)
            view, filled = memoryview(data), 0
            while filled < size:
                count = process.stdout.readinto(view[filled:])
                if not count:
                    if not frames:
                        raise EngineError(f"No picture of this video can be read, it is damaged: {path}")
                    code = process.wait()
                    if code:  # stopped halfway: the frames so far are not the whole video
                        raise EngineError(f"Reading the video stopped after {frames} of {details.frames} frames "
                                          f"(ffmpeg exit {code}).")
                    return
                filled += count
            frames += 1
            yield np.frombuffer(data, np.uint8).reshape(details.height, details.width, 3)
    finally:
        process.stdout.close()
        process.kill()
        process.wait()


def color_filter(source):
    """Filter that stores RGB frames with the colour matrix and labels of the source video, so
    players show the same colours. FFmpeg reads a video without a label as BT.601; written back
    the same way, and without a label, it also keeps its values."""
    video = video_stream(source)
    space = video.get("color_space", "unknown")
    rgb = video.get("pix_fmt", "").startswith(("gbr", "rgb", "bgr", "argb", "abgr"))
    if rgb or space not in COLOR_MATRICES and space not in ("unknown", "unspecified"):
        space = "bt709"
    labels = {"colorspace": space if space in COLOR_MATRICES else "unknown"}
    for name, option in (("color_primaries", "color_primaries"), ("color_transfer", "color_trc")):
        value = video.get(name)
        labels[option] = value if value in COLOR_LABELS[name] else "unknown"
    return (f"scale=out_color_matrix={COLOR_MATRICES.get(space, 'bt601')}:out_range=tv:{EXACT_COLORS},format=yuv420p,"
            f"setparams=range=tv:" + ":".join(f"{option}={value}" for option, value in labels.items()))


class PipeVideoWriter:
    """cv2.VideoWriter-compatible writer that streams BGR frames into ffmpeg.

    4:2:0 video needs even dimensions, so an odd width or height loses its last
    pixel column or row (as OpenCV's writer did); Oniflow's mux step expects it.
    """

    def __init__(self, path, fps, width, height, encoder, source):
        self.width = width - width % 2
        self.height = height - height % 2
        command = [
            ffmpeg_command(), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{self.width}x{self.height}", "-r", exact_rate(fps),
            "-i", "-", "-an", "-vf", color_filter(source), *encoder, "-pix_fmt", "yuv420p", path,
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


def open_video_writer(path, fps, width, height, fourcc, source):
    """Writer for the engine's result; source is the video whose colours it keeps."""
    encoder = pick_intermediate_encoder(width - width % 2, height - height % 2)
    if encoder is None:
        print("VFI_NOTICE ffmpeg intermediate encoder unavailable; using OpenCV mp4v", flush=True)
        return cv2.VideoWriter(path, fourcc, fps, (width, height))
    return PipeVideoWriter(path, fps, width, height, encoder, source)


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
# A drawing held longer than that is a pause the animator wanted: all its frames are kept.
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

    The first and last frame always stay, so the video keeps its length and timing. Steps are
    never longer than the mode allows, which also bounds the frames made at once per step.
    """
    settings = DUPLICATE_MODES[mode]
    if settings is None:
        yield from enumerate(frames)
        return
    threshold, longest_step = settings
    drawing = None  # signature of the drawing on screen
    repeats = []    # its repeats so far
    pause = False   # it is held too long to be a repeat
    for position, frame in enumerate(frames):
        signature = duplicate_signature(frame)
        if drawing is not None and duplicate_difference(drawing, signature) <= threshold:
            repeats.append((position, frame))
            if pause or len(repeats) >= longest_step:
                yield from repeats
                repeats, pause = [], True
            continue
        yield position, frame
        drawing, repeats, pause = signature, [], False
    if repeats:
        yield repeats[-1]


def output_frame_step(source_fps, output_fps, multi):
    """Distance between output frames, measured in source frames.

    Integer multipliers keep the exact 1/multi steps. Any other target, such
    as 23.976 -> 60 fps, places each output frame at its true time between two
    source frames and interpolates at that point.
    """
    if abs(source_fps * multi - output_fps) <= 0.02:
        return Fraction(1, multi)
    return Fraction(exact_rate(source_fps)) / Fraction(exact_rate(output_fps))
