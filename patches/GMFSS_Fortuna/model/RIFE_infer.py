"""RIFE (Practical-RIFE, MIT license) behind the same interface as the GMFSS models.

The model folder holds the version's own IFNet_HDv3.py and flownet.pkl, so RIFE 4.6
and RIFE 4.25 can sit side by side (train_log_rife46, train_log_rife425).
"""
import importlib.util
import os

import torch
import torch.nn.functional as F

from model.warplayer import warp

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")


def _load_architecture(folder):
    path = os.path.join(folder, "IFNet_HDv3.py")
    name = "rife_ifnet_" + os.path.basename(os.path.normpath(folder))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Model:
    def __init__(self):
        self.flownet = None
        self.blocks = 4
        self.version = 0

    def load_model(self, path, rank=0):
        module = _load_architecture(path)
        self.flownet = module.IFNet()
        # weights_only: the checkpoint holds tensors, never code.
        state = torch.load(os.path.join(path, "flownet.pkl"), map_location="cpu", weights_only=True)
        state = {key.replace("module.", ""): value for key, value in state.items()}
        missing, _ = self.flownet.load_state_dict(state, strict=False)
        # The training-only teacher and timing blocks are not shipped in the inference checkpoints.
        missing = [key for key in missing if not key.startswith(("teacher", "caltime"))]
        if missing:
            raise RuntimeError("RIFE model in {} is missing weights: {}".format(path, ", ".join(missing[:5])))
        # RIFE 4.21 and later run one more flow block (scales 16-8-4-2-1 instead of 8-4-2-1).
        self.blocks = sum(1 for name, _ in self.flownet.named_children() if name.startswith("block"))

    def eval(self):
        self.flownet.eval()

    def device(self):
        self.flownet.to(device)

    def _scale_list(self, scale):
        return [2 ** (self.blocks - 1 - index) / scale for index in range(self.blocks)]

    def _run(self, I0, I1, timestep, scale):
        flows, _, merged = self.flownet(torch.cat((I0, I1), 1), timestep, self._scale_list(scale))
        return merged[-1], flows[-1]

    def reuse(self, I0, I1, scale):
        # RIFE has no flow to share between timesteps, so "reuse" keeps the middle frame
        # (2x jobs need nothing else) and its flow for the scene-cut check.
        middle, flow = self._run(I0, I1, 0.5, scale)
        return {"scale": scale, "middle": middle, "flow": flow}

    def motion_difference(self, I0, I1, reuse_things):
        """The GMFSS path's measure, adapted: how far apart the two frames still are after
        each is moved to the middle with RIFE's flow. Fast motion mostly cancels out; two
        different shots cannot be moved onto each other and stay far apart.
        """
        flow = reuse_things["flow"].float()
        from0 = warp(I0.float(), flow[:, :2])
        from1 = warp(I1.float(), flow[:, 2:4])
        small = lambda x: F.interpolate(x, scale_factor=0.5, mode="bilinear", align_corners=False)
        return float((small(from0) - small(from1)).abs().mean())

    def inference(self, I0, I1, reuse_things, timestep):
        if abs(float(timestep) - 0.5) < 1e-6:
            return reuse_things["middle"]
        result, _ = self._run(I0, I1, float(timestep), reuse_things["scale"])
        return result
