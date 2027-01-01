# Oniflow Help

## Recommended Settings

- Anime and live-action footage use the same model, so there is no profile to choose.
- Most RTX GPUs: use Normal quality and mixed precision.
- NVIDIA GeForce GTX 10-series and newer, and AMD Radeon RX 9000-series (experimental): every model works.
- Other AMD Radeon and Intel graphics: use RIFE 4.6 Vulkan. Setup installs only that model on these PCs.
- 4K video: keep 4K Processing Mode set to Auto.
- Low VRAM: use Fast quality and Memory Saver.

## Preview

Preview 2s interpolates 2 seconds from the middle of the first video with the current settings and plays the result. It is only for watching: Oniflow deletes it when you start a render, make another preview or close Oniflow.
Nothing is saved in your output folder.

## Remove Duplicates

Anime often repeats each drawing for 2 or 3 frames, so interpolated video can still stutter. Remove Duplicates moves
evenly from one drawing to the next. The length and the audio timing stay the same.

- Auto: the safe choice.
- Strong: for longer repeats and noisy video. It can skip small movements.
- If only the character stutters while the background keeps moving, those frames are not duplicates and stay as they are.

## TensorRT

Settings > Performance > TensorRT makes GMFSS faster on NVIDIA GeForce GTX 16-series, RTX 20-series and newer cards,
most of all with high multipliers such as 8x. The picture stays the same.

- Oniflow checks your card and downloads only the files it needs from NVIDIA, 330 to 500 MB.
- TensorRT has to load for every job. That takes about a second, but up to a minute on some PCs. Oniflow measures
  it and, on a slow PC, leaves TensorRT out when the video is too short to gain from it.
- The first video of every size also has to be prepared: seconds on new cards, about 4 minutes on an
  RTX 2060 SUPER. The result is saved.
- If TensorRT cannot be used for a video, for example without enough free VRAM, Oniflow works as it does without it.
  A size that could not be prepared is only tried again with more free VRAM.

## Upscale

Enlarges the finished video 2x or 4x. It works on every new frame, so it adds a lot of time.
It is fastest on NVIDIA cards, more so with TensorRT on.
The largest result is 8192 pixels a side.

## Speed Ramps in After Effects

Select a video layer with Time Remap or Stretch in the Oniflow panel. The result keeps your keyframes and easing.
With Match comp, Oniflow picks enough frames for the slowest part of the ramp, up to 10x.
Reversed layers (negative stretch) and precomps are rendered by After Effects first.

## Video Size in After Effects

A video layer larger than its composition is interpolated at the size the composition shows, such as 2K in a 1080p
composition at 1080p. That is faster, and the picture stays where it is. The video keeps its full size when the layer
shows it at 100% scale, or has effects, masks, layer styles, 3D, an animated anchor point or a scale expression.

## OniCaption

Automatic captions for speech and songs, in a panel of its own in After Effects. Turn it on in
Settings > Application > OniCaption.

- It needs an NVIDIA GeForce GTX 16-series, RTX 20-series or newer card, with 8 GB of memory or more
  recommended: captions use about 6 GB, the optional English translation about 8 GB. It does not run on AMD, Intel and GTX 10-series cards.
- The engine is a download of 5.0 GB. Optional: English translation (5.2 GB) and better lyrics from songs (2.6 GB).
  Cancel any time: Download goes on where it stopped.
- To keep the models on another drive, click Change before the first download. About 1.9 GB stays in your user folder,
  `.katapas`. To move them later, click Remove and download them again.
- Turning the panel off keeps the engine. Remove deletes what Oniflow downloaded, never your transcripts. Do this before
  you uninstall Oniflow: the uninstaller does not delete the engine.
- The panel asks to install or repair the engine: open Oniflow once, which is enough after Oniflow was moved.
  Otherwise press Repair on the card: it checks every file and downloads the missing and damaged ones again.
- Problems with captions are written to `.katapas\logs\onicaption.log` in your user folder (Open log folder on the card),
  problems with the download to Oniflow's own log. Neither holds the name of your Windows account.

## Common Errors

### GPU VRAM is insufficient

4K video with GMFSS needs more than 11 GB of graphics memory. When the memory is not enough, Oniflow interpolates at half
the width and height and enlarges the result to the full size, so it is a little softer. For a sharper result use the
RIFE 4.25 model. In After Effects, interpolate a 4K layer that is scaled down in a 1080p composition before adding
effects or masks: it is then interpolated at the size it is shown, which is faster and loses nothing you see.
Precomposing the layer with its effects (Move all attributes) does the same. Also close other programs that use the card.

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
