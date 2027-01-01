"""What the graphics card can do, and a clear message when its memory is full."""
import re
import sys
from contextlib import contextmanager

import torch


def half():
    """Whether the card calculates well with 16-bit decimals. GTX 10 cards are slow or unable,
    and GTX 16 cards give wrong results."""
    return torch.cuda.get_device_capability()[0] >= 7 and "GTX" not in torch.cuda.get_device_name()


@contextmanager
def memory_told(work):
    """Ends the program with a message if the graphics card runs out of memory. work: what it was doing."""
    try:
        yield
    except RuntimeError as e:  # PyTorch's own error is one as well
        if not re.search(r"out of memory|alloc(ation)?_? ?failed", str(e), re.I):
            raise
        size = torch.cuda.get_device_properties(0).total_memory / 2**30 if torch.cuda.is_available() else 0
        sys.exit(f"Your graphics card ran out of memory ({size:.0f} GB) while {work}. Close games and other "
                 "programs that use it, or try a shorter layer.")
