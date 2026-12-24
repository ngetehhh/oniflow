"""Export RIFE 4.6 (MIT, hzwer) for the After Effects plug-in: python export_model.py <engine folder> <out.onnx>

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


def warp(image, flow):
    flow = flow.float()
    height, width = flow.shape[2], flow.shape[3]
    x = torch.arange(width, device=flow.device).float().view(1, 1, width)
    y = torch.arange(height, device=flow.device).float().view(1, height, 1)
    grid = torch.stack(((x + flow[:, 0]) * 2 / (width - 1) - 1, (y + flow[:, 1]) * 2 / (height - 1) - 1), 3)
    return F.grid_sample(image.float(), grid, mode="bilinear", padding_mode="border", align_corners=True).to(image.dtype)


module.warp = warp


class Between(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.net = module.IFNet()
        state = torch.load(FOLDER + "/flownet.pkl", map_location="cpu", weights_only=True)
        self.net.load_state_dict({k.replace("module.", ""): v for k, v in state.items()}, strict=False)

    def forward(self, first, second, t):
        t = t.to(first.dtype) * torch.ones_like(first[:, :1])
        x = torch.cat((first, second), 1)
        # The network repeats a tensor time over the picture; hand it over already full size.
        flows, _, merged = self.net(x, OneTime(t))
        # How far apart the frames still are once moved to the same moment: large at a scene cut.
        small = lambda image, flow: F.interpolate(warp(image, flow).float(), scale_factor=0.5, mode="bilinear", align_corners=False)
        rest = (small(first, flows[3][:, :2]) - small(second, flows[3][:, 2:4])).abs().mean()
        return merged[3], rest


class OneTime(torch.Tensor):
    @staticmethod
    def __new__(cls, t):
        return t.as_subclass(cls)

    def repeat(self, *_):
        return self.as_subclass(torch.Tensor)


if __name__ == "__main__":
    net = Between().eval().cuda().half()
    a = torch.rand(1, 3, 256, 320, device="cuda").half()
    axes = {n: {2: "height", 3: "width"} for n in ("first", "second", "between")}
    with torch.no_grad():
        torch.onnx.export(net, (a, a.flip(3), torch.full((1, 1, 1, 1), 0.3, device="cuda")), sys.argv[2], opset_version=17,
                          input_names=["first", "second", "time"], output_names=["between", "rest"], dynamic_axes=axes, dynamo=False)
