"""Runs the GMFSS fusion network and the upscaler with NVIDIA TensorRT, about twice as fast as PyTorch.

Used when the app passes the folder with the downloaded TensorRT files in ONIFLOW_TENSORRT.
TensorRT prepares the network once for every video size; the result is saved next to the files.
Loading it takes a second, but on some PCs a minute in every run; there a short video is left to PyTorch.
Anything that goes wrong only means that PyTorch does the work, as it does without TensorRT.
"""
import ctypes
import hashlib
import importlib.util
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

FOLDER_VARIABLE = "ONIFLOW_TENSORRT"
BUILD = "10.15.1.29-1"  # TensorRT and network version; saved networks of another one are not reused
MAX_SAVED = 24  # two for each video size that is also upscaled
# Rounding leaves about 0.0003 between the two; a wrong network is far above this.
MAX_DIFFERENCE = 0.002
TIME_SAVED = 0.5  # part of PyTorch's time for a call that TensorRT saves


def load_tensorrt(folder):
    """The TensorRT Python module, from the files in that folder only."""
    if "tensorrt" in sys.modules:
        return sys.modules["tensorrt"]
    folder = Path(folder)
    os.add_dll_directory(str(folder))
    for name in ("nvinfer_10.dll", "nvinfer_plugin_10.dll", "nvonnxparser_10.dll"):
        ctypes.CDLL(str(folder / name))
    spec = importlib.util.spec_from_file_location("tensorrt", folder / "tensorrt.cp310-win_amd64.pyd")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules["tensorrt"] = module
    return module


class _Tensor:
    def __init__(self, builder, tensor):
        self.builder, self.tensor = builder, tensor

    def __add__(self, other):
        return self.builder.add(self, other)


class _Forward:
    """Stands in for a module while its own forward() runs, so that the order of the layers is
    read from the model itself. Every layer it asks for is added to the TensorRT network."""

    def __init__(self, builder, module):
        self.builder, self.module = builder, module

    def __getattr__(self, name):
        layer = getattr(self.module, name)
        return lambda value: self.builder.emit(layer, value)


