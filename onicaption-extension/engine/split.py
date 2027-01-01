"""Separates the voice of a file from everything else, with a BS-RoFormer.

Usage: python split.py MEDIA VOCALS.wav MUSIC.wav --start SECONDS --duration SECONDS
Together the two files are the original sound again. Progress goes to stdout as "PROGRESS 0-100".
"""
import argparse
import os
import struct
import sys

import numpy as np
import torch
from faster_whisper import decode_audio

from gpu import watched
from lead import RATE, Mask, separate
from llama import HOME

MODEL = HOME / "models" / "separate" / "bs_roformer_ft1_anvuew_sdr_12.55.ckpt"


def load(media, start, duration):
    """The sound of a file, 2 x samples at RATE, from start on, both in seconds."""
    sound = np.stack(decode_audio(media, sampling_rate=RATE, split_stereo=True))
    sound = torch.from_numpy(sound[:, round(start * RATE) : round((start + duration) * RATE)])
    if not sound.shape[1]:
        sys.exit("There is no audio in the selected range.")
    return sound


def write(path, sound, rate):
    """A WAV file with 32-bit decimals: the separated parts of a loud song go past the limit of others."""
    data = sound.T.contiguous().numpy().astype("<f4").tobytes()
    kind = struct.pack("<HHIIHHH", 3, 2, rate, rate * 8, 8, 32, 0)
    count = struct.pack("<I", sound.shape[1])
    parts = b"".join(name + struct.pack("<I", len(part)) + part for name, part in
                     ((b"fmt ", kind), (b"fact", count), (b"data", data)))
    # Written aside first: a file with the right name is always complete.
    with open(path + ".new", "wb") as file:
        file.write(b"RIFF" + struct.pack("<I", 4 + len(parts)) + b"WAVE" + parts)
    os.replace(path + ".new", path)


def read(path):
    """The sound of a file made by write(), 2 x samples. decode_audio() would cut off what goes past the limit."""
    return np.fromfile(path, "<f4", offset=58).reshape(-1, 2).T


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("media")
    parser.add_argument("vocals")
    parser.add_argument("music")
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--duration", type=float, required=True)
    args = parser.parse_args()

    print("PROGRESS 5", flush=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    sound = load(args.media, args.start, args.duration)
    voice = separate(MODEL, Mask(), sound, device,
                     lambda part: print("PROGRESS", round(15 + 80 * part), flush=True)).cpu()
    write(args.vocals, voice, RATE)
    write(args.music, sound - voice, RATE)
    print("PROGRESS 100", flush=True)


if __name__ == "__main__":
    with watched("separating the sound"):
        main()
