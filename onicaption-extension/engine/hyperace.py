"""The mask of BS-RoFormer HyperACE v2, huggingface.co/pcunwa/BS-Roformer-HyperACE: next to the usual
mask it looks at the whole picture of time and bands, smaller and smaller, like a U-Net. The names
of the parts are those in the file with its weights."""
import torch
import torch.nn.functional as F
from einops import rearrange
from torch import nn

from lead import BANDS, SIZE, Mask


def resize(x, size):
    return F.interpolate(x, size=tuple(size), mode="bilinear", align_corners=False)


def norm(size):
    return nn.InstanceNorm2d(size, affine=True, eps=1e-8)


class Conv(nn.Module):
    def __init__(self, a, b):
        super().__init__()
        self.conv = nn.Conv2d(a, b, 1, bias=False)
        self.bn = norm(b)

    def forward(self, x):
        return F.silu(self.bn(self.conv(x)))


class Wide(nn.Module):
    def __init__(self, a, b, stride=1):
        super().__init__()
        self.dwconv = nn.Conv2d(a, a, 3, stride, 1, groups=a, bias=False)
        self.pwconv = nn.Conv2d(a, b, 1, bias=False)
        self.bn = norm(b)

    def forward(self, x):
        return F.silu(self.bn(self.pwconv(self.dwconv(x))))


class Step(nn.Module):
    def __init__(self, size):
        super().__init__()
        self.dsconv1 = Wide(size, size)
        self.dsconv2 = Wide(size, size)

    def forward(self, x):
        return x + self.dsconv2(self.dsconv1(x))


class Steps(nn.Module):
    def __init__(self, size, count):
        super().__init__()
        self.cv1 = Conv(size, size)
        self.cv2 = Conv(size, size)
        self.cv3 = Conv(2 * size, size)
        self.m = nn.Sequential(*[Step(size) for _ in range(count)])

    def forward(self, x):
        return self.cv3(torch.cat((self.m(self.cv1(x)), self.cv2(x)), 1))


