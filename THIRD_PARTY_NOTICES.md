# Third-Party Notices

Oniflow uses third-party components. This document is not a final license audit.

| Component | Detected License |
|---|---|
| GMFSS_Fortuna | MIT |
| Practical-RIFE (hzwer) code and RIFE 4.25 / 4.6 model weights | MIT (the README states the trained models use the same license) |
| rife-ncnn-vulkan (nihui), with ncnn and the RIFE 4.6 model | MIT (ncnn: BSD-3-Clause) |
| realesrgan-ncnn-vulkan (xinntao, nihui), with ncnn | MIT (ncnn: BSD-3-Clause) |
| realesr-animevideov3 model weights (Real-ESRGAN) | The project is BSD-3-Clause; its author has not confirmed that this covers the weights |
| softmax-splatting (Simon Niklaus), modified, used by GMFSS | Academic purposes only; commercial license requested from Portland State University on 2026-12-23. The related patent is US12288346B2 |
| PyTorch | BSD-3-Clause |
| NVIDIA TensorRT 10.15.1 (not included; optional download from NVIDIA by the user) | NVIDIA TensorRT license: https://docs.nvidia.com/deeplearning/tensorrt/latest/reference/sla.html |
| TorchVision | BSD |
| OpenCV Python | Apache-2.0 |
| after-effects, pipl (virtualritz, AdrianEddy), Rust bindings used by the Oniflow Ramp effect | MIT or Apache-2.0 |
| ort (pykeio), rayon, half and other Rust crates in the Oniflow Ramp effect | MIT or Apache-2.0 |
| ONNX Runtime 1.24 (onnxruntime.dll; only its manifest was changed, so it uses the C++ runtime next to it) | MIT; `ae-effect\licenses` |
| Microsoft Visual C++ Runtime (msvcp140*.dll, vcruntime140*.dll in `ae-effect`) | Microsoft Visual Studio 2022 license terms, distributable code |
| Microsoft DirectML (DirectML.dll) | Microsoft Software License Terms, redistribution inside applications allowed; `ae-effect\licenses` |
| CustomTkinter | CC0-1.0 according to package metadata |
| tkinterdnd2 | MIT according to package metadata |
| FFmpeg (ffmpeg.exe, ffprobe.exe) | LGPL-3.0-or-later build, unmodified; license, build and source: `tools\ffmpeg-README.txt` |
| scikit-video | BSD |
| NumPy | BSD-3-Clause |

The GMFSS_Fortuna author confirmed on 2026-06-14 that the MIT License covers its code and model weights, commercial use included (https://github.com/98mxr/GMFSS_Fortuna/issues/14). Oniflow must not be sold with GMFSS until the softmax-splatting license is settled. Host the FFmpeg source code next to the downloads of every release that includes FFmpeg.

Complete a separate audit for codecs (including H.264, HEVC and AAC patents), model weights, icons, fonts, and visual assets before commercial release.

This document is not legal advice. Confirm all licenses and distribution rights with qualified legal counsel.
