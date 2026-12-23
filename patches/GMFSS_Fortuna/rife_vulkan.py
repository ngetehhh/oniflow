"""RIFE 4.6 on Vulkan, for graphics cards PyTorch has no build for (AMD, Intel) and any other.

Runs rife-ncnn-vulkan (rife-vulkan folder) and takes the same options as inference_video.py
where they apply. The program works on folders of images, so the video goes through it in
chunks: source frames are written as PNG, and its output is read back and encoded.
"""
import argparse
import copy
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

from engine_video import color_change, drawings, is_scene_cut, open_video_writer, output_frame_step, skvideo

FOLDER = Path(__file__).resolve().parent / "rife-vulkan"
PROGRAM = FOLDER / "rife-ncnn-vulkan.exe"
MODEL = FOLDER / "rife-v4.6"
# Images the program writes per run: enough to hide its start-up time, few enough for the disk.
CHUNK_OUTPUTS = 160
CHUNK_BYTES = 600_000_000  # source frames held in memory at once
# (load:process:save threads, half-resolution motion), lighter on graphics memory each time.
MEMORY_LEVELS = (("4:2:8", False), ("1:1:2", False), ("1:1:2", True))
IMAGE_THREADS = 8  # PNG coding takes longer than the graphics card does
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

parser = argparse.ArgumentParser(description="RIFE 4.6 frame interpolation on Vulkan")
parser.add_argument("--video")
parser.add_argument("--output")
parser.add_argument("--batch-manifest", dest="batch_manifest")
parser.add_argument("--fps", type=float)
parser.add_argument("--multi", type=int, default=2)
parser.add_argument("--scale", type=float, default=1.0, help="0.5 or less estimates motion at half resolution")
parser.add_argument("--scene-threshold", dest="scene_threshold", type=float, default=0.12)
parser.add_argument("--static-threshold", dest="static_threshold", type=float, default=0.002)
parser.add_argument("--remove-duplicates", dest="remove_duplicates", choices=["off", "auto", "strong"], default="off")
parser.add_argument("--throttle-ms", dest="throttle_ms", type=int, default=0)
parser.add_argument("--gpu", default="auto", help="Vulkan device number; auto prefers a graphics card")

memory_level = 0
gpus_shown = False


class EngineError(RuntimeError):
    pass


def frame_difference(first, second):
    return float(np.mean(np.abs(first.astype(np.float32) - second.astype(np.float32))) / 255.0)


def motion_difference(first, second):
    """Mean difference left after moving each frame onto the other, as inference_video.py
    measures with its model's flow; here with OpenCV's on small frames."""
    small = [cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA) for frame in (first, second)]
    gray = [cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) for frame in small]
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
    grid_x, grid_y = np.meshgrid(np.arange(320, dtype=np.float32), np.arange(180, dtype=np.float32))
    total = 0.0
    for a, b in ((0, 1), (1, 0)):
        move = flow.calc(gray[a], gray[b], None)
        moved = cv2.remap(small[b], grid_x + move[..., 0], grid_y + move[..., 1], cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REPLICATE)
        total += frame_difference(moved, small[a])
    return total / 2


def time_grid(step):
    """Images per source frame to ask for. The program only makes evenly spaced ones: a whole
    multiplier fits exactly, any other target takes the nearest of up to 10 per source frame."""
    if step.numerator == 1:
        return step.denominator
    positions = [float(step * index % 1) for index in range(240)]
    for grid in range(math.ceil(1 / step), 10):
        if max(abs(position * grid - round(position * grid)) / grid for position in positions) <= 0.02:
            return grid
    return max(10, math.ceil(1 / step))


def run_program(source, target, count, expected, args, on_image):
    """One run over a folder; raises MemoryError when the graphics card ran out of memory."""
    global gpus_shown
    threads, half_motion = MEMORY_LEVELS[memory_level]
    command = [str(PROGRAM), "-v", "-i", str(source), "-o", str(target), "-n", str(expected), "-m", str(MODEL),
               "-g", args.gpu, "-j", threads, "-f", "%08d.png"]
    if half_motion or args.scale <= 0.5:
        command.append("-u")
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    messages, gpus, out_of_memory = [], [], False
    for line in process.stdout:
        line = line.strip()
        name = re.match(r"\[\d+ (.+?)\]", line)
        if line.endswith(" done"):
            on_image()
        elif name:
            if name[1] not in gpus:
                gpus.append(name[1])
        elif line:
            messages.append(line)
            out_of_memory = out_of_memory or line.startswith(("vkAllocateMemory", "vkCreateBuffer", "vkQueueSubmit"))
    code = process.wait()
    if gpus and not gpus_shown:
        gpus_shown = True
        print(f"VFI_NOTICE Vulkan graphics: {', '.join(gpus)}", flush=True)
    if out_of_memory:
        raise MemoryError
    if code or len(list(target.glob("*.png"))) < expected:
        raise EngineError(f"RIFE Vulkan stopped (exit {code}). {' | '.join(messages[-3:]) or 'It gave no reason.'} "
                          "Update your graphics driver; the card must support Vulkan.")


def interpolate(frames, grid, args, workspace, on_image):
    """Folder with the images between consecutive frames: number i * grid + k + 1 is k / grid
    of the way from frame i to the next."""
    global memory_level
    source, target = workspace / "in", workspace / "out"
    while True:
        for folder in (source, target):
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True)

        def save(index):
            cv2.imwrite(str(source / f"{index + 1:08d}.png"), cv2.cvtColor(frames[index], cv2.COLOR_RGB2BGR),
                        [cv2.IMWRITE_PNG_COMPRESSION, 1])

        with ThreadPoolExecutor(IMAGE_THREADS) as pool:
            list(pool.map(save, range(len(frames))))
        try:
            run_program(source, target, len(frames), len(frames) * grid, args, on_image)
            return target
        except MemoryError:
            if memory_level + 1 == len(MEMORY_LEVELS):
                raise EngineError("There is not enough graphics memory for RIFE Vulkan at this resolution. "
                                  "Use a smaller video, for example 1280x720.") from None
            memory_level += 1
            print("VFI_NOTICE graphics memory is short; retrying RIFE Vulkan in a lighter mode", flush=True)


