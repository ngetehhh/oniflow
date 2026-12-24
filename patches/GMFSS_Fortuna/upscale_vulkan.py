"""Enlarge a video 2x or 4x with Real-ESRGAN's anime video model, on any Vulkan graphics card.

NVIDIA cards run the model in PyTorch (model/upscale_cuda.py), which is much faster. All others,
and videos that fail there, use realesrgan-ncnn-vulkan (upscale-vulkan folder), which works on
folders of images, so the video goes through it in chunks as in rife_vulkan.py. This
file must work without PyTorch: PCs that only run RIFE Vulkan do not have it installed.
"""
import argparse
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path

import cv2
import numpy as np

from engine_video import EngineError, open_video_writer, read_video, run_image_program

FOLDER = Path(__file__).resolve().parent / "upscale-vulkan"
PROGRAM = FOLDER / "realesrgan-ncnn-vulkan.exe"
MODEL = "realesr-animevideov3"
CHUNK_BYTES = 3_000_000_000  # enlarged frames per run, uncompressed; they wait on disk, not in memory
# (tile size, load:process:save threads), lighter on graphics memory each time; 0 picks a size.
MEMORY_LEVELS = (("0", "4:2:8"), ("200", "1:1:2"), ("100", "1:1:2"))
IMAGE_THREADS = 8

parser = argparse.ArgumentParser(description="Real-ESRGAN anime video upscaling on Vulkan")
parser.add_argument("--video", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--factor", type=int, choices=[2, 4], default=2)
parser.add_argument("--gpu", default="auto")

memory_level = 0


def enlarge(source, target, count, args, on_image):
    """Enlarge every image in source, with lighter settings when graphics memory runs out."""
    global memory_level
    while True:
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        tile, threads = MEMORY_LEVELS[memory_level]
        command = [str(PROGRAM), "-v", "-i", str(source), "-o", str(target), "-s", str(args.factor),
                   "-m", str(FOLDER / "models"), "-n", MODEL, "-g", args.gpu, "-t", tile, "-j", threads, "-f", "png"]
        try:
            code, messages = run_image_program(command, on_image)
        except MemoryError:
            if memory_level + 1 == len(MEMORY_LEVELS):
                raise EngineError("There is not enough graphics memory to upscale this video. "
                                  "Turn Upscale off or use a smaller video.") from None
            memory_level += 1
            print("VFI_NOTICE graphics memory is short; retrying the upscale in a lighter mode", flush=True)
            continue
        if code or len(list(target.glob("*.png"))) < count:
            raise EngineError(f"The upscaler stopped (exit {code}). {' | '.join(messages[-3:]) or 'It gave no reason.'} "
                              "Update your graphics driver; the card must support Vulkan.")
        return


def match_colors(image, original):
    """The enlarged image with the colours of the original. The model brightens the picture by up
    to 4 of 255 levels; only the smooth difference between the two is taken back, no detail."""
    height, width = original.shape[:2]
    blocks = (max(1, width // 16), max(1, height // 16))
    smaller = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
    difference = cv2.resize(cv2.subtract(original, smaller, dtype=cv2.CV_32F), blocks, interpolation=cv2.INTER_AREA)
    # Rounded at the original's size: at 8K the full-size difference as floats takes 400 MB.
    difference = np.rint(cv2.resize(difference, (width, height))).astype(np.int16)
    difference = cv2.resize(difference, (image.shape[1], image.shape[0]))
    return cv2.add(image, difference, dtype=cv2.CV_8U)


def process_with_cuda(args, fps, total, width, height):
    """The whole video through PyTorch on an NVIDIA card. False when that is not possible or fails,
    which can leave an incomplete video behind."""
    try:
        from model.upscale_cuda import enlarge_video, pick_card
    except (ImportError, OSError):
        return False
    done = 0

    def on_frame():
        nonlocal done
        done += 1
        if done % 4 == 0 or done == total:
            print(f"VFI_UPSCALE {min(done, total)} {total}", flush=True)

    try:
        if not pick_card():
            return False
        writer = open_video_writer(args.output, fps, width, height, cv2.VideoWriter_fourcc(*"mp4v"), args.video)
        try:
            enlarge_video(read_video(args.video), writer.write, FOLDER / "models", f"{MODEL}-x{args.factor}",
                          args.factor, height // args.factor, width // args.factor, on_frame)
        finally:
            writer.release()
        return True
    except Exception as exc:
        reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        print(f"VFI_NOTICE upscaling with the slower Vulkan program instead: {reason}", flush=True)
        return False


def process_video(args):
    capture = cv2.VideoCapture(args.video)
    fps = capture.get(cv2.CAP_PROP_FPS)
    total = max(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), 1)
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)) * args.factor
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)) * args.factor
    capture.release()
    print(f"{args.video}: {total} frames, upscaling {args.factor}x to {width}x{height}", flush=True)
    if args.gpu == "auto" and process_with_cuda(args, fps, total, width, height):
        return
    chunk = max(IMAGE_THREADS, CHUNK_BYTES // (width * height * 3))
    reader = iter(read_video(args.video))
    writer = open_video_writer(args.output, fps, width, height, cv2.VideoWriter_fourcc(*"mp4v"), args.video)
    workspace = Path(tempfile.mkdtemp(prefix="upscale-", dir=Path(args.output).resolve().parent))
    source, target = workspace / "in", workspace / "out"
    done = 0

    def finished(name):
        image, original = cv2.imread(str(target / name)), cv2.imread(str(source / name))
        if image is None or original is None:
            raise EngineError("The upscaler wrote an unreadable image. Check the free space on the temp drive.")
        return match_colors(image, original)

    try:
        with ThreadPoolExecutor(IMAGE_THREADS) as pool:
            while True:
                shutil.rmtree(source, ignore_errors=True)
                source.mkdir()
                count = 0
                while count < chunk:
                    frames = list(islice(reader, min(IMAGE_THREADS, chunk - count)))
                    if not frames:
                        break
                    list(pool.map(lambda item: cv2.imwrite(
                        str(source / f"{item[0]:08d}.png"), cv2.cvtColor(item[1], cv2.COLOR_RGB2BGR),
                        [cv2.IMWRITE_PNG_COMPRESSION, 1]), enumerate(frames, count)))
                    count += len(frames)
                if not count:
                    break
                images = 0

                def on_image():
                    nonlocal images
                    images += 1
                    if images % 4 == 0:
                        print(f"VFI_UPSCALE {min(done + images, total)} {total}", flush=True)

                enlarge(source, target, count, args, on_image)
                for start in range(0, count, IMAGE_THREADS):
                    names = [f"{index:08d}.png" for index in range(start, min(start + IMAGE_THREADS, count))]
                    for image in pool.map(finished, names):
                        writer.write(image)
                done += count
                print(f"VFI_UPSCALE {min(done, total)} {total}", flush=True)
    finally:
        writer.release()
        shutil.rmtree(workspace, ignore_errors=True)


if __name__ == "__main__":
    try:
        process_video(parser.parse_args())
    except EngineError as exc:
        print(f"ERROR: {exc}", flush=True)
        sys.exit(3)
