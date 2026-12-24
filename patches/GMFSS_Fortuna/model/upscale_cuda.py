"""Real-ESRGAN's anime video model in PyTorch, for NVIDIA cards.

It reads the weights of the Vulkan program, so the picture is the same, but the frames stay in
memory instead of going through image files. upscale_vulkan.py uses that program for everything else.
"""
import queue
import threading

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from model.tensorrt_fusion import accelerate

HALF_FLAG = 0x01306B47  # ncnn's mark for weights stored as 16-bit floats
MAX_DIFFERENCE = 0.002  # of 16-bit against 32-bit; some GTX 16 cards return broken pictures in 16-bit
BORDER = 10  # the Vulkan program mirrors this many pixels around the picture
WAITING = 3  # frames that may wait on each side of the graphics card
SAMPLE = 256  # size of the piece of the first frame that 16-bit is checked on


def pick_card():
    """Use the NVIDIA card with the most memory; False without one."""
    if not torch.version.cuda or not torch.cuda.is_available():
        return False
    torch.cuda.set_device(max(range(torch.cuda.device_count()),
                              key=lambda index: torch.cuda.get_device_properties(index).total_memory))
    return True


def load_layers(folder, name):
    """The layers of an ncnn model that is one row of convolutions, up to its pixel shuffle."""
    data = (folder / f"{name}.bin").read_bytes()
    position, layers = 0, []

    def read(count, kind=np.float32):
        nonlocal position
        values = np.frombuffer(data, kind, count, position)
        position += -(-values.nbytes // 4) * 4  # every block ends on 4 bytes
        return torch.from_numpy(values.astype(np.float32))

    channels = 3
    for line in (folder / f"{name}.param").read_text().splitlines()[2:]:
        kind, _, inputs, outputs, *rest = line.split()
        options = dict(part.split("=") for part in rest[int(inputs) + int(outputs):])
        if kind == "Convolution":
            width, size = int(options["0"]), int(options["1"])
            flag = int(np.frombuffer(data, np.uint32, 1, position)[0])
            position += 4
            if flag not in (0, HALF_FLAG):
                raise ValueError(f"unknown weight format {flag:#x}")
            weight = read(int(options["6"]), np.float16 if flag else np.float32)
            layer = nn.Conv2d(channels, width, size, padding=int(options["4"]))
            layer.weight.data = weight.reshape(layer.weight.shape)
            layer.bias.data = read(width)
            channels = width
        elif kind == "PReLU":
            layer = nn.PReLU(channels)
            layer.weight.data = read(channels)
        elif kind == "PixelShuffle":
            layer = nn.PixelShuffle(int(options["0"]))
        else:
            continue
        layers.append(layer)
    if position != len(data):
        raise ValueError("the model file does not match its description")
    return nn.Sequential(*layers)


class Network(nn.Module):
    """The model's layers in a module of its own, the part that TensorRT can take over."""

    def __init__(self, folder, name):
        super().__init__()
        self.layers = load_layers(folder, name)

    def forward(self, frame):
        return self.layers(frame)


def enlarge(network, frame, factor):
    """The model as the Vulkan program runs it; frame is 0-1."""
    frame = F.pad(frame, (BORDER,) * 4, mode="reflect").contiguous(memory_format=torch.channels_last)
    result = network(frame) + F.interpolate(frame, scale_factor=4, mode="nearest")
    if factor != 4:
        result = F.interpolate(result, scale_factor=factor / 4, mode="bicubic", align_corners=False)
    border = BORDER * factor
    return result[..., border:-border, border:-border].float()


def area_weights(size, blocks, device):
    """Matrix that averages size pixels to blocks, as OpenCV's INTER_AREA does."""
    edges = torch.arange(blocks + 1, dtype=torch.float64) * size / blocks
    pixels = torch.arange(size, dtype=torch.float64)
    overlap = torch.minimum(edges[1:, None], pixels + 1) - torch.maximum(edges[:-1, None], pixels)
    return (overlap.clamp(min=0) * blocks / size).float().to(device)


class ColorMatch:
    """upscale_vulkan.match_colors on the graphics card."""

    def __init__(self, height, width, factor, device):
        self.size, self.factor = (height, width), factor
        self.rows = area_weights(height, max(1, height // 16), device)
        self.columns = area_weights(width, max(1, width // 16), device).T

    def __call__(self, image, original):
        """Both 0-255 as whole numbers in floats."""
        smaller = F.avg_pool2d(image, self.factor)
        smaller = (smaller + 0.5).floor() if self.factor == 2 else smaller.round()  # as OpenCV does
        difference = self.rows @ (original - smaller).float() @ self.columns
        difference = F.interpolate(difference, self.size, mode="bilinear", align_corners=False).round()
        difference = F.interpolate(difference, scale_factor=self.factor, mode="bilinear", align_corners=False).round()
        return (image + difference).clamp(0, 255)


class Enlarger:
    """Turns an RGB frame (NumPy) into the enlarged BGR frame, still on the graphics card."""

    def __init__(self, folder, name, factor, height, width):
        self.device, self.factor = torch.device("cuda"), factor
        self.network = Network(folder, name).to(self.device, memory_format=torch.channels_last).eval()
        self.colors = ColorMatch(height, width, factor, self.device)
        self.kind = None

    def _pick_kind(self, frame):
        sample = frame[..., :SAMPLE, :SAMPLE]
        exact = enlarge(self.network, sample, self.factor)
        self.network.half()
        difference = float((enlarge(self.network, sample.half(), self.factor) - exact).abs().mean())
        self.kind = torch.half if difference <= MAX_DIFFERENCE else torch.float32
        self.network.to(self.kind)
        if self.kind == torch.half:
            accelerate(self, "network")

    @torch.inference_mode()
    def __call__(self, frame):
        original = torch.from_numpy(frame).to(self.device).permute(2, 0, 1)[None].float()
        if self.kind is None:
            self._pick_kind(original / 255)
        image = enlarge(self.network, (original / 255).to(self.kind), self.factor).mul(255).round().clamp(0, 255)
        return self.colors(image, original)[0].flip(0).permute(1, 2, 0).byte().contiguous()


def enlarge_video(frames, write, folder, name, factor, height, width, on_frame):
    """Enlarge RGB frames and pass each to write as a BGR array.

    Reading, the graphics card and writing work at the same time. Raises what any of them raised.
    """
    incoming, outgoing, free = queue.Queue(WAITING), queue.Queue(), queue.Queue()
    stop, errors = threading.Event(), []

    def read():
        try:
            for frame in frames:
                while not stop.is_set():
                    try:
                        incoming.put(frame, timeout=0.2)
                        break
                    except queue.Full:
                        pass
                if stop.is_set():
                    return
        except Exception as exc:
            errors.append(exc)
        finally:
            while not stop.is_set():
                try:
                    incoming.put(None, timeout=0.2)
                    break
                except queue.Full:
                    pass

    def save():
        while (item := outgoing.get()) is not None:
            buffer, copied = item
            try:
                if not errors:
                    copied.synchronize()
                    write(buffer.numpy())
                    on_frame()
            except Exception as exc:
                errors.append(exc)
            free.put(buffer)  # also after an error, so that nobody waits for it

    reader, writer = threading.Thread(target=read, daemon=True), threading.Thread(target=save, daemon=True)
    try:
        enlarger = Enlarger(folder, name, factor, height, width)
        for _ in range(WAITING):
            free.put(torch.empty((height * factor, width * factor, 3), dtype=torch.uint8, pin_memory=True))
        reader.start()
        writer.start()
        while (frame := incoming.get()) is not None and not errors:
            image = enlarger(frame)
            buffer = free.get()
            buffer.copy_(image, non_blocking=True)
            copied = torch.cuda.Event()
            copied.record()
            outgoing.put((buffer, copied))
    finally:
        stop.set()
        if writer.is_alive():
            outgoing.put(None)
            writer.join()
        if reader.is_alive():
            reader.join(5)
        enlarger = image = None
        torch.cuda.empty_cache()  # after a failure the Vulkan program needs the memory
    if errors:
        raise errors[0]
