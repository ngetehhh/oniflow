# Oniflow Help

## Recommended Settings

- Anime and live-action footage use the same model, so there is no profile to choose.
- Most RTX GPUs: use Normal quality and mixed precision.
- NVIDIA GeForce GTX 10-series and newer, and AMD Radeon RX 9000-series (experimental): every model works.
- Other AMD Radeon and Intel graphics: use RIFE 4.6 Vulkan. Setup installs only that model on these PCs.
- 4K video: keep 4K Processing Mode set to Auto.
- Low VRAM: use Fast quality and Memory Saver.

## Presets

- Smooth Edit: 60 fps, Quality, duplicates removed. For edits.
- Slow Motion: 4x slower with 4x the frames, Quality, duplicates removed.
- Low VRAM: RIFE, Fast, 2x. For cards with little memory.

A preset only fills in Job Configuration. You can change anything afterwards.

## Preview

Preview 2s interpolates 2 seconds from the middle of the first video with the current settings and plays the result.
Nothing is saved in your output folder.

## Remove Duplicates

Anime often repeats each drawing for 2 or 3 frames, so interpolated video can still stutter. Remove Duplicates moves
evenly from one drawing to the next. The length and the audio timing stay the same.

- Auto: the safe choice.
- Strong: for longer repeats and noisy video. It can skip small movements.
- If only the character stutters while the background keeps moving, those frames are not duplicates and stay as they are.

## Upscale

Enlarges the finished video 2x or 4x. It works on every new frame, so it adds a lot of time.
The largest result is 8192 pixels a side.

## Speed Ramps in After Effects

Select a video layer with Time Remap or Stretch in the Oniflow panel. The result keeps your keyframes and easing.
With Match comp, Oniflow picks enough frames for the slowest part of the ramp, up to 10x.
Reversed layers (negative stretch) and precomps are rendered by After Effects first.

## Common Errors

### GPU VRAM is insufficient

Use Fast quality, reduce FPS Multiplier, or select Memory Saver.

### Unsupported encoder

Select H.264 or update the graphics driver.

PCs without an NVIDIA or AMD video encoder use the one in Windows. On Windows N editions, install the Media Feature Pack first.

### Output drive is full

Select another output directory with more free space.

## Process Controls

- Pause temporarily suspends Oniflow and its child processes.
- Resume continues the same process.
- Stop cancels the current item.

## Offline License Preparation

Oniflow uses a signed offline license bound to one Windows computer.

1. Open Oniflow on the target computer.
2. Copy the Device ID shown by Oniflow.
3. Send the Device ID to the Oniflow owner.
4. Import the license file created specifically for that computer.

The license works without an internet connection. A license made for one computer cannot activate another computer.

Payment, subscription, redeem-code, and daily-clip restrictions remain disabled.

## Support

Suggestions: oniven1507@gmail.com

TikTok: https://www.tiktok.com/@oniven

Instagram: https://www.instagram.com/oniven.tt/