def process_video(args):
    capture = cv2.VideoCapture(args.video)
    source_fps = capture.get(cv2.CAP_PROP_FPS)
    total_pairs = max(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) - 1, 1)
    capture.release()
    fps = args.fps or source_fps * args.multi
    step = output_frame_step(source_fps, fps, args.multi)
    grid = time_grid(step)
    print(f"{args.video}: {total_pairs + 1} frames, {source_fps} to {fps} fps, RIFE 4.6 Vulkan", flush=True)

    reader = drawings(skvideo.io.vreader(args.video), args.remove_duplicates)
    _, previous = next(reader)
    height, width = previous.shape[:2]
    writer = open_video_writer(args.output, fps, width, height, cv2.VideoWriter_fourcc(*"mp4v"))
    pairs_per_chunk = max(1, min(CHUNK_OUTPUTS // grid, CHUNK_BYTES // previous.nbytes))
    position = Fraction(0)  # time of the next output frame, in source frames
    done_pairs = scene_cuts = removed_duplicates = 0
    finished = False
    workspace = Path(tempfile.mkdtemp(prefix="rife-vulkan-", dir=Path(args.output).resolve().parent))
    try:
        while not finished:
            plan = []  # what to write: a source frame, or (gap, slot, k) for an interpolated image
            # Source frames the program gets, by the distance to the next one: the program spaces
            # its images evenly, so each distance (more than 1 where repeats were removed) is a run.
            runs = {}
            chunk_pairs = 0
            while chunk_pairs < pairs_per_chunk:
                item = next(reader, None)
                if item is None:
                    finished = True
                    break
                frame_position, frame = item
                index = done_pairs + chunk_pairs
                gap = frame_position - index
                times = []
                while position < frame_position:
                    times.append(position - index)
                    position += step
                between = [when for when in times if when]
                if len(between) < len(times):
                    plan.append(previous)
                if between:
                    held = frame_difference(previous, frame) <= args.static_threshold
                    if not held and args.scene_threshold < 1 and is_scene_cut(
                            motion_difference(previous, frame), color_change(previous, frame), args.scene_threshold):
                        held = True  # keep the cut sharp: hold the last frame of the old shot
                        scene_cuts += 1
                    if held:
                        plan.extend([previous] * len(between))
                    else:
                        removed_duplicates += gap - 1
                        frames = runs.setdefault(gap, [])
                        # Frames held in the source are sent once.
                        if not frames or (frames[-1] is not previous
                                          and frame_difference(frames[-1], previous) > args.static_threshold):
                            frames.append(previous)
                        slot = len(frames) - 1
                        frames.append(frame)
                        for when in between:
                            nearest = round(when * grid)
                            plan.append((gap, slot, nearest) if 0 < nearest < grid * gap else (previous if nearest == 0 else frame))
                previous = frame
                chunk_pairs += gap

            images = 0
            expected = sum(len(frames) * grid * gap for gap, frames in runs.items())

            def on_image():
                nonlocal images
                images += 1
                pairs = done_pairs + min(chunk_pairs * images // expected, chunk_pairs - 1)
                if images % grid == 0:
                    print(f"VFI_PROGRESS {pairs} {total_pairs}", flush=True)

            folders = {gap: interpolate(frames, grid * gap, args, workspace / str(gap), on_image)
                       for gap, frames in runs.items()}

            def load(item):
                if not isinstance(item, tuple):
                    return item[:, :, ::-1]
                gap, slot, k = item
                image = cv2.imread(str(folders[gap] / f"{slot * grid * gap + k + 1:08d}.png"), cv2.IMREAD_COLOR)
                if image is None:
                    raise EngineError("RIFE Vulkan wrote an unreadable image. Check the free space on the temp drive.")
                return image

            with ThreadPoolExecutor(IMAGE_THREADS) as pool:
                for start in range(0, len(plan), IMAGE_THREADS):
                    for image in pool.map(load, plan[start:start + IMAGE_THREADS]):
                        writer.write(image)
            done_pairs += chunk_pairs
            if chunk_pairs:
                print(f"VFI_PROGRESS {done_pairs} {total_pairs}", flush=True)
                time.sleep(args.throttle_ms * chunk_pairs / 1000)
        if position == done_pairs:
            writer.write(previous[:, :, ::-1])  # the last real frame
    finally:
        writer.release()
        shutil.rmtree(workspace, ignore_errors=True)
    if scene_cuts:
        print(f"VFI_NOTICE scene cuts kept sharp: {scene_cuts}", flush=True)
    if removed_duplicates:
        print(f"VFI_NOTICE repeated frames replaced with motion: {removed_duplicates}", flush=True)


def main():
    args = parser.parse_args()
    if not args.batch_manifest:
        process_video(args)
        return
    jobs = json.loads(Path(args.batch_manifest).read_text(encoding="utf-8"))
    for number, job in enumerate(jobs, 1):
        print(f"VFI_BATCH_ITEM {number} {len(jobs)}", flush=True)
        job_args = copy.copy(args)
        for key, value in job.items():
            setattr(job_args, key, value)
        process_video(job_args)


if __name__ == "__main__":
    try:
        main()
    except EngineError as exc:
        print(f"ERROR: {exc}", flush=True)
        sys.exit(3)
