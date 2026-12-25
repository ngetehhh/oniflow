"""Export RIFE 4.6 (MIT, hzwer) for the After Effects plug-in: python export_model.py <engine folder> <out folder>
Writes between.onnx and between-blur.onnx, which also adds motion blur along the same movement.

Half precision inside; the sampling positions stay in full precision, because half precision
would round them to about half a pixel. Input and output: 1x3xHxW, H and W multiples of 32.
"""
import sys

import torch
import torch.nn.functional as F

sys.path.insert(0, sys.argv[1])
from model.RIFE_infer import _load_architecture

FOLDER = sys.argv[1] + "/train_log_rife46"
module = _load_architecture(FOLDER)


def sample(image, grid):
    return F.grid_sample(image.float(), grid, mode="bilinear", padding_mode="border", align_corners=True)


def warp(image, flow):
    flow = flow.float()
    height, width = flow.shape[2], flow.shape[3]
    x = torch.arange(width, device=flow.device).float().view(1, 1, width)
    y = torch.arange(height, device=flow.device).float().view(1, height, 1)
    grid = torch.stack(((x + flow[:, 0]) * 2 / (width - 1) - 1, (y + flow[:, 1]) * 2 / (height - 1) - 1), 3)
    return sample(image, grid).to(image.dtype)


def along(motion):
    """Where a picture is sampled at rest, and what to add to that for the whole of `motion`."""
    height, width = motion.shape[2:]
    x = torch.arange(width, device=motion.device).float().view(1, 1, width) * 2 / (width - 1) - 1
    y = torch.arange(height, device=motion.device).float().view(1, height, 1) * 2 / (height - 1) - 1
    step = torch.stack((motion[:, 0] * 2 / (width - 1), motion[:, 1] * 2 / (height - 1)), 3)
    return torch.stack((x + 0 * motion[:, 0], y + 0 * motion[:, 1]), 3), step


def half(image):
    return F.avg_pool2d(image, 2)


module.warp = warp


def length(motion):
    return (motion.pow(2).sum(1, keepdim=True) + 1e-6).sqrt()