class _Builder:
    def __init__(self, trt, network):
        self.trt, self.network = trt, network
        self.weights = []  # TensorRT does not copy them, so they have to stay until the build is done

    def constant(self, tensor):
        array = np.ascontiguousarray(tensor.detach().half().cpu().numpy())
        self.weights.append(array)
        return self.trt.Weights(array)

    def add(self, first, second):
        layer = self.network.add_elementwise(first.tensor, second.tensor, self.trt.ElementWiseOperation.SUM)
        return _Tensor(self, layer.get_output(0))

    def emit(self, module, value):
        trt, network = self.trt, self.network
        if isinstance(module, nn.Sequential):
            for layer in module:
                value = self.emit(layer, value)
            return value
        if isinstance(module, (nn.Conv2d, nn.ConvTranspose2d)):
            if module.groups != 1 or tuple(module.dilation) != (1, 1) or any(getattr(module, "output_padding", (0,))):
                raise NotImplementedError(str(module))
            add = network.add_convolution_nd if isinstance(module, nn.Conv2d) else network.add_deconvolution_nd
            layer = add(value.tensor, module.out_channels, module.kernel_size,
                        self.constant(module.weight), self.constant(module.bias))
            layer.stride_nd = module.stride
            layer.padding_nd = module.padding
        elif isinstance(module, nn.PReLU):
            shape = (1, module.num_parameters, 1, 1)
            slope = network.add_constant(shape, self.constant(module.weight.view(shape)))
            layer = network.add_parametric_relu(value.tensor, slope.get_output(0))
        elif isinstance(module, nn.PixelShuffle):
            r = module.upscale_factor
            b, c, h, w = value.tensor.shape
            split = network.add_shuffle(value.tensor)
            split.reshape_dims = (b, c // (r * r), r, r, h, w)
            split.second_transpose = trt.Permutation([0, 1, 4, 2, 5, 3])
            layer = network.add_shuffle(split.get_output(0))
            layer.reshape_dims = (b, c // (r * r), h * r, w * r)
        elif type(module).__module__.startswith("model."):
            return type(module).forward(_Forward(self, module), value)
        else:
            raise NotImplementedError(str(module))
        return _Tensor(self, layer.get_output(0))


def _build(trt, folder, model, shapes):
    # TensorRT asks for these by name only, which finds them once they are loaded.
    for library in folder.glob("nvinfer_builder_resource_*.dll"):
        ctypes.CDLL(str(library))
    builder = trt.Builder(trt.Logger(trt.Logger.ERROR))
    network = builder.create_network(1 << int(trt.NetworkDefinitionCreationFlag.STRONGLY_TYPED))
    layers = _Builder(trt, network)
    inputs = [_Tensor(layers, network.add_input(f"x{index}", trt.float16, shape))
              for index, shape in enumerate(shapes)]
    output = type(model).forward(_Forward(layers, model), *inputs).tensor
    output.name = "out"
    network.mark_output(output)
    config = builder.create_builder_config()
    config.builder_optimization_level = 1  # 9 s; the default takes 80 s and is 2 ms a frame faster
    data = builder.build_serialized_network(network, config)
    if data is None:
        raise RuntimeError("TensorRT could not build the network")
    return bytes(data)


class _Engine:
    def __init__(self, trt, data):
        self.engine = trt.Runtime(trt.Logger(trt.Logger.ERROR)).deserialize_cuda_engine(data)
        if self.engine is None:
            raise RuntimeError("TensorRT could not load the network")
        self.context = self.engine.create_execution_context()
        self.shape = tuple(self.engine.get_tensor_shape("out"))

    def __call__(self, inputs):
        inputs = [value.half().contiguous() for value in inputs]
        out = torch.empty(self.shape, dtype=torch.float16, device=inputs[0].device)
        for index, value in enumerate(inputs):
            self.context.set_tensor_address(f"x{index}", value.data_ptr())
        self.context.set_tensor_address("out", out.data_ptr())
        # The same stream as PyTorch, so everything stays in order without waiting.
        if not self.context.execute_async_v3(torch.cuda.current_stream().cuda_stream):
            raise RuntimeError("TensorRT could not run the network")
        return out


class TensorRTFusion:
    """Called like the network it replaces."""

    def __init__(self, model, folder):
        self.model, self.folder = model, Path(folder)
        self.trt = None
        self.weights_hash = hashlib.sha256()
        for name, value in sorted(model.state_dict().items()):
            self.weights_hash.update(name.encode() + value.cpu().numpy().tobytes())
        self.shapes = self.engine = None
        self.off = False
        self.calls_left = None  # None: not known, always use TensorRT
        self.warm = self.too_short = False
        self.model_seconds = {}  # time of one call in PyTorch, for each size

    def expect(self, calls):
        """How many calls are still to come, told at the start of each video."""
        self.calls_left, self.too_short = calls, False

    def _load_time_file(self):
        return self.folder / "prepared" / "load_seconds.txt"

    def _load_times(self):
        """The last two load times of this PC, in seconds."""
        try:
            return [float(value) for value in self._load_time_file().read_text().split()][-2:]
        except (OSError, ValueError):
            return []

    def _pays_off(self, shapes):
        times = self._load_times()
        # Once can be slow by chance, such as the first time after Windows has started. Preparing
        # a new size is worth it too: it is saved for the next videos.
        if len(times) < 2 or not self._saved_file(shapes).is_file():
            return True
        return self.calls_left * self.model_seconds[shapes] * TIME_SAVED > min(times)

    def _timed_model(self, inputs, shapes):
        torch.cuda.synchronize()
        start = time.perf_counter()
        result = self.model(*inputs)
        torch.cuda.synchronize()
        if self.warm:  # the first call of all also starts the graphics card up
            self.model_seconds[shapes] = time.perf_counter() - start
        self.warm = True
        return result

    def _saved_file(self, shapes):
        key = self.weights_hash.copy()
        gpu = torch.cuda.get_device_properties(torch.cuda.current_device())
        key.update(repr((BUILD, gpu.name, gpu.total_memory, shapes)).encode())
        return self.folder / "prepared" / f"{key.hexdigest()[:32]}.engine"

    def _prepare(self, inputs, shapes):
        """The engine for this size, checked against PyTorch before it is trusted."""
        self.engine = None  # frees the one for the previous size first
        saved = self._saved_file(shapes)
        expected = self.model(*inputs).float()
        torch.cuda.synchronize()
        # Before the minutes that preparing can take: TensorRT only makes the room smaller.
        room = self._check_room()
        start, building = time.perf_counter(), 0
        print("VFI_NOTICE loading TensorRT, this can take a minute", flush=True)
        self.trt = self.trt or load_tensorrt(self.folder)
        for reuse in (True, False):
            if reuse and not saved.is_file():
                continue
            try:
                if not reuse:
                    print("VFI_NOTICE preparing TensorRT for this video size, only needed once", flush=True)
                before = time.perf_counter()
                data = saved.read_bytes() if reuse else self._build_once(saved.with_suffix(".failed"), room, shapes)
                if not reuse:
                    building = time.perf_counter() - before
                engine = _Engine(self.trt, data)
                difference = float((engine(inputs).float() - expected).abs().mean())
                if not difference <= MAX_DIFFERENCE:  # also catches NaN
                    raise RuntimeError(f"TensorRT result is off by {difference:.4f}")
            except MemoryError:
                raise
            except Exception:
                if reuse:
                    continue  # damaged, or from another driver: prepare it again
                raise
            if not reuse:
                self._save(saved, data)
            else:
                os.utime(saved)
            try:
                times = [*self._load_times(), time.perf_counter() - start - building][-2:]
                self._load_time_file().write_text(" ".join(f"{value:.1f}" for value in times))
            except OSError:
                pass  # the next run goes by the usual time
            # After saving: with more free memory another time, nothing has to be prepared again.
            self._check_room()
            self.engine, self.shapes = engine, shapes
            print("VFI_NOTICE TensorRT is on", flush=True)
            return expected

    @staticmethod
    def _check_room():
        """The video memory this program can use, when it is enough for the rest of the model."""
        # The whole model has run once by now, so the peak is what PyTorch still needs. Without
        # that much room the job would run out of memory because of TensorRT.
        torch.cuda.empty_cache()
        room = torch.cuda.mem_get_info()[0] + torch.cuda.memory_reserved()
        if room < torch.cuda.max_memory_allocated() * 1.15:
            raise MemoryError("not enough free video memory for this video size")
        return room

    def _build_once(self, failed, room, shapes):
        """Builds the network, but after a failure only again with clearly more free memory."""
        try:
            tried = int(failed.read_text())
        except (OSError, ValueError):
            tried = 0
        if room < tried * 1.1:
            raise MemoryError("preparing this video size failed before with as much free video memory")
        try:
            return _build(self.trt, self.folder, self.model, shapes)
        except Exception:
            try:
                failed.parent.mkdir(exist_ok=True)
                failed.write_text(str(room))
            except OSError:
                pass  # the next run tries once more
            raise

    @staticmethod
    def _save(target, data):
        try:
            target.parent.mkdir(exist_ok=True)
            temporary = target.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_bytes(data)
            temporary.replace(target)
            for old in sorted(target.parent.glob("*.engine"), key=lambda path: path.stat().st_mtime)[:-MAX_SAVED]:
                old.unlink()
        except OSError as exc:
            print(f"VFI_NOTICE could not save the prepared TensorRT network: {exc}", flush=True)

    def __call__(self, *inputs):
        if self.calls_left is not None:
            self.calls_left -= 1
        if self.off or self.too_short:
            return self.model(*inputs)
        shapes = tuple(tuple(value.shape) for value in inputs)
        if shapes != self.shapes and self.calls_left is not None:
            if shapes not in self.model_seconds:
                return self._timed_model(inputs, shapes)
            if not self._pays_off(shapes):
                self.too_short = True
                print("VFI_NOTICE this video is too short to gain from TensorRT, going on without it", flush=True)
                return self.model(*inputs)
        try:
            if shapes != self.shapes:
                return self._prepare(inputs, shapes)
            return self.engine(inputs)
        except Exception as exc:
            self.off, self.engine = True, None
            torch.cuda.empty_cache()
            print(f"VFI_NOTICE TensorRT is not used: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}",
                  flush=True)
            return self.model(*inputs)


def accelerate(model, name="fusionnet"):
    """Hands a network of a loaded model to TensorRT when the app asks for it."""
    folder = os.environ.get(FOLDER_VARIABLE)
    if not folder:
        return
    try:
        setattr(model, name, TensorRTFusion(getattr(model, name), folder))
    except Exception as exc:
        print(f"VFI_NOTICE TensorRT is not used: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}", flush=True)
