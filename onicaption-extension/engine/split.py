"""Separates the voice of a file from everything else, with BS-RoFormer HyperACE v2 and Demucs.
The first leaves less music but cuts off echoes, the second keeps them: halfway sounds most natural.
Without the file of the first, which may not be given to everyone, Demucs does it alone.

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

from gpu import memory_told
from hyperace import HyperMask
from lead import RATE, separate
from llama import HOME

MODEL = HOME / "models" / "separate" / "vocals.ckpt"
DEMUCS = HOME / "models" / "demucs" / "955717e8-8726e21a.th"


def demucs_voice(sound, device, shifts=0):
    """The voice in a sound, 2 x samples at RATE. shifts: how often to listen again for a better result."""
    from demucs.apply import apply_model
    from demucs.states import load_model

    # The file holds a pickled model; it is the official one, checked when it was downloaded.
    model = load_model(torch.load(DEMUCS, map_location="cpu", weights_only=False)).eval()
    mean, spread = sound.mean(), sound.std() + 1e-8
    with torch.inference_mode():
        parts = apply_model(model, ((sound - mean) / spread)[None], shifts=shifts, device=device)[0]
    return (parts[model.sources.index("vocals")] * spread + mean).cpu()


def split(media, start, end, device, report):
    """(voice, all sound), both 2 x samples at RATE, from start to end in seconds."""
    sound = np.stack(decode_audio(media, sampling_rate=RATE, split_stereo=True))
    sound = torch.from_numpy(sound[:, round(start * RATE) : round(end * RATE)])
    if not sound.shape[1]:
        sys.exit("There is no audio in the selected range.")
    voice = None
    if MODEL.exists():
        voice = separate(MODEL, HyperMask(), sound, device, lambda part: report(0.8 * part)).cpu()
    full = demucs_voice(sound, device, shifts=2)
    report(1)
    return full if voice is None else (voice + full) / 2, sound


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
    voice, sound = split(args.media, args.start, args.start + args.duration, device,
                         lambda part: print("PROGRESS", round(15 + 80 * part), flush=True))
    write(args.vocals, voice, RATE)
    write(args.music, sound - voice, RATE)
    print("PROGRESS 100", flush=True)


if __name__ == "__main__":
    with memory_told("separating the sound"):
        main()
