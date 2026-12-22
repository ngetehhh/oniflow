"""Pick the softsplat (forward warp) implementation.

The CUDA kernel is 3-16x faster than the pure PyTorch version (about 1.5x for
a whole 1080p 8x job) and gives the same frames. It is compiled with the NVRTC
that ships inside PyTorch, so neither CuPy nor a CUDA toolkit is required; ROCm
builds compile the same kernel with HIPRTC. Older CUDA 11.8 setups could not
build kernels for RTX 50-series GPUs, so the kernel is checked against the
PyTorch version once and any failure falls back to the PyTorch implementation.
"""
import torch

from model.softsplat_torch import softsplat as torch_softsplat


def _load_cuda_softsplat():
    if not torch.cuda.is_available():
        return None, "CUDA unavailable"
    try:
        from model.softsplat import softsplat as cuda_softsplat

        generator = torch.Generator(device="cuda").manual_seed(0)
        sample = torch.rand(1, 3, 64, 96, device="cuda", generator=generator)
        flow = torch.randn(1, 2, 64, 96, device="cuda", generator=generator) * 8
        metric = torch.randn(1, 1, 64, 96, device="cuda", generator=generator)
        expected = torch_softsplat(sample, flow, metric, "soft")
        actual = cuda_softsplat(sample, flow, metric, "soft")
        if not torch.allclose(actual, expected, atol=1e-4):
            return None, "CUDA kernel output mismatch"
        return cuda_softsplat, None
    except Exception as exc:  # NVRTC missing or kernel build failure
        return None, f"{type(exc).__name__}: {exc}".splitlines()[0]


_cuda_softsplat, _reason = _load_cuda_softsplat()
if _cuda_softsplat is not None:
    print(f"Using {'ROCm' if torch.version.hip else 'CUDA'} softsplat kernel", flush=True)
    softsplat = _cuda_softsplat
else:
    print(f"Using stable PyTorch softsplat ({_reason})", flush=True)
    softsplat = torch_softsplat
