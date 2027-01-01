"""Writes the sound of a layer as a plain WAV, for the panel to draw and play.

Left: what you hear. Right: what to draw, only the voice if that was separated before.
"""
import argparse
import os
import wave

import numpy as np
from faster_whisper import decode_audio

RATE = 22050

parser = argparse.ArgumentParser()
parser.add_argument("media")
parser.add_argument("out")
parser.add_argument("--start", type=float, default=0)
parser.add_argument("--duration", type=float, required=True)
parser.add_argument("--voice", help="a file with the voice of just this part")
args = parser.parse_args()

first = round(args.start * RATE)
heard = decode_audio(args.media, sampling_rate=RATE)[first:first + round(args.duration * RATE)]
drawn = heard
if args.voice:
    voice = decode_audio(args.voice, sampling_rate=RATE)[: len(heard)]
    drawn = np.pad(voice, (0, len(heard) - len(voice)))
sound = (np.stack([heard, drawn], axis=1).clip(-1, 1) * 32767).astype("<i2")
part = f"{args.out}.{os.getpid()}"
with wave.open(part, "wb") as file:
    file.setnchannels(2)
    file.setsampwidth(2)
    file.setframerate(RATE)
    file.writeframes(sound.tobytes())
os.replace(part, args.out)  # the panel never sees half a file
