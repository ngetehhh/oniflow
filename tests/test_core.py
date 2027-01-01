import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import anime_vfi as MODULE


class CoreTests(unittest.TestCase):
    def test_short_jobs_skip_the_slow_starting_amd_library(self):
        def chosen(*clips):
            MODULE.choose_amd_library([
                (MODULE.VideoInfo(w, h, 24, frames / 24, frames, "h264", "yuv420p", False, False), scale)
                for w, h, frames, scale in clips])
            return os.environ.get("ROCBLAS_USE_HIPBLASLT"), os.environ.get("TORCH_BLAS_PREFER_HIPBLASLT")

        with patch.dict(os.environ):
            self.assertEqual(chosen((1920, 1080, 24, 1.0)), ("0", "0"))
            self.assertEqual(chosen((1920, 1080, 240, 1.0)), (None, None))
            self.assertEqual(chosen((3840, 2160, 40, 0.5)), ("0", "0"))
            self.assertEqual(chosen(*[(1920, 1080, 24, 1.0)] * 3), (None, None))

    def test_parse_rate(self):
        self.assertAlmostEqual(MODULE.parse_rate("24000/1001"), 23.976023976, places=6)

    def test_auto_4k_uses_protected_motion_scale(self):
        self.assertEqual(MODULE.resolve_motion_scale(3840, 2160, 1.0, "auto"), 0.5)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto"), 1.0)
        self.assertEqual(MODULE.resolve_motion_scale(3840, 2160, 1.0, "full"), 1.0)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 10), 1.0)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 0.75, "auto", 10), 0.75)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 8), 1.0)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 6), 1.0)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 0.5, "auto", 6), 0.5)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 10, "extreme"), 0.25)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 8, "extreme"), 0.5)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 6, "extreme"), 0.5)
        self.assertEqual(MODULE.resolve_motion_scale(1920, 1080, 1.0, "auto", 4, "extreme"), 0.75)

    def test_render_template(self):
        result = MODULE.render_template(
            ["engine", "--input", "{input}", "--multi", "{multiplier}"],
            {"input": "a b.mkv", "multiplier": "2"},
        )
        self.assertEqual(result, ["engine", "--input", "a b.mkv", "--multi", "2"])

    def test_available_backends_detects_configured_pairs(self):
        config = {
            "gmfss_anime": {"command": ["python", "a.py"]},
            "gmfss_live_action": {"command": ["python", "b.py"]},
            "rife_anime": {"command": ["python", "c.py"]},
            "rife_live_action": {"command": ["python", "d.py"]},
        }
        self.assertEqual(MODULE.available_backends(config), ["gmfss", "rife"])
        self.assertEqual(MODULE.backend_label("gmfss"), "GMFSS")
        self.assertEqual(MODULE.backend_label("rife"), "RIFE")

    def test_render_template_rejects_unknown_placeholder(self):
        with self.assertRaises(MODULE.PipelineError):
            MODULE.render_template(["{unknown}"], {})

    def test_missing_bundled_python_falls_back_to_current_python(self):
        command = MODULE.resolve_engine_python(
            [str(ROOT / "work" / "missing-runtime" / "python.exe"), "inference_video.py"]
        )
        self.assertEqual(Path(command[0]).resolve(), Path(sys.executable).resolve())

    def test_parser_accepts_multiplier_ten(self):
        parser = MODULE.build_parser()
        args = parser.parse_args(
            [
                "run",
                str(ROOT / "anime_vfi.py"),
                "out.mkv",
                "--multiplier",
                "10",
                "--mode",
                "live-action",
                "--backend",
                "gmfss",
                "--slow-motion-factor",
                "8",
                "--uhd-mode",
                "memory",
                "--motion-profile",
                "extreme",
                "--throttle-ms",
                "15",
            ]
        )
        self.assertEqual(args.multiplier, 10)
        self.assertIsNone(args.fps)
        self.assertEqual(args.mode, "live-action")
        self.assertEqual(args.backend, "gmfss")
        self.assertEqual(args.scale, 1.0)
        self.assertEqual(args.slow_motion_factor, 8)
        self.assertEqual(args.uhd_mode, "memory")
        self.assertEqual(args.motion_profile, "extreme")
        self.assertEqual(args.throttle_ms, 15)

    def test_parser_accepts_batch_mode(self):
        parser = MODULE.build_parser()
        args = parser.parse_args(
            [
                "batch",
                str(ROOT / "config.json"),
                "--multiplier",
                "8",
                "--backend",
                "GMFSS",
                "--slow-motion-factor",
                "8",
                "--scale",
                "0.75",
            ]
        )
        self.assertEqual(args.command, "batch")
        self.assertEqual(args.multiplier, 8)
        self.assertEqual(args.backend, "GMFSS")
        self.assertEqual(args.slow_motion_factor, 8)
        self.assertEqual(args.scale, 0.75)

    def test_pipeline_forwards_throttle_to_gmfss(self):
        source = (ROOT / "anime_vfi.py").read_text(encoding="utf-8")
        self.assertIn('options.extend(["--throttle-ms", str(throttle_ms)])', source)

    def test_batch_mode_uses_one_engine_process(self):
        source = (ROOT / "anime_vfi.py").read_text(encoding="utf-8")
        engine = (ROOT / "work" / "GMFSS_Fortuna" / "inference_video.py").read_text(encoding="utf-8")
        gui = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertIn("def interpolate_gmfss_batch", source)
        self.assertIn("--batch-manifest", source)
        self.assertIn("VFI_BATCH_ITEM", engine)
        self.assertIn('"batch", str(manifest)', gui)

    def test_temporary_folders_of_stopped_jobs_are_removed(self):
        import os
        import tempfile

        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in (f"anime-vfi-job{gone.pid}-a", f"anime-vfi-job{os.getpid()}-b", "anime-vfi-kept-c", "other"):
                (root / name).mkdir()
                (root / name / "video.mp4").write_text("x")
            MODULE.remove_abandoned_temp(root)
            self.assertEqual(sorted(item.name for item in root.iterdir()),
                             sorted([f"anime-vfi-job{os.getpid()}-b", "anime-vfi-kept-c", "other"]))

    def test_stopped_batch_keeps_finished_clips(self):
        """The engine stops during clip 3: clips 1 and 2 are already saved."""
        import tempfile
        from unittest.mock import patch

        info = MODULE.VideoInfo(640, 360, 24.0, 1.0, 24, "h264", "yuv420p", False, False)
        config = {"gmfss_anime": {"command": ["python", "engine.py", "--output", "{output}"]}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            jobs = [(root / f"{n}.mp4", root / f"{n}-out.mp4", 48.0) for n in (1, 2, 3, 4)]

            def engine(command, capture=False, cwd=None, on_line=None):
                items = json.loads(Path(command[command.index("--batch-manifest") + 1]).read_text(encoding="utf-8"))
                first = int(command[command.index("--batch-start") + 1])
                for number, item in enumerate(items[first - 1:], first):
                    on_line(f"VFI_BATCH_ITEM {number} {len(items)}\n")
                    if number == 3:
                        raise subprocess.CalledProcessError(1, command)
                    Path(item["output"]).write_text(f"clip {number}")

            with patch.object(MODULE, "probe_video", return_value=info), \
                 patch.object(MODULE, "validate_engine_command"), \
                 patch.object(MODULE, "run_command", engine), \
                 patch.object(MODULE, "interpolate_gmfss", side_effect=MODULE.PipelineError("damaged")) as alone, \
                 patch.object(MODULE, "mux_final", lambda silent, source, output, *rest: output.write_text(silent.read_text())):
                with self.assertRaisesRegex(MODULE.PipelineError, "^3.mp4: damaged$"):
                    MODULE.interpolate_gmfss_batch(jobs, config, "gmfss", "anime", 1.0, None, None, root / "tmp",
                                                   False, 1, "auto", 0, "standard")
            self.assertEqual([output.read_text() if output.exists() else None for _, output, _ in jobs],
                             ["clip 1", "clip 2", None, "clip 4"])
            self.assertEqual([call.args[0].name for call in alone.call_args_list], ["3.mp4"])

    def test_the_video_is_found_and_measured_as_players_show_it(self):
        cover = {"index": 0, "codec_type": "video", "codec_name": "mjpeg", "width": 300, "height": 300,
                 "disposition": {"attached_pic": 1}}
        phone = {"index": 1, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,
                 "avg_frame_rate": "30/1", "duration": "2", "start_time": "0.5", "sample_aspect_ratio": "4:3",
                 "side_data_list": [{"rotation": -90}]}
        found = json.dumps({"streams": [cover, phone], "format": {"start_time": "0.0"}})
        with patch.object(MODULE, "require_tool", return_value="ffprobe"), \
                patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0, stdout=found)):
            info = MODULE.probe_video(Path("phone.mp4"))
        self.assertEqual((info.stream_index, info.width, info.height, info.pixel_shape, info.start_offset),
                         (1, 1080, 1920, "3:4", 0.5))

    def test_mux_keeps_every_slow_motion_frame_and_the_sound_in_time(self):
        source = MODULE.VideoInfo(720, 480, 24.0, 1.0, 24, "h264", "yuv420p", True, True,
                                  pixel_shape="32:27", start_offset=0.5, subtitle_codecs=("ass", "mov_text"))
        silent = MODULE.VideoInfo(720, 480, 96.0, 1.0, 96, "hevc", "yuv420p", False, False)
        with patch.object(MODULE, "run_command") as run, patch.object(MODULE, "probe_video", return_value=silent), \
                patch.object(MODULE, "require_tool", return_value="ffmpeg"):
            config = {"encoder": {"codec": "av1_nvenc"}, "audio": {}}
            MODULE.mux_final(Path("silent.mp4"), Path(__file__), Path("out.mkv"), config, 2, source)
            MODULE.mux_final(Path("silent.mp4"), Path(__file__), Path("out.mkv"), config, 1, source)
        slow, normal = (call.args[0] for call in run.call_args_list)
        self.assertEqual(slow[slow.index("-r") + 1], "48/1")
        self.assertEqual(slow[slow.index("-filter:v") + 1], "setsar=32/27,setpts=2*PTS")
        self.assertEqual(normal[normal.index("-ss") + 1:normal.index("-ss") + 4], ["0.500000", "-i", __file__])
        self.assertEqual(normal[normal.index("-c:s:1") + 1], "srt")

    def test_atempo_filter_supports_ten_times_slow_motion(self):
        self.assertEqual(MODULE.atempo_filter(0.1), "atempo=0.5,atempo=0.5,atempo=0.5,atempo=0.8")

    def test_clip_ends_on_last_real_frame(self):
        engine = (ROOT / "work" / "GMFSS_Fortuna" / "inference_video.py").read_text(encoding="utf-8")
        override = (ROOT / "patches" / "GMFSS_Fortuna" / "inference_video.py").read_text(encoding="utf-8")
        for source in (engine, override):
            self.assertNotIn("for _ in range(args.multi - 1):", source)

    def test_mux_keeps_video_length_when_audio_is_shorter(self):
        pipeline = (ROOT / "anime_vfi.py").read_text(encoding="utf-8")
        self.assertNotIn('"-shortest"', pipeline)
        self.assertIn('"-t", f"{video_duration:.6f}"', pipeline)

    def test_full_graphics_memory_is_tried_at_lower_scale_then_at_half_size(self):
        full = MODULE.VideoInfo(1080, 1922, 30.0, 1.0, 30, "h264", "yuv420p", False, False)
        half = MODULE.replace(full, width=540, height=960)
        template = ["python", "inference_video.py", "--output", "{output}", "--scale", "{scale}", "--amp"]
        said = "ERROR: torch.OutOfMemoryError: CUDA out of memory."

        def tries(folder, enough=lambda command: False, upscale=1):
            used = []

            def engine(command, cwd=None):
                self.assertEqual(command[command.index("--throttle-ms") + 1], "5")
                self.assertIn("--amp", command)
                used.append((command[command.index("--scale") + 1], "--half-size" in command))
                if not enough(command):
                    raise subprocess.CalledProcessError(1, command, output=said)
                Path(command[command.index("--output") + 1]).write_text("video")

            def mux(silent, source, output, config, slow, info):
                output.write_text("final")
                used.append((info.width, info.height))

            with patch.object(MODULE, "probe_video", side_effect=lambda path: half if "silent" in path.name else full), \
                    patch.object(MODULE, "validate_engine_command"), patch.object(MODULE, "run_command", engine), \
                    patch.object(MODULE, "mux_final", mux), \
                    patch.object(MODULE, "upscale", side_effect=lambda video, info, *_: (video, info)) as enlarge:
                try:
                    MODULE.interpolate_gmfss(Path("in.mp4"), Path(folder) / "out.mp4", 60.0, {"gmfss_anime": {"command": template}},
                                             "gmfss", "anime", 1.0, None, None, Path(folder), False, 1, "auto", 5, "standard",
                                             "off", upscale)
                finally:
                    if enlarge.called:
                        self.assertEqual(enlarge.call_args[0][1], half)
            return used

        with tempfile.TemporaryDirectory() as folder:
            order = [("1.0", False), ("0.5", False), ("1.0", True)]
            self.assertEqual(tries(folder, lambda command: "--half-size" in command), [*order, (1080, 1922)])
            self.assertEqual(tries(folder, lambda command: "--half-size" in command, 2), [*order, (2160, 3844)])
            with self.assertRaisesRegex(MODULE.PipelineError, "enough memory for 1080x1922"):
                tries(folder)

    def test_h264_is_8_bit_and_software_encoders_come_last(self):
        info = MODULE.VideoInfo(1920, 1080, 480.0, 1.0, 480, "hevc", "yuv420p", False, False)
        config = {"encoder": {"codec": "h264_nvenc", "pixel_format": "p010le", "cq": 14}, "audio": {}}
        commands = []

        def refuse(command, **_):
            commands.append(command)
            raise subprocess.CalledProcessError(1, command, output="Error while opening encoder")

        with patch.object(MODULE, "run_command", refuse), patch.object(MODULE, "probe_video", return_value=info), \
                patch.object(MODULE, "require_tool", return_value="ffmpeg"), \
                patch.object(MODULE, "nvidia_driver_present", return_value=True):
            with self.assertRaises((subprocess.CalledProcessError, MODULE.PipelineError)):
                MODULE.mux_final(Path("silent.mp4"), Path("source.mov"), Path("out.mp4"), config)
        used = [(c[c.index("-c:v") + 1], c[c.index("-pix_fmt") + 1]) for c in commands]
        self.assertEqual(used, [("h264_nvenc", "yuv420p"), ("h264_amf", "yuv420p"), ("h264_mf", "nv12"),
                                ("libopenh264", "yuv420p")])
        for command in commands:  # keyframes close together, or editors jump slowly in the clip
            self.assertEqual(command[command.index("-g") + 1], "16")

    def test_ntsc_rates_are_written_as_exact_fractions(self):
        self.assertEqual(MODULE.exact_rate(24000 / 1001 * 8), "192000/1001")
        self.assertEqual(MODULE.exact_rate(191.808192), "192000/1001")
        self.assertEqual(MODULE.exact_rate(59.94005994), "60000/1001")
        self.assertEqual(MODULE.exact_rate(60.0), "60/1")
        self.assertEqual(MODULE.exact_rate(12.5), "25/2")
        engine = (ROOT / "work" / "GMFSS_Fortuna" / "engine_video.py").read_text(encoding="utf-8")
        self.assertIn('"-r", exact_rate(fps)', engine)

    def test_any_target_fps_is_accepted(self):
        self.assertEqual(MODULE.engine_multiplier(24000 / 1001, 48000 / 1001), 2)
        self.assertEqual(MODULE.engine_multiplier(23.976, 191.808), 8)
        self.assertEqual(MODULE.engine_multiplier(24000 / 1001, 60.0), 3)
        self.assertEqual(MODULE.engine_multiplier(24.0, 30.0), 2)
        self.assertEqual(MODULE.engine_multiplier(30.0, 144.0), 5)

    def test_scene_cut_rule_separates_cuts_from_fast_motion(self):
        import ast
        engine = (ROOT / "work" / "GMFSS_Fortuna" / "engine_video.py").read_text(encoding="utf-8")
        tree = ast.parse(engine)
        wanted = [node for node in tree.body
                  if isinstance(node, ast.FunctionDef) and node.name == "is_scene_cut"
                  or isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SCENE_COLOR_CHANGE"]
        namespace = {}
        exec(compile(ast.Module(body=wanted, type_ignores=[]), "engine", "exec"), namespace)
        is_scene_cut = namespace["is_scene_cut"]
        # (motion-compensated difference, colour change) measured on an anime episode
        cuts = [(0.149, 0.312), (0.1, 0.444), (0.21, 0.398), (0.167, 0.174), (0.122, 0.481)]
        fast_motion = [(0.106, 0.308), (0.1, 0.167), (0.084, 0.177), (0.079, 0.095), (0.076, 0.348)]
        for motion, colour in cuts:
            self.assertTrue(is_scene_cut(motion, colour, 0.12), (motion, colour))
        for motion, colour in fast_motion:
            self.assertFalse(is_scene_cut(motion, colour, 0.12), (motion, colour))

    def test_odd_resolution_rounds_down_to_even(self):
        def info(width, height):
            return MODULE.VideoInfo(width, height, 30.0, 1.0, 30, "h264", "yuv444p", False, False)

        self.assertEqual(MODULE.video_size(info(853, 481)), (852, 480))
        self.assertEqual(MODULE.video_size(info(1920, 1080)), (1920, 1080))
        MODULE.check_engine_resolution(info(852, 480), info(853, 481))
        with self.assertRaises(MODULE.PipelineError):
            MODULE.check_engine_resolution(info(853, 481), info(853, 481))



if __name__ == "__main__":
    unittest.main()