def strongest(motion):
    """The largest movement near each place, so that a blur can also reach past the edge of what moves."""
    height, width = motion.shape[2:]
    for size, step in ((16, 16), (5, 1)):
        up = F.max_pool2d(motion, size, step, size // 2 if step == 1 else 0)
        down = -F.max_pool2d(-motion, size, step, size // 2 if step == 1 else 0)
        motion = torch.where(up > -down, up, down)
    return F.interpolate(motion, size=(height, width), mode="bilinear", align_corners=False)


def motion_blur(picture, motion):
    """Smear the picture along `motion`, the way it moves in pixels while the shutter is open."""
    motion = motion * (LONGEST_BLUR / length(motion)).clamp(max=1)
    # What moves is smeared along its own movement: first the small gaps, then the whole way.
    rest, step = along(motion)
    smeared = picture
    for count, reach in ((4, 1 / 8), (8, 1)):
        smeared = sum(sample(smeared, rest + step * (((i + 0.5) / count - 0.5) * reach)) for i in range(count)) / count
    own = length(motion)
    # Below half a pixel there is nothing to see; the picture stays exactly as it was.
    smeared = picture + (smeared - picture) * (own * 2 - 1).clamp(0, 1)
    # Next to it, what moves passes over what stands still. That part is a blur in any case,
    # so half the size is enough.
    near = strongest(motion)[:, :, ::2, ::2]
    reach, slow = length(near), half(own)
    layers = torch.cat((half(smeared), slow), 1)
    rest, step = along(near / 2)
    passing = 0
    for i in range(SAMPLES):
        at = (i + 0.5) / SAMPLES - 0.5
        there = sample(layers, rest + step * at)
        color, speed = there[:, :3], there[:, 3:]
        arrives = (speed / 2 - reach * abs(at) + 0.5).clamp(0, 1) * ((speed - slow - 1) / 3).clamp(0, 1)
        passing = passing + torch.cat((color * arrives, arrives), 1) / SAMPLES
    passing = F.interpolate(passing, scale_factor=2, mode="bilinear", align_corners=False)
    return smeared * (1 - passing[:, 3:]) + passing[:, :3]


DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
LONGEST_BLUR = 160
SAMPLES = 12


class Between(torch.nn.Module):
    def __init__(self, blur):
        super().__init__()
        self.blur = blur
        self.net = module.IFNet()
        state = torch.load(FOLDER + "/flownet.pkl", map_location="cpu", weights_only=True)
        self.net.load_state_dict({k.replace("module.", ""): v for k, v in state.items()}, strict=False)

    def forward(self, first, second, t, shutter=None, middle=None, shift=None, ready=None):
        t = t.to(first.dtype) * torch.ones_like(first[:, :1])
        x = torch.cat((first, second), 1)
        # The network repeats a tensor time over the picture; hand it over already full size.
        flows, mask, _ = self.net(x, OneTime(t))
        # The network's own positions are uneven in time: with 1 pixel between the frames it went
        # from 0.20 at t = 0.4 to 0.68 at t = 0.5, which shows as small jumps in slow motion.
        # So only its movement from frame to frame counts, cut at exactly this time.
        t = t.float()
        motion = flows[3][:, 2:4].float() - flows[3][:, :2].float()
        first, second = warp(first, -t * motion), warp(second, (1 - t) * motion)
        # Its choice between the two frames matters where something gets covered. Below 1 to 3 pixels
        # there is nothing to choose, and mixing by time keeps the position exact.
        large = ((motion.pow(2).sum(1, keepdim=True) + 1e-6).sqrt() * 0.5 - 0.5).clamp(0, 1)
        share = mask.float() * large + (1 - t) * (1 - large)
        between = first.float() * share + second.float() * (1 - share)
        if self.blur:
            # While many clip frames pass, the movement comes from frames far apart (between two
            # neighbours it is too small to measure) and the picture from the clip frame `middle`.
            between = torch.where(ready > 0.5, warp(middle, motion * shift.float()).float(), between)
            between = motion_blur(between, motion * shutter.float())
        # The share of their lines the frames still disagree on once moved to the same moment. Within
        # a shot up to 0.43 (huge action), from one shot to another 0.45 to 0.8, also when both have
        # the same colours, where the plain difference is no larger than in fast action. Always
        # measured at one size, so the preview cuts where the render does.
        def lines(image):
            gray = image.float().mean(1, keepdim=True)
            gray = F.avg_pool2d(F.interpolate(gray, size=(720, 1280), mode="bilinear", align_corners=False), 4)
            return gray - F.avg_pool2d(gray, 9, 1, 4)
        a, b = lines(first), lines(second)
        return between.half(), (a - b).abs().mean() / ((a.abs() + b.abs()).mean() + 1e-4)


class OneTime(torch.Tensor):
    @staticmethod
    def __new__(cls, t):
        return t.as_subclass(cls)

    def repeat(self, *_):
        return self.as_subclass(torch.Tensor)


if __name__ == "__main__":
    a = torch.rand(1, 3, 256, 320, device=DEVICE).half()
    axes = {n: {2: "height", 3: "width"} for n in ("first", "second", "middle", "between")}
    one = lambda value: torch.full((1, 1, 1, 1), value, device=DEVICE)
    for name, blur in (("between.onnx", False), ("between-blur.onnx", True)):
        net = Between(blur).eval().to(DEVICE).half()
        with torch.no_grad():
            torch.onnx.export(net, (a, a.flip(3), one(0.3)) + ((one(0.5), a, one(0.1), one(1.0)) if blur else ()), f"{sys.argv[2]}/{name}",
                              opset_version=17, input_names=["first", "second", "time"] + ["shutter", "middle", "shift", "ready"] * blur,
                              output_names=["between", "rest"],
                              dynamic_axes={n: a for n, a in axes.items() if blur or n != "middle"}, dynamo=False)
