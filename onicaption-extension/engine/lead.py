"""Takes the lead voice out of a song, without the backing voices. The network is a BS-RoFormer
(arxiv.org/abs/2309.02612), laid out like the file with its weights: github.com/lucidrains/BS-RoFormer."""
import numpy as np
import torch
import torch.nn.functional as F
from einops import rearrange
from torch import nn

from gpu import half
from llama import HOME

MODEL = HOME / "models" / "karaoke" / "karaoke_bs_roformer_anvuew.ckpt"
RATE = 44100
LENGTH = 640000  # samples heard at once
BANDS = [2] * 24 + [4] * 12 + [12] * 8 + [24] * 8 + [48] * 8 + [128, 129]  # frequencies in each band
SIZE, HEADS, DEPTH = 256, 8, 12


class Norm(nn.Module):
    def __init__(self, size):
        super().__init__()
        self.gamma = nn.Parameter(torch.ones(size))

    def forward(self, x):
        return F.normalize(x, dim=-1) * x.shape[-1] ** 0.5 * self.gamma


class Rotation(nn.Module):
    def __init__(self):
        super().__init__()
        self.freqs = nn.Parameter(torch.ones(32))

    def forward(self, x):
        places = torch.arange(x.shape[-2], device=x.device).float()
        angles = torch.outer(places, self.freqs.float()).repeat_interleave(2, -1)
        turned = torch.stack((-x[..., 1::2], x[..., ::2]), -1).flatten(-2)
        return (x * angles.cos() + turned * angles.sin()).to(x.dtype)


class Attention(nn.Module):
    def __init__(self):
        super().__init__()
        self.rotary_embed = Rotation()
        self.norm = Norm(SIZE)
        self.to_qkv = nn.Linear(SIZE, 3 * 64 * HEADS, bias=False)
        self.to_gates = nn.Linear(SIZE, HEADS)
        self.to_out = nn.Sequential(nn.Linear(64 * HEADS, SIZE, bias=False))

    def forward(self, x):
        x = self.norm(x)
        q, k, v = rearrange(self.to_qkv(x), "b n (q h d) -> q b h n d", q=3, h=HEADS)
        found = F.scaled_dot_product_attention(self.rotary_embed(q), self.rotary_embed(k), v)
        gates = rearrange(self.to_gates(x), "b n h -> b h n 1").sigmoid()
        return self.to_out(rearrange(found * gates, "b h n d -> b n (h d)"))


class Feed(nn.Module):
    def __init__(self):
        super().__init__()
        self.net = nn.Sequential(
            Norm(SIZE), nn.Linear(SIZE, 4 * SIZE), nn.GELU(), nn.Identity(), nn.Linear(4 * SIZE, SIZE)
        )

    def forward(self, x):
        return self.net(x)


class Transformer(nn.Module):
    def __init__(self):
        super().__init__()
        self.layers = nn.ModuleList([nn.ModuleList([Attention(), Feed()])])

    def forward(self, x):
        for attention, feed in self.layers:
            x = attention(x) + x
            x = feed(x) + x
        return x


class Split(nn.Module):
    def __init__(self):
        super().__init__()
        self.to_features = nn.ModuleList([nn.Sequential(Norm(4 * b), nn.Linear(4 * b, SIZE)) for b in BANDS])

    def forward(self, x):
        parts = x.split([4 * b for b in BANDS], -1)
        return torch.stack([f(p) for f, p in zip(self.to_features, parts)], -2)


class Mask(nn.Module):
    def __init__(self):
        super().__init__()
        self.to_freqs = nn.ModuleList([
            nn.Sequential(nn.Sequential(nn.Linear(SIZE, 4 * SIZE), nn.Tanh(), nn.Linear(4 * SIZE, 8 * b)), nn.GLU(-1))
            for b in BANDS
        ])

    def forward(self, x):
        return torch.cat([f(p) for f, p in zip(self.to_freqs, x.unbind(-2))], -1)


class Separator(nn.Module):
    def __init__(self, mask):
        super().__init__()
        # Each layer looks along the time and then across the bands.
        self.layers = nn.ModuleList([nn.ModuleList([Transformer(), Transformer()]) for _ in range(DEPTH)])
        self.final_norm = Norm(SIZE)
        self.band_split = Split()
        self.mask_estimators = nn.ModuleList([mask])

    def forward(self, audio):
        """audio: 2 x samples"""
        window = torch.hann_window(2048, device=audio.device)
        sound = torch.stft(audio, 2048, 512, 2048, window, return_complex=True)
        sound = rearrange(sound, "s f t -> (f s) t")
        with torch.autocast(audio.device.type, torch.float16, enabled=audio.is_cuda and half()):
            x = self.band_split(rearrange(torch.view_as_real(sound), "f t c -> t (f c)"))
            for along, across in self.layers:
                x = rearrange(along(rearrange(x, "t b d -> b t d")), "b t d -> t b d")
                x = across(x)
            mask = self.mask_estimators[0](self.final_norm(x))
        mask = torch.view_as_complex(rearrange(mask.float(), "t (f c) -> f t c", c=2).contiguous())
        sound = rearrange(sound * mask, "(f s) t -> s f t", s=2)
        return torch.istft(sound, 2048, 512, 2048, window, length=audio.shape[-1])


@torch.inference_mode()
def separate(path, mask, audio, device, report=lambda part: None):
    """The sound that the weights in a file were trained to take out of audio, 2 x samples at RATE.
    report is called with how much is done, from 0 to 1."""
    model = Separator(mask)
    weights = torch.load(path, map_location="cpu", weights_only=True)
    model.load_state_dict(weights.get("state_dict", weights))
    model.to(device).eval()
    step = LENGTH // 2
    count = audio.shape[1]
    audio = F.pad(torch.as_tensor(np.asarray(audio)), (step, LENGTH))
    result = torch.zeros_like(audio)
    fade = torch.hann_window(LENGTH)  # two of them, half apart, add up to 1
    for start in range(0, count + step, step):
        result[:, start : start + LENGTH] += model(audio[:, start : start + LENGTH].to(device)).cpu() * fade
        report(min(1, (start + step) / (count + step)))
    return result[:, step : step + count]


def lead_voice(audio, device):
    """The lead voice, in the same shape as the audio: 2 x samples at RATE."""
    return separate(MODEL, Mask(), audio, device).numpy()
