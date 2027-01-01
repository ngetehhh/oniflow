"""What the graphics card can do, its name for the log, and a clear message when its memory is full."""
import re
import sys
from contextlib import contextmanager

import torch


def half():
    """Whether the card calculates well with 16-bit decimals. GTX 10 cards are slow or unable,
    and GTX 16 cards give wrong results."""
    return torch.cuda.get_device_capability()[0] >= 7 and "GTX" not in torch.cuda.get_device_name()


def _card():
    if not torch.cuda.is_available():
        return f"PyTorch {torch.__version__}, no usable graphics card"
    free, size = (n / 2**30 for n in torch.cuda.mem_get_info())
    return (f"PyTorch {torch.__version__}, {torch.cuda.get_device_name()}, {free:.1f} of {size:.1f} GB free, "
            f"{'16' if half() else '32'}-bit")


@contextmanager
def watched(work):
    """Runs a program: tells the panel's log which graphics card there is, and ends with a message if
    that runs out of memory. work: what the program is doing."""
    try:
        print("INFO", _card(), flush=True)
        yield
    except RuntimeError as e:  # PyTorch's own error is one as well
        if not re.search(r"out of memory|alloc(ation)?_? ?failed", str(e), re.I):
            raise
        size = torch.cuda.get_device_properties(0).total_memory / 2**30 if torch.cuda.is_available() else 0
        sys.exit(f"Your graphics card ran out of memory ({size:.0f} GB) while {work}. Close games and other "
                 "programs that use it, or try a shorter layer.")
