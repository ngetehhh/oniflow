"""Adds a long, soft echo to a sound. In a separated voice it also hides the small gaps.

Usage: python reverb.py MEDIA OUT.wav --amount 0-100 [--start SECONDS --duration SECONDS]
Without --duration, MEDIA has to be a file made by split.py. The result is as long as the sound and about as loud.
"""
import argparse

import numpy as np
import torch

from gpu import watched
from split import RATE, load, read, write

LENGTH = 3  # seconds until the echo is 60 dB softer
DELAY = 0.02  # seconds before it starts
LOW, HIGH = 200, 7000  # Hz; outside these it gets boomy or sharp
COMMON = 0.7  # how alike the echo is left and right: 0 is very wide, 1 is mono


def echo():
    """The echo of a single click, 2 x samples."""
    count = LENGTH * RATE
    left, right, both = np.random.default_rng(1).normal(size=(3, count))
    noise = COMMON * both + np.sqrt(1 - COMMON**2) * np.stack([left, right])
    spectrum = np.fft.rfft(noise * 10 ** (-3 * np.arange(count) / count))
    hertz = np.maximum(np.fft.rfftfreq(count, 1 / RATE), 1e-3)
    spectrum *= 1 / np.sqrt((1 + (LOW / hertz) ** 4) * (1 + (hertz / HIGH) ** 4))
    click = np.fft.irfft(spectrum, count)
    click /= np.sqrt((click**2).sum(1, keepdims=True))
    return np.pad(click, ((0, 0), (round(DELAY * RATE), 0)))


def add_reverb(sound, amount):
    """sound: 2 x samples; amount: 0 to 1, where the echo is as loud as the sound."""
    click = echo()
    size = 2 ** int(np.ceil(np.log2(sound.shape[1] + click.shape[1])))
    wet = np.fft.irfft(np.fft.rfft(sound.mean(0), size) * np.fft.rfft(click, size), size)[:, : sound.shape[1]]
    mixed = sound + amount * wet
    loud = np.sqrt((sound**2).mean() / max((mixed**2).mean(), 1e-12))
    room = max(1, abs(sound).max()) / max(abs(mixed).max(), 1e-6)  # louder than this is cut off when it plays
    return mixed * min(loud, room)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("media")
    parser.add_argument("out")
    parser.add_argument("--amount", type=float, required=True)
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--duration", type=float)
    args = parser.parse_args()
    print("PROGRESS 30", flush=True)
    sound = load(args.media, args.start, args.duration).numpy() if args.duration else read(args.media)
    write(args.out, torch.from_numpy(add_reverb(sound, args.amount / 100)), RATE)
    print("PROGRESS 100", flush=True)


if __name__ == "__main__":
    with watched("adding reverb"):
        main()