class Block(nn.Module):
    def __init__(self, a, b, count=1):
        super().__init__()
        self.cv1 = Conv(a, b // 2)
        self.m = Steps(b // 2, count)
        self.cv2 = Conv(b // 2, b)

    def forward(self, x):
        return self.cv2(self.m(self.cv1(x)))


class Groups(nn.Module):
    """How much every place belongs to each of 32 groups."""

    def __init__(self, size):
        super().__init__()
        self.global_proto = nn.Parameter(torch.zeros(32, size))
        self.context_mapper = nn.Linear(2 * size, 32 * size, bias=False)
        self.query_proj = nn.Linear(size, size, bias=False)

    def forward(self, x):
        context = self.context_mapper(torch.cat((x.mean(1), x.amax(1)), 1))
        groups = self.global_proto + context.view(len(x), 32, -1)
        # The mean over 8 heads of 1/8 the size, each divided by the root of its size.
        alike = self.query_proj(x) @ groups.transpose(1, 2) / 8 / (x.shape[-1] // 8) ** 0.5
        return alike.transpose(1, 2).softmax(-1)


class Exchange(nn.Module):
    def __init__(self, size):
        super().__init__()
        self.W_e = nn.Linear(size, size, bias=False)
        self.W_v = nn.Linear(size, size, bias=False)

    def forward(self, x, groups):
        return x + F.silu(self.W_v(groups.transpose(1, 2) @ F.silu(self.W_e(groups @ x))))


class Together(nn.Module):
    def __init__(self, size):
        super().__init__()
        self.adaptive_hyperedge_gen = Groups(size)
        self.hypergraph_conv = Exchange(size)

    def forward(self, x):
        flat = rearrange(x, "b c h w -> b (h w) c")
        return self.hypergraph_conv(flat, self.adaptive_hyperedge_gen(flat)).transpose(1, 2).view_as(x)


class Branch(nn.Module):
    def __init__(self, size):
        super().__init__()
        self.cv1 = Conv(size, size)
        self.cv2 = Conv(size, size)
        self.ahc = Together(size)
        self.cv3 = Conv(2 * size, size)

    def forward(self, x):
        return self.cv3(torch.cat((self.ahc(self.cv2(x)), self.cv1(x)), 1))


SIZES = [256, 384, 512, 768]


class Overview(nn.Module):
    def __init__(self):
        super().__init__()
        self.fuse_conv = Conv(sum(SIZES), 512)
        self.high_order_branch = nn.ModuleList([Branch(256), Branch(256)])
        self.high_order_fuse = Conv(512, 256)
        self.low_order_branch = nn.Sequential(Steps(128, 1))
        self.final_fuse = Conv(512, 512)

    def forward(self, levels):
        x = self.fuse_conv(torch.cat([resize(level, levels[2].shape[2:]) for level in levels], 1))
        high, low, rest = x.split([256, 128, 128], 1)
        high = self.high_order_fuse(torch.cat([branch(high) for branch in self.high_order_branch], 1))
        return self.final_fuse(torch.cat((high, self.low_order_branch(low), rest), 1))


class Backbone(nn.Module):
    def __init__(self):
        super().__init__()
        self.stem = Wide(SIZE, 64, (2, 1))
        self.p2 = nn.Sequential(Wide(64, 256, (2, 1)), Block(256, 256, 2))
        self.p3 = nn.Sequential(Wide(256, 384, (2, 1)), Block(384, 384, 4))
        self.p4 = nn.Sequential(Wide(384, 512, 2), Block(512, 512, 4))
        self.p5 = nn.Sequential(Wide(512, 768, 2), Block(768, 768, 2))

    def forward(self, x):
        levels = [self.stem(x)]
        for part in (self.p2, self.p3, self.p4, self.p5):
            levels.append(part(levels[-1]))
        return levels[1:]


class Gate(nn.Module):
    def __init__(self, size):
        super().__init__()
        self.gamma = nn.Parameter(torch.zeros(1, size, 1, 1))


class Decoder(nn.Module):
    def __init__(self):
        super().__init__()
        for level, size in enumerate(SIZES, 2):
            self.add_module(f"h_to_d{level}", Conv(512, size))
            self.add_module(f"fusion_d{level}", Gate(size))
            self.add_module(f"skip_p{level}", Conv(size, size))
            if level > 2:
                self.add_module(f"up_d{level}", Block(size, SIZES[level - 3]))
        self.final_d2 = Block(256, 256)

    def forward(self, levels, overview):
        x = 0
        for level in (5, 4, 3, 2):
            x = x + getattr(self, f"skip_p{level}")(levels[level - 2])
            seen = getattr(self, f"h_to_d{level}")(resize(overview, x.shape[2:]))
            x = x + getattr(self, f"fusion_d{level}").gamma * seen
            if level > 2:
                x = getattr(self, f"up_d{level}")(resize(x, levels[level - 3].shape[2:]))
        return self.final_d2(x)


class Mix(nn.Module):
    def __init__(self, size, bins):
        super().__init__()
        self.tfc1 = nn.Sequential(norm(size), nn.SiLU(), nn.Conv2d(size, size, 3, 1, 1, bias=False))
        self.tdf = nn.Sequential(
            norm(size), nn.SiLU(), nn.Linear(bins, bins // 4, bias=False),
            norm(size), nn.SiLU(), nn.Linear(bins // 4, bins, bias=False),
        )
        self.tfc2 = nn.Sequential(norm(size), nn.SiLU(), nn.Conv2d(size, size, 3, 1, 1, bias=False))
        self.shortcut = nn.Conv2d(size, size, 1, bias=False)

    def forward(self, x):
        y = self.tfc1(x)
        return self.tfc2(y + self.tdf(y)) + self.shortcut(x)


class Finer(nn.Module):
    """Twice as many frequencies, from half as many channels."""

    def __init__(self, size, bins):
        super().__init__()
        self.conv = Wide(size, size)
        self.out_conv = nn.Module()
        self.out_conv.blocks = nn.Sequential(Mix(size // 2, bins), Mix(size // 2, bins))

    def forward(self, x):
        return self.out_conv.blocks(rearrange(self.conv(x), "b (c s) h w -> b c h (w s)", s=2))


class Head(nn.Module):
    def __init__(self):
        super().__init__()
        for i in range(4):
            self.add_module(f"block{i + 1}", Finer(256 >> i, len(BANDS) * 2 << i))
        self.final_conv = nn.Conv2d(16, 4, 3, 1, 1, bias=False)

    def forward(self, x):
        for i in range(4):
            x = getattr(self, f"block{i + 1}")(x)
        return self.final_conv(resize(x, (x.shape[2], sum(BANDS))))


class Picture(nn.Module):
    def __init__(self):
        super().__init__()
        self.backbone = Backbone()
        self.hyperace = Overview()
        self.decoder = Decoder()
        self.upsample_head = Head()

    def forward(self, x):
        levels = self.backbone(x)
        y = self.decoder(levels, self.hyperace(levels))
        return self.upsample_head(resize(y, (x.shape[2], y.shape[3])))


class HyperMask(Mask):
    def __init__(self):
        super().__init__()
        self.segm = Picture()

    def forward(self, x):
        picture = self.segm(rearrange(x, "t b d -> 1 d t b"))
        return super().forward(x) + rearrange(picture, "1 c t f -> t (f c)")
