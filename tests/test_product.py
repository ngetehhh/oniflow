import sys
import contextlib
import ctypes
import io
import shutil
import struct
import subprocess
import tarfile
import tempfile
import unittest
import os
import json
import hashlib
import inspect
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import anime_vfi
import anime_vfi_gui
import onicaption
import activation_server
import release_audit
import offline_license
import runtime_security


class ProductTests(unittest.TestCase):
    def update_app(self):
        """The real update methods on a bare app whose Settings window can be closed."""
        class App(anime_vfi_gui.AnimeVfiPro):
            def __init__(self):
                self.root, self.status, self.logs = MagicMock(), MagicMock(), []

            def _log(self, message):
                self.logs.append(message)

            def _write_patch_updater_script(self):
                return Path("apply.ps1")
        return App()

    def run_patch_update(self, settings_open, shell_result):
        app, settings = self.update_app(), MagicMock()
        settings.winfo_exists.return_value = settings_open
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(anime_vfi_gui, "APP_DATA_ROOT", Path(folder)), \
                patch.object(anime_vfi_gui, "messagebox") as boxes, \
                patch.object(anime_vfi_gui.ctypes, "windll") as windll:
            windll.shell32.ShellExecuteW.return_value = shell_result
            app._start_update(Path(folder) / "patch.zip", {"update_kind": "patch"}, settings)
            return app, settings, boxes, windll.shell32.ShellExecuteW

    def test_update_is_installed_when_settings_was_closed_during_the_download(self):
        for settings_open in (True, False):
            app, settings, boxes, launch = self.run_patch_update(settings_open, 42)
            launch.assert_called_once()
            self.assertIs(boxes.showinfo.call_args.kwargs["parent"], settings if settings_open else app.root)
            app.root.after.assert_called_once_with(1000, app.root.destroy)

    def test_update_refused_by_windows_is_reported_and_keeps_oniflow_open(self):
        app, _, boxes, _ = self.run_patch_update(False, 5)
        boxes.showerror.assert_called_once()
        self.assertIn("permission was not given", boxes.showerror.call_args.args[1])
        app.root.after.assert_not_called()

    def test_product_documents_exist(self):
        for name in (
            "VERSION",
            "HELP.md",
            "EULA.md",
            "PRIVACY.md",
            "THIRD_PARTY_NOTICES.md",
            "UPDATE_POLICY.md",
            "DISTRIBUTION_SECURITY.md",
            "RELEASE_CHECKLIST.md",
        ):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_release_build_copies_runtime_documents_to_distribution_root(self):
        script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        for name in (
            "HELP.md",
            "EULA.md",
            "PRIVACY.md",
            "THIRD_PARTY_NOTICES.md",
            "UPDATE_POLICY.md",
            "DISTRIBUTION_SECURITY.md",
            "RELEASE_CHECKLIST.md",
        ):
            self.assertIn(f'"{name}"', script)
        self.assertIn('"activation_config.json"', script)
        self.assertIn('"update_config.json"', script)

    def test_default_product_safety_settings(self):
        settings = anime_vfi_gui.DEFAULT_SETTINGS
        self.assertTrue(settings["mixed_precision"])
        self.assertEqual(settings["uhd_mode"], "Auto (Recommended)")
        self.assertEqual(settings["gpu_usage_limit"], "100%")
        self.assertNotIn("default_profile", settings)  # one model serves anime and live action
        self.assertEqual(settings["default_backend"], "GMFSS")
        self.assertEqual(settings["default_multiplier"], "2x")
        self.assertEqual(settings["default_interpolation_quality"], "Normal")
        self.assertEqual(settings["default_output_format"], "MP4")
        self.assertEqual(settings["default_slow_motion"], "Off")
        self.assertTrue(settings["auto_check_updates"])
        self.assertEqual(settings["update_check_interval_hours"], 24)

    def test_mov_is_prores_and_the_removed_alpha_choice_becomes_mov(self):
        settings = dict(anime_vfi_gui.DEFAULT_SETTINGS)
        encoder = anime_vfi_gui.build_runtime_config(settings, "MOV", [])["encoder"]
        self.assertEqual((encoder["codec"], encoder["profile"], encoder["pixel_format"]), ("prores_ks", "3", "yuv422p10le"))
        self.assertEqual(anime_vfi_gui.output_extension("MOV"), "mov")
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "user_settings.json"
            saved.write_text(json.dumps({"default_output_format": "MOV with Alpha"}), encoding="utf-8")
            with patch.object(anime_vfi_gui, "SETTINGS_PATH", saved):
                self.assertEqual(anime_vfi_gui.load_settings()["default_output_format"], "MOV")

    def test_settings_are_saved_while_another_program_has_the_file_open(self):
        real = Path.replace
        refusals = [PermissionError(13, "in use"), PermissionError(13, "in use")]

        def busy_at_first(path, target):
            if refusals:
                raise refusals.pop()
            return real(path, target)

        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "user_settings.json"
            with patch.object(anime_vfi_gui, "SETTINGS_PATH", saved), \
                    patch.object(anime_vfi_gui, "APP_DATA_ROOT", Path(folder)), \
                    patch.object(Path, "replace", busy_at_first):
                anime_vfi_gui.save_settings_file({"video_codec": "HEVC"})
            self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), {"video_codec": "HEVC"})
            self.assertEqual(os.listdir(folder), ["user_settings.json"])

    def test_update_manifest_helpers(self):
        self.assertTrue(anime_vfi_gui.update_is_newer("0.9.3-beta", "0.9.2-beta"))
        self.assertFalse(anime_vfi_gui.update_is_newer("0.9.2-beta", "0.9.2-beta"))
        self.assertEqual(anime_vfi_gui.version_key("v1.2.3-beta"), (1, 2, 3))
        source = inspect.getsource(anime_vfi_gui.AnimeVfiPro.check_for_updates)
        self.assertIn("_check_for_updates_worker", source)
        gui = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertIn("_maybe_auto_check_for_updates", gui)
        self.assertIn('"Check for updates automatically"', gui)
        self.assertIn("automatic: bool = False", gui)
        self.assertIn("UPDATE_REQUEST_HEADERS", gui)
        self.assertIn("friendly_update_error", gui)
        self.assertIn("progress_callback", gui)
        self.assertIn('"update_progress"', gui)
        self.assertIn("fetch_github_release_update", gui)
        self.assertIn('"release_api_url"', gui)
        self.assertNotIn('"turbo_mode"', gui)
        self.assertNotIn('command.append("--turbo")', gui)
        self.assertNotIn('add_argument("--turbo"', (ROOT / "anime_vfi.py").read_text(encoding="utf-8"))
        self.assertIn('text=f"v{APP_VERSION}"', gui)
        self.assertIn("download_update_patch", gui)
        self.assertIn("_launch_patch_updater", gui)
        self.assertIn("ShellExecuteW", gui)
        self.assertIn("patch-request.json", gui)
        self.assertIn("-RequestPath", gui)
        self.assertTrue((ROOT / "build_patch.ps1").is_file())

    def test_manifest_offers_the_patch_for_the_running_version(self):
        manifest = json.loads((ROOT / "update.json").read_text(encoding="utf-8-sig"))
        latest = manifest["latest_version"]
        offered = {entry["from_version"] for entry in manifest["patches"]}
        self.assertEqual(manifest["patch"]["from_version"], manifest["patches"][0]["from_version"])
        for version in offered:
            update = anime_vfi_gui.update_from_manifest(manifest, version)
            self.assertEqual(update["update_kind"], "patch")
            self.assertIn(f"Oniflow-Patch-{version}-to-{latest}.zip", update["patch_url"])
        full = anime_vfi_gui.update_from_manifest(manifest, "0.9.1-beta")
        self.assertNotIn("update_kind", full)
        self.assertTrue(full["download_url"].endswith(f"Oniflow-Setup-{latest}.exe"))

        # Older manifests with only the single "patch" entry still work.
        legacy = {key: value for key, value in manifest.items() if key != "patches"}
        self.assertEqual(anime_vfi_gui.update_from_manifest(legacy, manifest["patch"]["from_version"])["update_kind"], "patch")

    def test_patch_asset_matching_and_zip_validation(self):
        assets = [
            {"name": "Oniflow-Setup-0.9.9-beta.exe"},
            {"name": "Oniflow-Patch-0.9.8-beta-to-0.9.9-beta.zip", "digest": "sha256:abc"},
        ]
        patch = anime_vfi_gui.compatible_patch_asset(assets, "0.9.8-beta", "0.9.9-beta")
        self.assertIsNotNone(patch)
        self.assertIsNone(anime_vfi_gui.compatible_patch_asset(assets, "0.9.7-beta", "0.9.9-beta"))

        with tempfile.TemporaryDirectory() as directory:
            safe_zip = Path(directory) / "safe.zip"
            with zipfile.ZipFile(safe_zip, "w") as archive:
                archive.writestr("update_config.json", "{}")
            anime_vfi_gui.validate_update_zip(safe_zip)

            unsafe_zip = Path(directory) / "unsafe.zip"
            with zipfile.ZipFile(unsafe_zip, "w") as archive:
                archive.writestr("../escape.txt", "bad")
            with self.assertRaises(ValueError):
                anime_vfi_gui.validate_update_zip(unsafe_zip)

    def test_job_defaults_are_available_and_applied(self):
        source = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertIn('"Job Defaults"', source)
        self.assertIn('self._apply_job_defaults()', source)
        self.assertNotIn("INTERPOLATION PROFILE", source)
        self.assertNotIn('"Human"', source)
        self.assertIn('self.model_name = ctk.StringVar(value=default_backend_label)', source)
        self.assertIn('"default_backend"', source)

    def test_resolution_policy_preserves_output_size(self):
        self.assertEqual(anime_vfi.resolve_motion_scale(3840, 2160, 1.0, "auto"), 0.5)

    def test_friendly_error_mapping(self):
        message = anime_vfi_gui.AnimeVfiPro._friendly_error("CUDA out of memory")
        self.assertIn("VRAM", message)

    def test_engine_command_rejects_arbitrary_executable(self):
        with self.assertRaises(anime_vfi.PipelineError):
            anime_vfi.validate_engine_command(["powershell.exe", "malware.ps1"], ROOT)

    def test_release_audit_rejects_private_paths_and_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            username = os.environ.get("USERNAME", "user")
            (root / "settings.cfg").write_text(f"home=C:\\Users\\{username}\\Videos", encoding="utf-8")
            (root / "session.log").write_text("private log", encoding="utf-8")
            findings = release_audit.audit(root)
        self.assertTrue(any("private Windows user path" in finding for finding in findings))
        self.assertTrue(any("forbidden release file" in finding for finding in findings))

    def test_inference_backend_uses_safe_model_loading_and_no_shell_commands(self):
        backend = (ROOT / "work" / "GMFSS_Fortuna")
        inference = (backend / "inference_video.py").read_text(encoding="utf-8")
        override = (ROOT / "patches" / "GMFSS_Fortuna" / "inference_video.py").read_text(encoding="utf-8")
        video = (backend / "engine_video.py").read_text(encoding="utf-8")
        setup = (ROOT / "setup_gmfss.ps1").read_text(encoding="utf-8")
        union = (backend / "model" / "GMFSS_infer_u.py").read_text(encoding="utf-8")
        base = (backend / "model" / "GMFSS_infer_b.py").read_text(encoding="utf-8")
        self.assertNotIn("os.system(", inference)
        self.assertIn('os.environ["PATH"] = str(TOOLS_DIR)', video)
        self.assertIn('FFMPEG_EXE if FFMPEG_EXE.is_file() else "ffmpeg"', inference)
        self.assertIn("--object-protection", inference)
        self.assertIn("--object-protection", override)
        self.assertIn("default=False, help='experimental: preserve fast moving objects", inference)
        self.assertIn("default=False, help='experimental: preserve fast moving objects", override)
        self.assertIn("build_object_protection_mask", inference)
        self.assertIn("build_object_protection_mask", override)
        self.assertIn("protect_interpolated_object", inference)
        self.assertIn("protect_interpolated_object", override)
        self.assertIn('"patches\\GMFSS_Fortuna"', setup)
        for name in ("inference_video.py", "engine_video.py", "rife_vulkan.py", "upscale_vulkan.py", "model/softsplat.py",
                     "model/softsplat_select.py", "model/RIFE_infer.py", "model/GMFSS_infer_u.py",
                     "model/gmflow/gmflow.py", "model/gmflow/matching.py", "model/gmflow/transformer.py",
                     "model/gmflow/utils.py", "model/tensorrt_fusion.py", "model/upscale_cuda.py"):
            tracked = ROOT / "patches" / "GMFSS_Fortuna" / name
            self.assertEqual(tracked.read_bytes(), (backend / name).read_bytes(), name)
        self.assertIn("weights_only=True", union)
        self.assertIn("weights_only=True", base)

    def test_pause_stops_the_whole_process_tree(self):
        import subprocess
        import time

        with tempfile.TemporaryDirectory() as folder:
            counter = Path(folder) / "count.txt"
            child = f"import time\nwhile True:\n    open({str(counter)!r}, 'a').write('x'); time.sleep(0.02)"
            parent = subprocess.Popen(
                [sys.executable, "-c", f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"]
            )

            def written() -> int:
                before = counter.stat().st_size if counter.exists() else 0
                time.sleep(0.4)
                return (counter.stat().st_size if counter.exists() else 0) - before

            try:
                for _ in range(20):
                    if written():
                        break
                anime_vfi_gui.suspend_process_tree(parent.pid, True)
                time.sleep(0.1)
                self.assertEqual(written(), 0)
                anime_vfi_gui.suspend_process_tree(parent.pid, False)
                self.assertGreater(written(), 0)
            finally:
                subprocess.run(["taskkill", "/PID", str(parent.pid), "/T", "/F"], capture_output=True)
                parent.wait()

    def test_rife_vulkan_runs_without_pytorch(self):
        import ast

        backend = ROOT / "work" / "GMFSS_Fortuna"
        for name in ("rife_vulkan.py", "upscale_vulkan.py", "engine_video.py"):
            for node in ast.walk(ast.parse((backend / name).read_text(encoding="utf-8"))):
                names = [item.name for item in node.names] if isinstance(node, ast.Import) else (
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                self.assertFalse([item for item in names if item.split(".")[0] == "torch"], name)
        config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        with patch.object(anime_vfi, "torch_installed", return_value=True):
            self.assertEqual(anime_vfi.available_backends(config), ["gmfss", "rife425", "rife46", "rife46vulkan"])
        with patch.object(anime_vfi, "torch_installed", return_value=False):
            self.assertEqual(anime_vfi.available_backends(config), ["rife46vulkan"])
        self.assertEqual(anime_vfi_gui.split_model_label("RIFE 4.6 Vulkan"), ("RIFE", "4.6 Vulkan"))
        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn("ChosenBuild := 'vulkan'", installer)

    def test_release_build_excludes_git_metadata(self):
        script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn('"__pycache__"', script)
        self.assertIn("work\\python-runtime", script)
        self.assertIn("oniflow_launcher.py", script)
        self.assertIn('release\\Oniflow', script)

    def test_launcher_uses_portable_pythonw(self):
        launcher = (ROOT / "oniflow_launcher.py").read_text(encoding="utf-8")
        self.assertIn('"pythonw.exe"', launcher)
        self.assertIn('"anime_vfi_gui.pyc"', launcher)

    def test_brand_assets_and_release_icon_exist(self):
        self.assertTrue((ROOT / "assets" / "oniflow-logo.png").is_file())
        self.assertTrue((ROOT / "assets" / "oniflow.ico").is_file())
        build_script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("--icon $IconPath $LauncherSource", build_script)

    def test_settings_are_saved_to_user_data_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            app_data = Path(directory) / "Oniflow"
            settings_path = app_data / "user_settings.json"
            with patch.object(anime_vfi_gui, "APP_DATA_ROOT", app_data), patch.object(
                anime_vfi_gui, "SETTINGS_PATH", settings_path
            ):
                anime_vfi_gui.AnimeVfiPro._save_settings_file({"mixed_precision": False})
                saved = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertFalse(saved["mixed_precision"])

    def test_old_scene_threshold_and_frame_rate_settings_are_migrated(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "user_settings.json"
            settings_path.write_text(
                json.dumps({"scene_threshold": 0.32, "default_multiplier": "60 fps"}), encoding="utf-8"
            )
            with patch.object(anime_vfi_gui, "SETTINGS_PATH", settings_path):
                settings = anime_vfi_gui.AnimeVfiPro._load_settings()
            settings_path.write_text(json.dumps({"scene_threshold": 0.2}), encoding="utf-8")
            with patch.object(anime_vfi_gui, "SETTINGS_PATH", settings_path):
                custom = anime_vfi_gui.AnimeVfiPro._load_settings()
        self.assertEqual(settings["scene_threshold"], 0.12)
        self.assertEqual(settings["default_multiplier"], "2x")
        self.assertEqual(custom["scene_threshold"], 0.2)

    def test_runtime_config_is_written_to_user_data(self):
        with tempfile.TemporaryDirectory() as directory:
            app_data = Path(directory) / "Oniflow"
            app = object.__new__(anime_vfi_gui.AnimeVfiPro)
            app.settings = dict(anime_vfi_gui.DEFAULT_SETTINGS)
            app.device_caps = {"encoders": ["AV1", "HEVC", "H.264"]}
            with patch.object(anime_vfi_gui, "APP_DATA_ROOT", app_data):
                runtime_config = app._write_runtime_config()
        self.assertEqual(runtime_config, app_data / "runtime-config.json")
        self.assertNotEqual(runtime_config.parent, ROOT / "work")

    def test_start_reports_job_preparation_errors(self):
        source = inspect.getsource(anime_vfi_gui.AnimeVfiPro.start)
        self.assertIn("Job preparation failed", source)
        self.assertIn('"Cannot Start Processing"', source)

    def test_all_windows_use_brand_icon_and_main_window_accepts_global_drop(self):
        source = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("self._apply_window_icon(window)"), 3)
        self.assertIn("def _register_main_drop_targets", source)
        self.assertIn('widget.dnd_bind("<<Drop>>", self.handle_drop)', source)

    def test_device_check_runs_outside_ui_thread(self):
        source = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertIn("threading.Thread(target=self._startup_device_check, daemon=True).start()", source)
        self.assertIn("threading.Thread(target=self._update_gpu, daemon=True).start()", source)
        self.assertIn('self.events.put(("device"', source)
        self.assertIn('self.events.put(("gpu"', source)

    def test_access_codes_and_daily_quota_are_disabled_but_retained(self):
        source = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertFalse(anime_vfi_gui.ACCESS_FEATURE_ENABLED)
        self.assertEqual(anime_vfi_gui.FREE_DAILY_CLIP_LIMIT, 15)
        self.assertIn("Subscribe (Coming Soon)", source)
        self.assertIn("Redeem Code", source)
        self.assertIn("if ACCESS_FEATURE_ENABLED:", source)
        self.assertIn("if not ACCESS_FEATURE_ENABLED:", source)

    def test_offline_license_is_required_and_private_key_is_not_released(self):
        source = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        build_script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        self.assertTrue(anime_vfi_gui.OFFLINE_LICENSE_REQUIRED)
        self.assertIn("offline_license.py", build_script)
        self.assertIn("offline-license-public.json", build_script)
        self.assertNotIn("offline-license-private.json", build_script)
        self.assertNotIn("offline_license_admin.py", build_script)

    def test_offline_license_device_id_is_stable(self):
        self.assertEqual(offline_license.device_id(), offline_license.device_id())
        self.assertRegex(offline_license.device_id(), r"^[0-9A-F]{8}(?:-[0-9A-F]{8}){3}$")

    def test_owner_license_tools_stay_private(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for name in (
            "Buat Lisensi Oniflow.vbs",
            "buat_kunci_offline_license.ps1",
            "buat_offline_license.ps1",
            "integrity_admin.py",
            "offline_license_admin.py",
            "offline_license_gui.py",
        ):
            self.assertIn(name, gitignore)
        build_script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        self.assertNotIn("offline_license_admin.py", build_script)
        self.assertNotIn("offline_license_gui.py", build_script)
        self.assertNotIn("Buat Lisensi Oniflow.vbs", build_script)

    def test_offline_license_verification_and_device_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public_key = root / "public.json"
            license_path = root / "license.json"
            public_key.write_text("{}", encoding="utf-8")
            license_path.write_text(
                json.dumps(
                    {
                        "payload": {
                            "product": "Oniflow",
                            "license_id": "TEST",
                            "licensed_to": "Test User",
                            "device_id": "AAAAAAAA-BBBBBBBB-CCCCCCCC-DDDDDDDD",
                            "issued_at": "2026-01-01T00:00:00+00:00",
                            "expires_at": "",
                        },
                        "signature": "AA==",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(offline_license, "public_key_is_trusted", return_value=True), patch.object(
                offline_license, "_rsa_verify", return_value=True
            ):
                valid, _, payload = offline_license.verify_license(
                    license_path,
                    public_key,
                    "AAAAAAAA-BBBBBBBB-CCCCCCCC-DDDDDDDD",
                )
                wrong_device, _, _ = offline_license.verify_license(
                    license_path,
                    public_key,
                    "11111111-22222222-33333333-44444444",
                )
        self.assertTrue(valid)
        self.assertEqual(payload["licensed_to"], "Test User")
        self.assertFalse(wrong_device)

    def test_offline_public_key_is_pinned(self):
        self.assertTrue(offline_license.public_key_is_trusted(ROOT / "assets" / "offline-license-public.json"))
        with tempfile.TemporaryDirectory() as directory:
            modified = Path(directory) / "public.json"
            modified.write_text("{}", encoding="utf-8")
            self.assertFalse(offline_license.public_key_is_trusted(modified))

    def test_signed_integrity_manifest_detects_modified_files(self):
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory)
            protected_files = (
                "Oniflow.exe",
                "anime_vfi.pyc",
                "assets/offline-license-public.json",
            )
            file_hashes = {}
            for relative in protected_files:
                path = release / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if relative == "assets/offline-license-public.json":
                    path.write_bytes((ROOT / "assets" / "offline-license-public.json").read_bytes())
                else:
                    path.write_text(f"protected:{relative}", encoding="utf-8")
                file_hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest().upper()
            manifest = {
                "payload": {
                    "product": "Oniflow",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "files": file_hashes,
                },
                "signature": "AA==",
            }
            (release / "integrity-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(runtime_security, "public_key_is_trusted", return_value=True), patch.object(
                runtime_security, "_rsa_verify", return_value=True
            ):
                valid, _ = runtime_security.verify_integrity(release, require_manifest=True)
                (release / "anime_vfi.pyc").write_text("modified", encoding="utf-8")
                modified_valid, modified_message = runtime_security.verify_integrity(release, require_manifest=True)
        self.assertTrue(valid)
        self.assertFalse(modified_valid)
        self.assertIn("modified", modified_message)

    def test_launcher_and_pipeline_enforce_runtime_security(self):
        launcher = (ROOT / "oniflow_launcher.py").read_text(encoding="utf-8")
        pipeline = (ROOT / "anime_vfi.py").read_text(encoding="utf-8")
        gui = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertIn("verify_integrity", launcher)
        self.assertNotIn("require_runtime_access", launcher)
        self.assertIn("verify_runtime_access", pipeline)
        self.assertIn("verify_runtime_access", gui)
        self.assertIn("integrity_admin.py", (ROOT / "build_release.ps1").read_text(encoding="utf-8"))
        self.assertIn("Owner-only integrity_admin.py is missing", (ROOT / "build_release.ps1").read_text(encoding="utf-8"))
        self.assertIn("py_compile.compile", (ROOT / "build_release.ps1").read_text(encoding="utf-8"))

    def test_launcher_allows_offline_license_import_screen(self):
        launcher = (ROOT / "oniflow_launcher.py").read_text(encoding="utf-8")
        gui = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertNotIn("verify_runtime_access", launcher)
        self.assertIn('"__compiled__" in globals()', launcher)
        self.assertIn("Path(sys.argv[0]).resolve().parent", launcher)
        self.assertIn("MessageBoxW", launcher)
        self.assertIn("self.root.after(300, self._ensure_offline_license)", gui)
        self.assertIn("self._open_offline_license_window(message)", gui)

    def test_redeem_code_activates_pro_and_cannot_be_reused(self):
        state = anime_vfi_gui.normalize_access_state()
        updated, expiry = anime_vfi_gui.redeem_access_code(state, "oniflow-beta-30d")
        self.assertTrue(anime_vfi_gui.is_pro_access(updated))
        self.assertTrue(expiry)
        with self.assertRaisesRegex(ValueError, "already been redeemed"):
            anime_vfi_gui.redeem_access_code(updated, "ONIFLOW-BETA-30D")
        with self.assertRaisesRegex(ValueError, "invalid"):
            anime_vfi_gui.redeem_access_code(state, "NOT-A-REAL-CODE")

    def test_daily_access_state_resets_for_a_new_day(self):
        state = anime_vfi_gui.normalize_access_state({"usage_date": "2000-01-01", "clips_used": 15})
        self.assertEqual(state["clips_used"], 0)

    def test_activation_server_schema_supports_codes_devices_and_activations(self):
        source = (ROOT / "activation_server.py").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS codes", source)
        self.assertIn("CREATE TABLE IF NOT EXISTS devices", source)
        self.assertIn("CREATE TABLE IF NOT EXISTS activations", source)
        self.assertEqual(activation_server.FREE_DAILY_CLIP_LIMIT, 15)

    def test_release_does_not_copy_private_activation_server_database(self):
        script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        self.assertNotIn('Copy-Item -Force (Join-Path $Root "activation.db")', script)
        self.assertNotIn('Copy-Item -Force (Join-Path $Root "activation_server.py")', script)

    def test_queue_scrollbar_and_progress_use_oniflow_colors(self):
        source = (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8")
        self.assertIn('scrollbar_button_color="#1d5f8c"', source)
        self.assertIn('scrollbar_button_hover_color="#38bdf8"', source)
        self.assertIn('progress_color="#38bdf8"', source)
        self.assertIn("self.compact_layout = window_height < 760", source)
        self.assertIn("minsize=220 if self.compact_layout else 270", source)
        self.assertIn("minsize=95 if self.compact_layout else 105", source)

    def test_device_check_uses_bundled_ffmpeg(self):
        source = inspect.getsource(anime_vfi_gui.AnimeVfiPro._startup_device_check)
        self.assertIn('ROOT / "tools" / "ffmpeg.exe"', source)
        self.assertIn("[ffmpeg, \"-hide_banner\", \"-encoders\"]", source)

    def test_fixed_frame_rate_choice(self):
        self.assertEqual(anime_vfi_gui.frame_rate_target("60 fps", 23.976), 60.0)
        self.assertEqual(anime_vfi_gui.frame_rate_target("4x", 24.0), 96.0)
        self.assertEqual(anime_vfi_gui.frame_rate_arguments("60 fps"), ["--fps", "60"])
        self.assertEqual(anime_vfi_gui.frame_rate_arguments("4x"), ["--multiplier", "4"])
        self.assertEqual(
            anime_vfi_gui.build_output_filename("clip", "mp4", 23.976, "60 fps"),
            "clip_oniflow-60fps.mp4",
        )
        self.assertEqual(
            anime_vfi_gui.build_output_filename("clip", "mp4", 23.976, "120 fps", 2),
            "clip_oniflow-60fps(slowmo).mp4",
        )
        self.assertEqual(anime_vfi_gui.FRAME_RATE_CHOICES, ["2x", "4x", "6x", "8x", "10x"])

    def test_custom_frame_rate_box(self):
        self.assertEqual(anime_vfi_gui.custom_frame_rate_choice("60"), "60 fps")
        self.assertEqual(anime_vfi_gui.custom_frame_rate_choice(" 59,94 "), "59.94 fps")
        self.assertEqual(anime_vfi_gui.frame_rate_arguments("59.94 fps"), ["--fps", "59.94"])
        for bad in ("", "abc", "0", "1", "5000"):
            with self.assertRaises(ValueError):
                anime_vfi_gui.custom_frame_rate_choice(bad)
        self.assertNotIn(anime_vfi_gui.CUSTOM_FRAME_RATE, anime_vfi_gui.FRAME_RATE_CHOICES)

    def test_output_filename_contains_brand_multiplier_and_result_fps(self):
        self.assertEqual(
            anime_vfi_gui.build_output_filename("1", "mp4", 60.0, 8),
            "1_oniflow_8x-480fps.mp4",
        )
        self.assertEqual(
            anime_vfi_gui.build_output_filename("1", "mp4", 60.0, 10, 10),
            "1_oniflow_10x-60fps(slowmo).mp4",
        )
        self.assertEqual(
            anime_vfi_gui.build_output_filename("clip", "mkv", 23.976, 5, 2),
            "clip_oniflow_5x-59.94fps(slowmo).mkv",
        )

    def test_queue_worker_does_not_read_tkinter_job_controls(self):
        source = inspect.getsource(anime_vfi_gui.AnimeVfiPro._run_queue)
        for control in ("self.model_name.get()", "self.output_format.get()", "self.multiplier.get()", "self.slow_motion.get()"):
            self.assertNotIn(control, source)
        self.assertIn("Queue worker stopped unexpectedly", source)
        self.assertIn('self.events.put(("done", failures))', source)

    def test_installer_has_normal_windows_install_features(self):
        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn("OutputDir=installer-output", installer)
        self.assertIn('Source: "release\\Oniflow\\*"', installer)
        self.assertIn("UninstallDisplayIcon=", installer)
        self.assertIn("Uninstallable=yes", installer)
        self.assertIn("CreateUninstallRegKey=yes", installer)
        self.assertIn("UninstallDisplayName={#MyAppName}", installer)
        self.assertIn("PrivilegesRequired=admin", installer)
        self.assertIn("ArchitecturesInstallIn64BitMode=x64compatible", installer)
        self.assertIn("DefaultDirName={autopf64}\\Oniflow", installer)
        self.assertIn("WizardStyle=modern", installer)
        self.assertIn("Name: \"{autodesktop}\\Oniflow\"", installer)
        self.assertTrue((ROOT / "build_installer.ps1").is_file())
        build_installer = (ROOT / "build_installer.ps1").read_text(encoding="utf-8")
        self.assertIn("$Uploads = @($Installer)", build_installer)
        self.assertIn("Get-FileHash $_.FullName -Algorithm SHA256", build_installer)
        self.assertIn('installer-output\\SHA256SUMS.txt', build_installer)
        self.assertLess(build_installer.index("sign_oniflow.ps1"), build_installer.index("Get-FileHash"))

    def test_installer_picks_one_pytorch_build_by_graphics_card(self):
        import tempfile

        import build_download_packs as packs

        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn("--query-gpu=compute_cap", installer)
        self.assertIn("function TorchPack(Name: String; Build: String)", installer)
        self.assertIn("RADEON RX 90", installer)
        for build in ("modern", "legacy", "amd"):
            self.assertIn("{#TorchPacks_" + build + "}", installer)
        self.assertIn("{param:TORCH|}", installer)
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "torchvision-0.23.0.dist-info" / "RECORD"
            record.parent.mkdir()
            # torchvision writes its RECORD with backslashes.
            record.write_text("torchvision\\__init__.py,sha256=x,1\ntorchvision-0.23.0.dist-info/RECORD,,\n"
                              "../../Scripts/x.exe,,\n", encoding="utf-8")
            self.assertEqual(packs.torch_tops(Path(folder)), {"torchvision", "torchvision-0.23.0.dist-info"})

    def test_installer_downloads_the_heavy_files_it_leaves_out(self):
        import build_download_packs as packs

        installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
        self.assertIn('#include "installer-output\\packs.iss"', installer)
        self.assertIn('Excludes: "\\work\\python-runtime,\\tools,\\work\\GMFSS_Fortuna\\train_log*"', installer)
        self.assertIn("ArchiveExtraction=full", installer)
        self.assertIn("releases/download/v", installer)
        self.assertTrue(packs.packed("work/python-runtime/python.exe"))
        self.assertTrue(packs.packed("tools/ffmpeg.exe"))
        self.assertTrue(packs.packed("work/GMFSS_Fortuna/train_log_rife46/flownet.pkl"))
        self.assertTrue(packs.packed("work/GMFSS_Fortuna/train_log_live_union/flownet.pkl"))
        # No engine profile loads these, so they are neither in Setup nor downloaded.
        self.assertFalse(packs.packed("work/GMFSS_Fortuna/train_log/flownet.pkl"))
        self.assertFalse(packs.packed("work/GMFSS_Fortuna/train_log_live/flownet.pkl"))
        # Setup carries the engine's code itself.
        self.assertFalse(packs.packed("work/GMFSS_Fortuna/inference_video.py"))
        self.assertFalse(packs.packed("anime_vfi_gui.pyc"))

    def test_free_native_build_and_test_signing_workflows_exist(self):
        native = (ROOT / "build_native_release.ps1").read_text(encoding="utf-8")
        release = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        setup = (ROOT / "setup_native_build.ps1").read_text(encoding="utf-8")
        signing = (ROOT / "sign_oniflow.ps1").read_text(encoding="utf-8")
        certificate = (ROOT / "create_test_signing_certificate.ps1").read_text(encoding="utf-8")
        self.assertIn("-NativeLauncher", native)
        self.assertIn("-m nuitka", release)
        self.assertLess(release.index("sign_oniflow.ps1"), release.index("& $Python $IntegrityAdmin"))
        self.assertIn("nuitka ordered-set zstandard", setup)
        self.assertIn("Set-AuthenticodeSignature", signing)
        self.assertIn("New-SelfSignedCertificate", certificate)
        self.assertIn("$IconPath = Join-Path $Root", release)
        self.assertIn("$LauncherSource = Join-Path $Root", release)
        self.assertIn('-Filter "__pycache__"', release)
        self.assertIn("$PrunedRuntimePackages", release)
        self.assertIn("$PrunedRuntimePaths", release)
        self.assertIn('"imageio_ffmpeg"', release)
        self.assertIn('"rawpy"', release)
        self.assertIn('"grpc"', release)
        self.assertIn('"tensorboard"', release)
        self.assertIn('"Lib\\site-packages\\torch\\include"', release)
        self.assertIn('".whl"', release)
        self.assertIn('".lib"', release)
        self.assertIn('-Filter "__pycache__"', release)

    def test_after_effects_panel_files_match_each_other(self):
        source = ROOT / "ae-extension"
        manifest = (source / "CSXS" / "manifest.xml").read_text(encoding="utf-8")
        self.assertIn(f'ExtensionBundleId="{anime_vfi_gui.AE_EXTENSION_ID}"', manifest)
        self.assertIn('<Host Name="AEFT"', manifest)
        self.assertIn("--enable-nodejs", manifest)
        host = (source / "host.jsx").read_text(encoding="utf-8")
        panel = (source / "main.js").read_text(encoding="utf-8")
        for name in ("oni_selection", "oni_renderLayer", "oni_placeResult", "oni_chooseFolder", "oni_hasRamp", "oni_ramp"):
            self.assertIn(name, panel)
            self.assertIn(f"function {name}(", host)
        self.assertIn("--ae-job", panel)
        self.assertIn(anime_vfi_gui.AE_LOCATION_FILE, panel)
        # The panel follows the installed app: it copies the app's panel files after an update.
        self.assertIn("function syncWithApp(", panel)
        self.assertIn('"ae-extension"', panel)
        self.assertIn("ae_panel_settings.json", panel)
        for name in ("index.html", "style.css", "logo.png"):
            self.assertTrue((source / name).is_file(), name)
        release = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn('"ae-extension"', release)

    def test_after_effects_panel_install_writes_location_and_removes(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"APPDATA": directory}), patch.object(
            anime_vfi_gui, "_allow_unsigned_cep_panels"
        ) as allow:
            legacy = Path(directory) / "Adobe" / "CEP" / "extensions" / anime_vfi_gui.AE_LEGACY_EXTENSION_IDS[0]
            legacy.mkdir(parents=True)
            target = anime_vfi_gui.install_ae_extension()
            self.assertTrue((target / "CSXS" / "manifest.xml").is_file())
            location = json.loads((target / anime_vfi_gui.AE_LOCATION_FILE).read_text(encoding="utf-8"))
            self.assertEqual(location["root"], str(anime_vfi_gui.ROOT))
            self.assertEqual(anime_vfi_gui.ae_extension_installed_version(), anime_vfi_gui.APP_VERSION)
            self.assertFalse(legacy.exists())
            if sys.platform == "win32":
                allow.assert_called_once()
            anime_vfi_gui.remove_ae_extension()
            self.assertFalse(target.exists())
            self.assertEqual(anime_vfi_gui.ae_extension_installed_version(), "")

    @unittest.skipUnless(sys.platform == "win32", "Windows folder links")
    def test_after_effects_effect_is_linked_and_removed_without_touching_real_folders(self):
        gui = anime_vfi_gui
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "it's Oniflow" / "ae-effect"
            source.mkdir(parents=True)
            (source / "OniflowRamp.aex").write_text("effect")
            old = Path(directory) / "older"
            old.mkdir()
            (old / "keep.txt").write_text("keep")
            links = [Path(directory) / name / "Plug-ins" / "Oniflow" for name in ("2024", "2025")]
            for link in links:
                link.parent.mkdir(parents=True)

            def run(install, which=links):
                script = Path(directory) / "effect.ps1"
                script.write_text(gui.ae_effect_script(which, install), encoding="utf-8-sig")
                return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                      capture_output=True).returncode

            with patch.object(gui, "AE_EFFECT_SOURCE", source), patch.object(gui, "ae_effect_links", return_value=links):
                subprocess.run(["cmd", "/c", "mklink", "/J", str(links[0]), str(old)], capture_output=True, check=True)
                self.assertTrue(gui.ae_effect_missing())
                self.assertEqual(run(True), 0)
                self.assertFalse(gui.ae_effect_missing())
                gui.set_ae_effect(True)  # nothing left to do, so no permission is asked for
                self.assertEqual(run(False), 0)
                self.assertFalse(any(link.exists() for link in links))
                self.assertTrue((source / "OniflowRamp.aex").is_file() and (old / "keep.txt").is_file())
                links[0].mkdir()
                (links[0] / "other.aex").write_text("not ours")
                self.assertEqual(run(True), 3)
                self.assertTrue((links[0] / "other.aex").is_file())

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_app_and_panel_offer_the_effect_in_the_same_versions(self):
        script = (ROOT / "ae-extension" / "host.jsx").read_text(encoding="utf-8") + """
            var app = { effects: [], version: "" }, offered = [];
            for (var v = 15; v < 32; v++) {
                app.version = v + ".0x1";
                if (JSON.parse(oni_hasRamp()).possible) offered.push(String(v));
            }
            console.log(JSON.stringify(offered));"""
        result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual(json.loads(result.stdout), list(anime_vfi_gui.AE_EFFECT_VERSIONS))

    @unittest.skipUnless(sys.platform == "win32", "Windows taskbar")
    def test_pinning_the_window_pins_oniflow_and_not_python(self):
        import tkinter
        gui = anime_vfi_gui
        window = tkinter.Tk()
        try:
            window.withdraw()
            window.update()
            handle = ctypes.windll.user32.GetParent(window.winfo_id())
            gui.set_taskbar_identity(handle, Path("C:/My Apps/Oniflow.exe"))
            script = """
                Add-Type @'
                using System; using System.Runtime.InteropServices;
                [StructLayout(LayoutKind.Sequential, Pack = 4)] public struct Key { public Guid group; public uint number; }
                [StructLayout(LayoutKind.Sequential)] public struct Value { public ushort kind, a, b, c; public IntPtr text, d; }
                [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
                public interface IStore { void Count(out uint n); void At(uint i, out Key k); void Get(ref Key k, out Value v); }
                public static class Window {
                    [DllImport("shell32.dll", PreserveSig = false)]
                    static extern void SHGetPropertyStoreForWindow(IntPtr w, ref Guid id, out IStore store);
                    public static string Read(long w, uint number) {
                        Guid id = typeof(IStore).GUID; IStore store; Value value;
                        SHGetPropertyStoreForWindow(new IntPtr(w), ref id, out store);
                        Key key = new Key { group = new Guid("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"), number = number };
                        store.Get(ref key, out value);
                        return Marshal.PtrToStringUni(value.text);
                    }
                }
'@
                2..5 | ForEach-Object { [Window]::Read(HANDLE, $_) }""".replace("HANDLE", str(handle))
            with tempfile.TemporaryDirectory() as directory:
                file = Path(directory) / "read.ps1"
                file.write_text(script, encoding="utf-8")
                result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(file)],
                                        capture_output=True, text=True)
        finally:
            window.destroy()
        self.assertEqual(result.stdout.split("\n")[:4], [
            '"C:\\My Apps\\Oniflow.exe"', "C:\\My Apps\\Oniflow.exe,0", "Oniflow", gui.TASKBAR_ID], result.stderr)
        self.assertIn(f'AppUserModelID: "{gui.TASKBAR_ID}"', (ROOT / "installer.iss").read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_panel_interpolates_a_video_at_the_size_the_comp_shows(self):
        script = (ROOT / "ae-extension" / "host.jsx").read_text(encoding="utf-8") + """
            function KeyframeEase(speed, influence) { this.speed = speed; this.influence = influence; }
            function prop(value, more) {
                return Object.assign({ value, numKeys: 0, expressionEnabled: false, valueAtTime: () => value,
                    setValue(v) { this.value = v; } }, more);
            }
            function layer(scale, more) {
                const own = { "ADBE Anchor Point": prop([1280, 720, 0]), "ADBE Scale": scale };
                const groups = { "ADBE Transform Group": { property: (name) => own[name] },
                    "ADBE Effect Parade": { numProperties: 0 }, "ADBE Mask Parade": { numProperties: 0 } };
                return Object.assign({ own, groups, inPoint: 0, outPoint: 1, parent: null, threeDLayer: false,
                    source: { width: 2560, height: 1440, pixelAspect: 1 }, property: (name) => groups[name],
                    replaceSource(footage) { this.source = footage; } }, more);
            }
            const comp = { width: 1920, height: 1080, pixelAspect: 1, frameDuration: 0.1 };
            let tested;
            oni_compById = () => comp;
            oni_layerById = () => tested;
            const fit = (value) => { tested = value; const r = JSON.parse(oni_fitSize(1, 1)); return r.width ? [r.width, r.height] : r.reason; };
            const still = (percent, more) => layer(prop([percent, percent, 100]), more);
            const zoom = prop(null, { numKeys: 2, valueAtTime: (t) => [75 + 10 * t, 75 + 10 * t, 100] });
            const effects = still(75);
            effects.groups["ADBE Effect Parade"].numProperties = 1;
            const placed = still(75);
            oni_replaceSource(placed, { width: 1920, height: 1080 });
            console.log(JSON.stringify([fit(still(75)), fit(still(30)), fit(still(100)), fit(layer(zoom)),
                fit(still(75, { parent: still(120) })), fit(effects), fit(still(75, { threeDLayer: true })),
                ...[28.125, 88.9].map((percent) => fit(still(percent, { source: { width: 2160, height: 3840, pixelAspect: 1 } }))),
                placed.own["ADBE Scale"].value, placed.own["ADBE Anchor Point"].value]));"""
        result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual(json.loads(result.stdout), [
            [1920, 1080], [1920, 1080], "the comp shows the video at full size", [2176, 1224], [2304, 1296],
            "the layer has effects", "the layer is 3D", [608, 1080], [1922, 3414], [100, 100, 100], [960, 540, 0]])

    @unittest.skipUnless(sys.platform == "win32", "Windows updater")
    def test_patch_updater_replaces_effect_files_an_open_after_effects_uses(self):

        with tempfile.TemporaryDirectory() as directory, patch.object(anime_vfi_gui, "APP_DATA_ROOT", Path(directory) / "data"):
            root = Path(directory) / "app"
            (root / "ae-effect").mkdir(parents=True)
            used = root / "ae-effect" / "runtime.dll"
            shutil.copy2(Path(os.environ["WINDIR"]) / "System32" / "version.dll", used)
            (root / "ae-effect" / "model.onnx").write_text("same")
            archive = Path(directory) / "patch.zip"
            with zipfile.ZipFile(archive, "w") as patch_file:
                patch_file.writestr("ae-effect/runtime.dll", "new")
            request = Path(directory) / "request.json"
            request.write_text(json.dumps({"zip_path": str(archive), "app_dir": str(root), "exe_path": "", "process_id": 0}))
            script = anime_vfi_gui.AnimeVfiPro._write_patch_updater_script()
            text = script.read_text(encoding="utf-8").replace("& (Join-Path $env:WINDIR 'explorer.exe') $exePath", "")
            script.write_text(text.replace("[System.Windows.MessageBox]::Show", "[Console]::Error.WriteLine"), encoding="utf-8")
            library = ctypes.WinDLL(str(used))
            try:
                subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                                "-RequestPath", str(request)], env={**os.environ, "LOCALAPPDATA": directory}, capture_output=True)
                self.assertEqual(used.read_bytes(), b"new")
                self.assertEqual((root / "ae-effect" / "model.onnx").read_text(), "same")
                self.assertEqual(len(list((root / "ae-effect").glob("*.in-use"))), 1)
            finally:
                ctypes.windll.kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
                ctypes.windll.kernel32.FreeLibrary(library._handle)

    def test_engine_setting_arguments_follow_protection_settings(self):
        settings = dict(anime_vfi_gui.DEFAULT_SETTINGS)
        arguments = anime_vfi_gui.engine_setting_arguments(settings)
        self.assertEqual(arguments[arguments.index("--scene-threshold") + 1], "0.12")
        self.assertEqual(arguments[arguments.index("--static-threshold") + 1], "0.002")
        self.assertNotIn("--throttle-ms", arguments)
        self.assertNotIn("--keep-temp", arguments)
        settings.update(scene_protection=False, held_frame_protection=False, gpu_usage_limit="60%", delete_cache=False)
        arguments = anime_vfi_gui.engine_setting_arguments(settings)
        self.assertEqual(arguments[arguments.index("--scene-threshold") + 1], "2.0")
        self.assertEqual(arguments[arguments.index("--static-threshold") + 1], "-1.0")
        self.assertEqual(arguments[arguments.index("--throttle-ms") + 1], "15")
        self.assertIn("--keep-temp", arguments)

    def test_after_effects_job_command_uses_app_settings(self):
        settings = dict(anime_vfi_gui.DEFAULT_SETTINGS)
        job = {"input": "in.mkv", "output": "out.mov", "frame_rate": "60fps", "quality": "Quality"}
        command = anime_vfi_gui.ae_job_command(job, settings, Path("config.json"))
        self.assertEqual(command[2:5], ["run", "in.mkv", "out.mov"])
        self.assertEqual(command[command.index("--fps") + 1], "60")
        self.assertEqual(command[command.index("--scale") + 1], "1.0")
        self.assertEqual(command[command.index("--mode") + 1], "anime")
        self.assertEqual(command[command.index("--config") + 1], "config.json")
        self.assertIn("--scene-threshold", command)
        command = anime_vfi_gui.ae_job_command({**job, "frame_rate": "3x", "quality": ""}, settings, Path("c.json"))
        self.assertEqual(command[command.index("--multiplier") + 1], "3")
        self.assertEqual(command[command.index("--scale") + 1], "0.75")
        self.assertEqual(command[command.index("--backend") + 1], "gmfss")
        command = anime_vfi_gui.ae_job_command({**job, "backend": "RIFE 4.25"}, settings, Path("c.json"))
        self.assertEqual(command[command.index("--backend") + 1], "rife425")

    def test_after_effects_result_must_be_what_its_name_says(self):
        def video(fps, frames):
            return anime_vfi.VideoInfo(1920, 1080, fps, frames / fps, frames, "h264", "yuv420p", False, False)

        problem, source = anime_vfi_gui.ae_result_problem, video(24000 / 1001, 48)
        self.assertEqual(problem("480 fps", source, video(480.0, 941)), "")
        self.assertEqual(problem("8x", source, video(192000 / 1001, 377)), "")
        self.assertEqual(problem("2x", video(24.0, 2), video(48.0, 3)), "")
        self.assertIn("instead of 480.000 fps", problem("480 fps", source, video(24000 / 1001, 48)))
        self.assertIn("incomplete", problem("480 fps", source, video(480.0, 400)))

    def test_short_results_keep_their_exact_length(self):
        """After Effects works the frame rate out from the length: a rounded one gave 483 fps for 480."""
        tools = ROOT / "tools"
        if not (tools / "ffmpeg.exe").is_file():
            self.skipTest("ffmpeg is not here")
        with tempfile.TemporaryDirectory() as folder:
            silent, output = Path(folder) / "silent.mkv", Path(folder) / "out.mp4"
            for rate, slow in (("480/1", 1), ("192000/1001", 1), ("240/1", 4)):
                anime_vfi.run_command([str(tools / "ffmpeg.exe"), "-v", "error", "-y", "-f", "lavfi", "-i",
                                       f"testsrc2=s=320x180:r={rate}", "-frames:v", "57", "-c:v", "ffv1", str(silent)], capture=True)
                info = anime_vfi.replace(anime_vfi.probe_video(silent), fps=anime_vfi.parse_rate(rate), frame_count=57)
                config = {"encoder": {"codec": "mpeg4", "pixel_format": "yuv420p"}, "audio": {"mute": True}}
                with patch("builtins.print"), patch.object(anime_vfi, "run_command", return_value=None) as run, \
                        patch.object(anime_vfi, "probe_video", return_value=info):
                    anime_vfi.mux_final(silent, silent, output, config, slow, info)
                command = run.call_args.args[0]
                ticks = int(command[command.index("-movie_timescale") + 1])
                self.assertAlmostEqual(57 * slow / info.fps * ticks % 1 % 0.999, 0, delta=0.01)
                self.assertGreaterEqual(ticks, 90000)

    def test_after_effects_job_with_a_wrong_result_fails_and_leaves_no_file(self):
        source = anime_vfi.VideoInfo(64, 36, 24.0, 2.0, 48, "ffv1", "yuv420p", False, False)
        for fps, code in ((480.0, 0), (24.0, 3)):
            with tempfile.TemporaryDirectory() as folder:
                output, job = Path(folder) / "a_oniflow-480fps.mp4", Path(folder) / "job.json"
                job.write_text(json.dumps({"input": "in.mkv", "output": str(output), "format": "mp4",
                                           "frame_rate": "480 fps"}), encoding="utf-8")
                made = anime_vfi.replace(source, fps=fps, frame_count=round(1.96 * fps))
                with patch.object(anime_vfi_gui, "APP_DATA_ROOT", Path(folder)), patch("builtins.print"), \
                        patch.object(anime_vfi_gui.subprocess, "call", side_effect=lambda *a, **k: output.write_bytes(b"x") * 0), \
                        patch.object(anime_vfi_gui, "probe_video", side_effect=lambda path: made if path == output else source):
                    self.assertEqual(anime_vfi_gui.run_ae_job(job), code)
                self.assertEqual(output.exists(), code == 0)

    def test_a_video_read_only_halfway_is_an_error(self):
        with patch.object(sys, "path", [str(ROOT / "patches" / "GMFSS_Fortuna"), *sys.path]):
            try:
                import engine_video
            except ImportError as exc:
                self.skipTest(f"engine packages are not installed here: {exc}")
        import io

        details = engine_video.VideoDetails(0, 4, 2, 24.0, 3, False)
        for code in (0, 1):
            process = SimpleNamespace(stdout=io.BytesIO(bytes(4 * 2 * 3 * 2)), wait=lambda: code, kill=lambda: None)
            with patch.object(engine_video, "video_details", return_value=details), \
                    patch.object(engine_video.subprocess, "Popen", return_value=process):
                if code:
                    with self.assertRaisesRegex(engine_video.EngineError, "after 2 of 3 frames"):
                        list(engine_video.read_video("in.mkv"))
                else:
                    self.assertEqual(len(list(engine_video.read_video("in.mkv"))), 2)

    def test_model_menu_splits_rife_versions(self):
        self.assertEqual(anime_vfi_gui.split_model_label("RIFE 4.25"), ("RIFE", "4.25"))
        self.assertEqual(anime_vfi_gui.split_model_label("GMFSS"), ("GMFSS", ""))
        self.assertEqual(anime_vfi_gui.join_model_label("RIFE", "4.6"), "RIFE 4.6")
        self.assertEqual(anime_vfi_gui.join_model_label("GMFSS", "4.6"), "GMFSS")

    def test_a_bright_picked_colour_gives_a_dark_theme_of_the_same_hue(self):
        import colorsys

        gui = anime_vfi_gui
        for accent in ("#ff0000", "#2de460", "#38bdf8", "#ffffff"):
            theme = gui.theme_from_accent(accent)
            self.assertLess(gui._luma(theme), 40, accent)  # as dark as the presets
            picked_hue = colorsys.rgb_to_hsv(*(v / 255 for v in gui._rgb(accent)))[0]
            theme_hue = colorsys.rgb_to_hsv(*(v / 255 for v in gui._rgb(theme)))[0]
            self.assertAlmostEqual(picked_hue, theme_hue, delta=0.02)
        self.assertNotIn("colorchooser", (ROOT / "anime_vfi_gui.py").read_text(encoding="utf-8"))

    def test_colour_themes_match_the_panel_and_keep_oniflow_unchanged(self):
        gui = anime_vfi_gui
        self.assertEqual(gui.DEFAULT_SETTINGS["theme_color"], gui.DEFAULT_THEME_COLOR)
        self.assertEqual(gui.theme_color_map(gui.DEFAULT_THEME_COLOR), {})
        self.assertEqual(gui.theme_color_map("not a colour"), {})
        wine = gui.theme_color_map(gui.THEME_PRESETS["Wine"][0])
        self.assertEqual(wine["#090d18"], gui.THEME_PRESETS["Wine"][0])
        self.assertEqual(wine["#287bb5"], gui.THEME_PRESETS["Wine"][2][0])
        custom = gui.theme_color_map("#3a1f5c")
        self.assertTrue(all(len(value) == 7 and value.startswith("#") for value in custom.values()))
        # The After Effects panel offers the same presets.
        panel = (ROOT / "ae-extension" / "main.js").read_text(encoding="utf-8")
        for name, (color, *_rest) in gui.THEME_PRESETS.items():
            self.assertIn(f'["{color}", "{name}"', panel)
        self.assertIn("FROST_THEME", panel)

    def test_window_background_settings_and_rendering(self):
        gui = anime_vfi_gui
        panel = (ROOT / "ae-extension" / "main.js").read_text(encoding="utf-8")
        names = ", ".join(f'"{name}"' for name in gui.BACKDROP_TEXTURES)
        self.assertIn(f"const TEXTURE_NAMES = [{names}];", panel)
        settings = dict(gui.DEFAULT_SETTINGS)
        self.assertFalse(gui.backdrop_active(settings))
        settings["bg_texture"] = "contour"
        self.assertTrue(gui.backdrop_active(settings))
        settings.update(bg_mode="image", bg_image=str(ROOT / "missing.png"))
        self.assertFalse(gui.backdrop_active(settings))
        for texture in gui.BACKDROP_TEXTURES:
            image = gui.render_color_backdrop(160, 90, "#220a16", texture)
            self.assertEqual(image.size, (160, 90))
        picture = gui.Image.new("RGB", (64, 48), "#808080")
        glass = gui.render_media_backdrop(picture, 160, 90, "glass", 40, 30, [(10, 10, 60, 40)])
        self.assertEqual(glass.size, (160, 90))
        inputs, graph = gui.media_video_filter(160, 90, "blur", 40, 30)
        self.assertEqual(inputs, [])
        self.assertIn("gblur", graph)
        inputs, graph = gui.media_video_filter(160, 90, "glass", 40, 30, "mask.png")
        self.assertIn("alphamerge", graph)

    def test_after_effects_panel_setting_and_job_entry_point(self):
        source = inspect.getsource(anime_vfi_gui)
        # An installed panel follows the app's version; a missing one is never put back.
        for installed, renewed in (("0.0.1", 1), (anime_vfi_gui.APP_VERSION, 0), ("", 0)):
            with patch.object(anime_vfi_gui, "ae_extension_installed_version", return_value=installed), \
                    patch.object(anime_vfi_gui, "install_ae_extension") as install:
                anime_vfi_gui.AnimeVfiPro._refresh_ae_extension(MagicMock(settings={}))
            self.assertEqual(install.call_count, renewed, installed)
        self.assertIn("AFTER EFFECTS PANEL", source)
        self.assertIn("Enable Oniflow panel in After Effects", source)
        self.assertIn('"--ae-job"', inspect.getsource(anime_vfi_gui.main))


class DuplicateFrameTests(unittest.TestCase):
    """Repeated drawings are left out, without changing the length or timing of the video."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "patches" / "GMFSS_Fortuna"))
        try:
            import engine_video
        except ImportError as exc:
            raise unittest.SkipTest(f"engine packages are not installed here: {exc}")
        finally:
            sys.path.pop(0)
        cls.engine = engine_video

    def positions(self, drawings, mode):
        import numpy as np

        noise = np.random.default_rng(1)
        frames = []
        for drawing in drawings:
            frame = np.full((180, 320, 3), 100, np.int16)
            frame[60:100, 10 + drawing * 12:50 + drawing * 12] = 220
            frames.append(np.clip(frame + noise.integers(-3, 4, frame.shape), 0, 255).astype(np.uint8))
        result = list(self.engine.drawings(iter(frames), mode))
        for position, frame in result:
            self.assertIs(frame, frames[position])
        return [position for position, _ in result]

    def test_off_keeps_every_frame(self):
        self.assertEqual(self.positions([0, 0, 1, 1], "off"), [0, 1, 2, 3])

    def test_animation_on_twos_and_threes(self):
        self.assertEqual(self.positions([0, 0, 1, 1, 1, 2, 2, 3], "auto"), [0, 2, 5, 7])

    def test_long_pause_keeps_its_frames(self):
        # A slow drift inside a pause must not become a freeze, nor one huge step in graphics memory.
        self.assertEqual(self.positions([0] * 30 + [1, 1, 2], "auto"), [*range(31), 32])
        for mode, (_, longest) in list(self.engine.DUPLICATE_MODES.items())[1:]:
            result = self.positions([0] * longest + [1] * (longest + 1) + [2] * 40, mode)
            self.assertLessEqual(max(b - a for a, b in zip(result, result[1:])), longest)

    def test_result_keeps_the_colors_of_the_source(self):
        def stored(**video):
            with patch.object(self.engine, "video_stream", return_value=video):
                return self.engine.color_filter("a.mp4")

        hd = stored(pix_fmt="yuv420p", color_space="bt709", color_primaries="bt709", color_transfer="bt709")
        self.assertIn("out_color_matrix=bt709", hd)
        self.assertIn("colorspace=bt709:color_primaries=bt709:color_trc=bt709", hd)
        plain = stored(pix_fmt="yuv420p")  # read as BT.601, so stored as BT.601, without a label
        self.assertIn("out_color_matrix=bt601", plain)
        self.assertIn("colorspace=unknown:color_primaries=unknown:color_trc=unknown", plain)
        self.assertIn("colorspace=bt709", stored(pix_fmt="gbrp", color_space="gbr"))

    def test_only_videos_with_uneven_times_are_evened_out(self):
        even = [round(index * 1000 / 23.976) / 1000 for index in range(2000)]
        self.assertEqual(self.engine.uneven_length(even, 23.976), 0)
        self.assertEqual(self.engine.uneven_length(even, 24.1), 0)  # a frame rate that is slightly off
        self.assertEqual(self.engine.uneven_length([*range(12), 15, 20, 25, 30, 35], 1), 36)
        self.assertEqual(self.engine.uneven_length([0, 1, 2, 90000], 1), 0)  # broken times

    def test_full_animation_is_untouched(self):
        self.assertEqual(self.positions([0, 1, 2, 3], "strong"), [0, 1, 2, 3])

    def test_repeats_at_the_end_keep_the_length(self):
        self.assertEqual(self.positions([0, 1, 1, 1], "auto"), [0, 1, 3])

    def test_small_movement_is_not_a_repeat(self):
        import numpy as np

        first = np.full((1080, 1920, 3), 120, np.uint8)
        second = first.copy()
        second[500:530, 900:960] = 40  # a mouth that opens
        self.assertEqual(len(list(self.engine.drawings(iter([first, second, second]), "auto"))), 3)


class UpscaleTests(unittest.TestCase):
    INFO = anime_vfi.VideoInfo(1921, 1080, 24.0, 1.0, 24, "h264", "yuv420p", False, False)

    def test_previews_are_deleted_except_while_a_player_has_them_open(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(anime_vfi_gui, "PREVIEW_DIR", Path(folder) / "preview"):
            anime_vfi_gui.clear_previews()  # no folder yet
            anime_vfi_gui.PREVIEW_DIR.mkdir()
            watched, seen = (anime_vfi_gui.PREVIEW_DIR / name for name in ("watched.mp4", "seen.mp4"))
            watched.write_bytes(b"video")
            seen.write_bytes(b"video")
            with watched.open("rb"):
                anime_vfi_gui.clear_previews()
                self.assertFalse(seen.exists())
            anime_vfi_gui.clear_previews()
            self.assertEqual(list(anime_vfi_gui.PREVIEW_DIR.iterdir()), [])

    def test_upscale_takes_back_the_brighter_colors_of_the_model(self):
        with patch.object(sys, "path", [str(ROOT / "patches" / "GMFSS_Fortuna"), *sys.path]):
            try:
                import cv2
                import numpy as np
                import upscale_vulkan
            except ImportError as exc:
                self.skipTest(f"engine packages are not installed here: {exc}")
        original = np.full((180, 320, 3), 60, np.uint8)
        original[:, 160:] = 200
        enlarged = np.repeat(np.repeat(original, 2, 0), 2, 1)
        enlarged[::4, ::4] += 20  # detail of the model stays
        result = upscale_vulkan.match_colors(cv2.add(enlarged, np.full_like(enlarged, 4)), original).astype(int)
        self.assertLess(abs(result.mean() - original.mean()), 0.3)
        self.assertGreater((result[::4, ::4].mean() - result[1::4, 1::4].mean()), 18)

    def _run_upscaler(self, cuda_module):
        """Upscale a made-up video of three frames with a stand-in for model.upscale_cuda (None: no PyTorch)."""
        with patch.object(sys, "path", [str(ROOT / "patches" / "GMFSS_Fortuna"), *sys.path]):
            try:
                import cv2
                import numpy as np
                import upscale_vulkan
            except ImportError as exc:
                self.skipTest(f"engine packages are not installed here: {exc}")
        frames = [np.full((36, 64, 3), 40 * index, np.uint8) for index in range(1, 4)]
        written = []

        def program(source, target, count, args, on_image):
            target.mkdir(parents=True)
            for path in source.iterdir():
                cv2.imwrite(str(target / path.name), np.repeat(np.repeat(cv2.imread(str(path)), 2, 0), 2, 1))

        def writer(*_args):
            written.clear()  # a new writer starts the file again
            return SimpleNamespace(write=lambda image: written.append(int(image.mean())), release=lambda: None)

        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(sys.modules, {"model": SimpleNamespace(), "model.upscale_cuda": cuda_module}), \
                patch.object(upscale_vulkan, "read_video", side_effect=lambda _path: iter(frames)), \
                patch.object(upscale_vulkan, "open_video_writer", side_effect=writer), \
                patch.object(upscale_vulkan, "enlarge", side_effect=program) as vulkan, \
                patch.object(upscale_vulkan.cv2, "VideoCapture") as capture, patch("builtins.print"):
            capture.return_value.get.side_effect = {
                cv2.CAP_PROP_FPS: 24.0, cv2.CAP_PROP_FRAME_COUNT: 3,
                cv2.CAP_PROP_FRAME_WIDTH: 64, cv2.CAP_PROP_FRAME_HEIGHT: 36}.get
            upscale_vulkan.process_video(upscale_vulkan.parser.parse_args(
                ["--video", "in.mp4", "--output", str(Path(folder) / "out.mp4")]))
        return written, vulkan.called

    def test_upscale_uses_the_nvidia_card_when_it_can(self):
        def enlarge_video(frames, write, *_args):
            for frame in frames:
                write(frame)

        nvidia = SimpleNamespace(pick_card=lambda: True, enlarge_video=enlarge_video)
        self.assertEqual(self._run_upscaler(nvidia), ([40, 80, 120], False))

    def test_upscale_falls_back_to_vulkan_with_every_frame(self):
        def breaks_halfway(frames, write, *_args):
            write(next(frames))
            raise RuntimeError("CUDA out of memory")

        for module in (None, SimpleNamespace(pick_card=lambda: False, enlarge_video=None),
                       SimpleNamespace(pick_card=lambda: True, enlarge_video=breaks_halfway)):
            self.assertEqual(self._run_upscaler(module), ([40, 80, 120], True))

    def test_off_changes_nothing(self):
        video = Path("silent.mp4")
        self.assertEqual(anime_vfi.upscale(video, self.INFO, 1, "python", ROOT), (video, self.INFO))

    def test_upscale_reports_the_new_size(self):
        cwd = (ROOT / "work" / "GMFSS_Fortuna").resolve()
        with patch.object(anime_vfi, "run_command") as run, patch.object(anime_vfi, "probe_video") as probe:
            probe.return_value = anime_vfi.replace(self.INFO, width=3840, height=2160)
            video, info = anime_vfi.upscale(Path("silent.mp4"), self.INFO, 2, sys.executable, cwd)
        self.assertEqual((info.width, info.height, info.fps), (3840, 2160, 24.0))
        self.assertIn(str(video), run.call_args.args[0])

    def test_queue_with_upscale_goes_one_by_one_and_survives_a_bad_clip(self):
        jobs = [(Path(f"{name}.mp4"), Path(f"{name}-out.mp4"), 48.0) for name in "abc"]
        done = []

        def one(source, output, *_options):
            if source.name == "b.mp4":
                raise anime_vfi.PipelineError("broken")
            done.append(source.name)

        options = (jobs, {}, "gmfss", "anime", 1.0, None, None, None, False, 1, "auto", 0, "standard", "auto", 2)
        with patch.object(anime_vfi, "interpolate_gmfss", side_effect=one) as single:
            with self.assertRaisesRegex(anime_vfi.PipelineError, "b.mp4: broken"):
                anime_vfi.interpolate_gmfss_batch(*options)
        self.assertEqual(done, ["a.mp4", "c.mp4"])
        self.assertEqual(single.call_args.args[-2:], ("auto", 2))

    def test_no_gpl_ffmpeg_features(self):
        for name in ("anime_vfi.py", "anime_vfi_gui.py", "ae-extension/main.js", "patches/GMFSS_Fortuna/engine_video.py"):
            source = (ROOT / name).read_text(encoding="utf-8")
            for feature in ('"libx264"', '"libx265"', "mpdecimate="):
                self.assertNotIn(feature, source, name)

    def test_too_large_result_is_refused_before_the_work_starts(self):
        anime_vfi.check_upscale(self.INFO, 4)
        with self.assertRaises(anime_vfi.PipelineError):
            anime_vfi.check_upscale(anime_vfi.replace(self.INFO, width=3840, height=2160), 4)


class PanelJobTests(unittest.TestCase):
    def test_panel_job_passes_duplicate_choice(self):
        job = {"input": "a.mkv", "output": "b.mp4", "frame_rate": "2x", "duplicate_frames": "Strong"}
        command = anime_vfi_gui.ae_job_command(job, dict(anime_vfi_gui.DEFAULT_SETTINGS), Path("config.json"))
        self.assertEqual(command[command.index("--remove-duplicates") + 1], "strong")
        del job["duplicate_frames"]  # a panel from an older version
        command = anime_vfi_gui.ae_job_command(job, dict(anime_vfi_gui.DEFAULT_SETTINGS), Path("config.json"))
        self.assertEqual(command[command.index("--remove-duplicates") + 1], "off")


class TensorrtTests(unittest.TestCase):
    CONTENT = os.urandom(300_000) + bytes(2_000_000)

    def package(self, **changes):
        """A package on a local server that drops the first connection half way."""
        import http.server
        import threading
        import zlib

        packer = zlib.compressobj(wbits=-15)
        packed = packer.compress(self.CONTENT) + packer.flush()
        body, dropped = b"other file" + packed + b"the end", []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                first, last = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
                part = body[first:last + 1]
                self.send_response(206)
                self.send_header("Content-Length", str(len(part)))
                self.end_headers()
                if not dropped:
                    dropped.append(first)
                    part = part[:len(part) // 2]
                self.wfile.write(part)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        file = anime_vfi_gui.TensorrtFile("a.dll", f"http://127.0.0.1:{server.server_port}/p.whl", 10, len(packed),
                                          len(self.CONTENT), hashlib.sha256(self.CONTENT).hexdigest())
        return file._replace(**changes)

    def download(self, file, folder, cancel=False):
        import threading

        cancelled, seen = threading.Event(), []
        if cancel:
            cancelled.set()
        anime_vfi_gui.download_tensorrt([file], Path(folder), lambda done, total: seen.append((done, total)), cancelled)
        return seen

    def test_download_survives_a_dropped_connection(self):
        file = self.package()
        with tempfile.TemporaryDirectory() as folder:
            seen = self.download(file, folder)
            self.assertEqual((Path(folder) / "a.dll").read_bytes(), self.CONTENT)
            self.assertEqual(seen[-1], (file.packed, file.packed))
            self.assertEqual(self.download(file, folder), [])  # already there

    def test_damaged_or_cancelled_download_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "damaged"):
                self.download(self.package(sha256="0" * 64), folder)
            with self.assertRaises(anime_vfi_gui.TensorrtCancelled):
                self.download(self.package(), folder, cancel=True)
            self.assertEqual(os.listdir(folder), [])

    def test_support_follows_the_card(self):
        for capability, name in (("7.5", "sm75"), ("8.6", "sm86"), ("8.9", "sm89"), ("12.0", "sm120")):
            self.assertIn(name, anime_vfi_gui.tensorrt_files(capability)[-1].name)
        for capability in ("", "6.1", "7.0"):
            self.assertEqual(anime_vfi_gui.tensorrt_files(capability), [])

    def test_tensorrt_is_left_out_when_loading_takes_longer_than_it_saves(self):
        try:
            import torch
        except ImportError:
            self.skipTest("PyTorch is not installed")
        import time
        with patch.object(sys, "path", [str(ROOT / "patches" / "GMFSS_Fortuna"), *sys.path]):
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "tensorrt_fusion", ROOT / "patches" / "GMFSS_Fortuna" / "model" / "tensorrt_fusion.py")
            fusion = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fusion)

        class Slow(torch.nn.Module):
            def forward(self, value):
                time.sleep(0.02)
                return value

        def started(calls, load_seconds="", saved=True):
            """After how many calls TensorRT was started; None when it was not."""
            with tempfile.TemporaryDirectory() as folder, patch.object(torch.cuda, "synchronize"), \
                    contextlib.redirect_stdout(io.StringIO()):
                network = fusion.TensorRTFusion(Slow(), folder)
                engine = Path(folder) / "prepared" / "a.engine"
                engine.parent.mkdir()
                if saved:
                    engine.touch()
                (engine.parent / "load_seconds.txt").write_text(load_seconds)
                begun = []

                def prepare(inputs, shapes):
                    begun.append(count)
                    network.shapes, network.engine = shapes, lambda inputs: inputs[0]
                    return inputs[0]

                network._saved_file, network._prepare = lambda shapes: engine, prepare
                network.expect(calls)
                for count in range(1, 7):
                    network(torch.zeros(1))
                return begun[0] if begun else None

        self.assertEqual(started(None, "50 50"), 1)  # length not known: as before
        self.assertIsNone(started(56, "50 50"))  # saves half a second, costs 50
        self.assertEqual(started(20_000, "50 50"), 3)  # one call to warm up, one to measure
        for not_known_to_be_slow in ("", "50", "50 0.2", "0.2 50", "damaged"):
            self.assertEqual(started(56, not_known_to_be_slow), 3)
        self.assertEqual(started(56, "50 50", saved=False), 3)  # prepared once, for all later videos

    def test_tensorrt_without_enough_video_memory_does_not_prepare_again(self):
        try:
            import torch
        except ImportError:
            self.skipTest("PyTorch is not installed")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "tensorrt_fusion", ROOT / "patches" / "GMFSS_Fortuna" / "model" / "tensorrt_fusion.py")
        fusion = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fusion)
        built = []

        def run(folder, before, after=None, fails=False):
            """One program run with this much free memory; True when TensorRT was used at the end."""
            free = [before]

            def build(*_):
                built.append(before)
                if fails:
                    raise RuntimeError("TensorRT could not build the network")
                return b"network"

            def engine(trt, data):
                free[0] = before if after is None else after
                return lambda inputs: inputs[0]

            with patch.multiple(torch.cuda, synchronize=lambda: None, empty_cache=lambda: None, memory_reserved=lambda: 0,
                                mem_get_info=lambda: (free[0], 8000), max_memory_allocated=lambda: 1000), \
                    patch.multiple(fusion, load_tensorrt=lambda _: object(), _build=build, _Engine=engine), \
                    contextlib.redirect_stdout(io.StringIO()):
                network = fusion.TensorRTFusion(torch.nn.Identity(), folder)
                network._saved_file = lambda shapes: Path(folder) / "prepared" / "a.engine"
                self.assertEqual(float(network(torch.ones(1))), 1)
                return network.engine is not None

        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(run(folder, 1100))
            self.assertEqual(built, [])  # too little from the start: no minutes lost
            self.assertFalse(run(folder, 2000, after=1100))
            self.assertFalse(run(folder, 2000, after=1100))
            self.assertTrue(run(folder, 3000))
            self.assertEqual(built, [2000])  # kept although it did not fit at first
        built.clear()
        with tempfile.TemporaryDirectory() as folder:
            for memory in (2000, 2000, 2100):
                self.assertFalse(run(folder, memory, fails=True))
            self.assertEqual(built, [2000])
            self.assertTrue(run(folder, 3000))

    def test_engine_gets_tensorrt_only_when_on_and_complete(self):
        settings = dict(anime_vfi_gui.DEFAULT_SETTINGS)
        self.assertFalse(settings["tensorrt"])
        for on, ready in ((False, True), (True, False), (True, True)):
            with patch.object(anime_vfi_gui, "load_settings", return_value={**settings, "tensorrt": on}), \
                    patch.object(anime_vfi_gui, "tensorrt_ready", return_value=ready):
                self.assertEqual("ONIFLOW_TENSORRT" in anime_vfi_gui.engine_environment(), on and ready)


class DiscordActivityTests(unittest.TestCase):
    class Pipe:
        """Discord's end: answers what was written, after `before` has been read."""
        def __init__(self, *before):
            self.sent, self.answers = [], b"".join(before)

        def write(self, data):
            kind, length = struct.unpack("<II", data[:8])
            self.sent.append((kind, json.loads(data[8:])))
            assert length == len(data) - 8
            if kind == 1:
                self.answers += frame(1, {"nonce": self.sent[-1][1]["nonce"]})

        def read(self, length):
            part, self.answers = self.answers[:min(length, 5)], self.answers[min(length, 5):]
            return part

        def close(self):
            self.closed = True

    def test_activity_is_sent_and_a_ping_answered(self):
        discord = anime_vfi_gui.DiscordActivity()
        discord.pipe = self.Pipe(frame(3, {"ping": 1}), frame(1, {"nonce": "other"}))
        activity = anime_vfi_gui.discord_activity("GMFSS 4x", 0.456, False, 1000)
        discord._send(activity)
        self.assertEqual([kind for kind, _ in discord.pipe.sent], [1, 4])
        self.assertEqual(discord.pipe.sent[0][1]["args"]["activity"], activity)
        self.assertEqual(activity["state"], "GMFSS 4x | 46%")

    def test_refused_or_closed_connection_is_an_error_the_thread_expects(self):
        discord = anime_vfi_gui.DiscordActivity()
        discord.pipe = self.Pipe(frame(2, {"code": 4000, "message": "Invalid Client ID"}))
        with self.assertRaises(ValueError):
            discord._read()
        with self.assertRaises(OSError):
            discord._read()

    def test_shown_from_the_start_until_it_is_turned_off(self):
        app = SimpleNamespace(
            settings=dict(anime_vfi_gui.DEFAULT_SETTINGS), discord=SimpleNamespace(wanted=None), paused=False,
            activity_job="", activity_since=5, progress=MagicMock(),
        )
        with patch.object(anime_vfi_gui, "DISCORD_APP_ID", "1"):
            anime_vfi_gui.AnimeVfiPro._update_discord(app)
            self.assertEqual(app.discord.wanted["timestamps"], {"start": 5})
            app.settings["discord_activity"] = False
            anime_vfi_gui.AnimeVfiPro._update_discord(app)
            self.assertIsNone(app.discord.wanted)


def frame(kind, message):
    data = json.dumps(message).encode()
    return struct.pack("<II", kind, len(data)) + data


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class OnicaptionTests(unittest.TestCase):
    BODY = os.urandom(700_000)

    def setUp(self):
        import http.server
        import threading

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "user").mkdir()
        self.served, self.asked, self.drops = {}, [], 0
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                first = int(self.headers["Range"].removeprefix("bytes=").split("-")[0])
                test.asked.append((self.path, first))
                part = test.served[self.path][first:]
                self.send_response(206)
                self.send_header("Content-Length", str(len(part)))
                self.end_headers()
                if test.drops:
                    test.drops -= 1
                    part = part[:100_000]
                self.wfile.write(part)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}"
        llama = io.BytesIO()
        with zipfile.ZipFile(llama, "w") as package:
            package.writestr("llama-server.exe", "server")
        wheel = io.BytesIO()
        with zipfile.ZipFile(wheel, "w") as package:
            package.writestr("tool/__init__.py", "")
            package.writestr("tool-1.data/platlib/extra.py", "")
            package.writestr("tool-1.data/scripts/tool.exe", "")
        source = io.BytesIO()
        with tarfile.open(fileobj=source, mode="w:gz") as tar:
            for name in ("old-1/setup.py", "old-1/LICENSE", "old-1/src/old/__init__.py"):
                tar.addfile(tarfile.TarInfo(name))
        big = self.file("models/a/model.bin", self.BODY)
        server_zip = self.file("llama/", llama.getvalue())
        packages = tuple(
            onicaption.Package(file.url, file.size, file.sha256, inside) for file, inside in
            ((self.file("tool.whl", wheel.getvalue()), ""), (self.file("old.tar.gz", source.getvalue()), "src/old")))
        files = {
            "base": (big, self.file("torch/model.pt", b"timing")),
            "translate": (self.file("models/b/b.gguf", b"b"), server_zip),
            "lyrics": (self.file("models/c/c.gguf", b"c"), server_zip),
        }
        for patcher in (
            patch.multiple(onicaption, FILES=files, PACKAGES=packages),
            patch.dict(os.environ, {"USERPROFILE": str(self.root / "user")}),
            patch.object(onicaption.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr="")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("TORCH_HOME", "XDG_CACHE_HOME"):
            os.environ.pop(name, None)
        self.home = self.root / "user" / ".katapas"

    def file(self, place, body):
        name = f"/{len(self.served)}-{place.strip('/').replace('/', '-')}"
        self.served[name] = body
        return onicaption.File(place, self.address + name, len(body), hashlib.sha256(body).hexdigest())

    def install(self, part="base", stop_at=None, **options):
        import threading
        import urllib.request

        cancelled, seen = threading.Event(), []

        def progress(done, total, stage):
            seen.append((done, total))
            if stop_at is not None and done >= stop_at:
                cancelled.set()

        with patch.object(cancelled, "wait", side_effect=lambda seconds: cancelled.is_set()):
            onicaption.install(part, lambda request: urllib.request.urlopen(request, timeout=10), progress, cancelled,
                               self.root / "Oniflow" / "runtime", ROOT / "assets" / "python-venv.exe", **options)
        return seen

    def test_download_goes_on_after_cancel_and_dropped_connection(self):
        with self.assertRaises(onicaption.Cancelled):
            self.install(stop_at=300_000)
        self.assertFalse(onicaption.ready("base"))
        self.assertTrue(onicaption.removable("base"))
        kept = (self.home / "models" / "a" / "model.bin.part").stat().st_size
        self.assertGreater(kept, 0)
        self.drops, self.asked[:] = 1, []
        seen = self.install()
        self.assertEqual([first for name, first in self.asked if "model.bin" in name], [kept, kept + 100_000])
        self.assertEqual(seen[-1][0], seen[-1][1])
        self.assertEqual((self.home / "models" / "a" / "model.bin").read_bytes(), self.BODY)
        self.assertTrue(onicaption.ready("base"))
        self.assertFalse((self.home / "downloads").exists())
        self.asked.clear()
        self.install()
        self.assertEqual(self.asked, [])  # already there

    def test_damaged_download_is_not_used(self):
        name = next(name for name in self.served if "model.bin" in name)
        self.served[name] = bytes(len(self.BODY))
        with self.assertRaisesRegex(ValueError, "damaged"):
            self.install()
        self.assertEqual([p.name for p in (self.home / "models" / "a").iterdir()], [])

    def test_too_little_space_stops_before_the_download(self):
        with patch.object(onicaption.shutil, "disk_usage", return_value=SimpleNamespace(free=10**6)), \
                self.assertRaisesRegex(OSError, "not enough space"):
            self.install()
        self.assertEqual(self.asked, [])

    def test_files_of_the_user_are_neither_replaced_nor_deleted(self):
        (self.home / "models" / "a").mkdir(parents=True)
        model = self.home / "models" / "a" / "model.bin"
        model.write_bytes(bytes(len(self.BODY)))  # same size: used as it is
        python = self.home / "venv" / "Scripts" / "python.exe"
        python.parent.mkdir(parents=True)
        python.write_text("mine")
        self.install()
        self.assertTrue(onicaption.ready("base"))
        self.assertFalse(onicaption.reconnect(self.root / "moved"))
        onicaption.remove("base")
        self.assertEqual(model.read_bytes(), bytes(len(self.BODY)))
        self.assertEqual(python.read_text(), "mine")
        model.write_bytes(b"another model")
        with self.assertRaisesRegex(OSError, "not from Oniflow"):
            self.install()
        self.assertEqual(model.read_bytes(), b"another model")

    def test_remove_keeps_transcripts_and_what_another_part_uses(self):
        transcript = self.home / "transcripts" / "song.json"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("words")
        for part in onicaption.FILES:
            self.install(part)
        self.assertEqual(len([name for name, _ in self.asked if "llama" in name]), 1)
        onicaption.remove("translate")
        self.assertTrue(onicaption.ready("lyrics"))
        self.assertFalse(onicaption.removable("translate"))
        onicaption.remove("lyrics")
        onicaption.remove("base")
        self.assertEqual(transcript.read_text(), "words")
        left = {path.name for path in self.home.iterdir()}
        self.assertEqual(left, {"transcripts", "oniflow.json", "oniflow.lock"})
        self.assertFalse(any(map(onicaption.removable, onicaption.FILES)))

    def test_models_can_be_kept_in_another_folder(self):
        other = self.root / "other drive"
        other.mkdir()
        onicaption.use_folder(other)
        self.install()
        real = other / onicaption.MODELS_NAME
        self.assertTrue((real / "a" / "model.bin").is_file())
        self.assertEqual((self.home / "models" / "a" / "model.bin").read_bytes(), self.BODY)
        self.assertEqual(onicaption.models_folder(), real)
        self.assertFalse(onicaption.can_choose_folder())
        with self.assertRaises(OSError):
            onicaption.use_folder(None)
        real.rename(other / "gone")  # like a drive that is not there
        self.assertFalse(onicaption.ready("base"))
        with self.assertRaisesRegex(OSError, "cannot be reached"):
            self.install()
        (other / "gone").rename(real)
        onicaption.remove("base")
        self.assertFalse(os.path.lexists(self.home / "models"))
        self.assertEqual(list(other.iterdir()), [])
        self.assertIn("drive of this PC", onicaption.check_folder(Path("//server/share")))

    def test_python_follows_oniflow_when_it_moves(self):
        self.install()
        venv = self.home / "venv"
        packages = venv / "Lib" / "site-packages"
        for name in ("tool/__init__.py", "extra.py", "old/__init__.py", "old/LICENSE"):
            self.assertTrue((packages / name).is_file(), name)
        self.assertFalse((packages / "tool-1.data").exists())
        self.assertIn("sys.base_prefix", (packages / "oniflow.pth").read_text())
        self.assertFalse(onicaption.reconnect(self.root / "Oniflow" / "runtime"))
        self.assertTrue(onicaption.reconnect(self.root / "moved é"))
        self.assertIn(f"home = {self.root / 'moved é'}\n", (venv / "pyvenv.cfg").read_text(encoding="utf-8"))
        with patch.object(onicaption, "PYTHON_KEY", "newer packages"):
            self.assertFalse(onicaption.ready("base"))
            self.assertEqual(onicaption.missing("base"), list(onicaption.PACKAGES))

    def test_repair_replaces_only_damaged_and_missing_files(self):
        self.install()
        self.install("lyrics")
        model = self.home / "models" / "a" / "model.bin"
        model.write_bytes(bytes(len(self.BODY)))  # the size still fits
        onicaption.path_of("torch/model.pt").unlink()
        self.assertFalse(onicaption.ready("base"))
        self.asked.clear()
        said = []
        self.install(repair=True, log=said.append)
        self.assertEqual(model.read_bytes(), self.BODY)
        self.assertEqual({name.split("-", 1)[1] for name, _ in self.asked}, {"models-a-model.bin", "torch-model.pt"})
        self.assertIn("models/a/model.bin is damaged", said)
        self.assertTrue(any("GB free" in line for line in said))
        # Packages that do not load any more are put there again.
        self.asked.clear()
        answers = [SimpleNamespace(returncode=1, stderr="No module named 'tool'"), SimpleNamespace(returncode=0, stderr="")]
        with patch.object(onicaption.subprocess, "run", side_effect=answers):
            self.install(repair=True)
        self.assertEqual(len(self.asked), len(onicaption.PACKAGES))
        self.assertTrue(onicaption.ready("base"))

    def test_failed_file_and_free_space_are_logged(self):
        said, name = [], next(name for name in self.served if "model.bin" in name)
        self.served[name] = bytes(len(self.BODY))
        with self.assertRaises(ValueError):
            self.install(log=said.append)
        self.assertRegex(said[-1], r"^models/a/model.bin failed; [\d.]+ GB free$")

    def test_a_package_cannot_write_outside_its_folder(self):
        bad = self.root / "bad.whl"
        with zipfile.ZipFile(bad, "w") as package:
            package.writestr("../outside.py", "")
        with self.assertRaisesRegex(ValueError, "unsafe"):
            onicaption._unpack(bad, self.root / "packages")
        self.assertFalse((self.root / "outside.py").exists())

    def test_only_cards_that_can_run_it(self):
        with patch.object(onicaption, "_read_torch", return_value=onicaption.TORCH):
            for capability, answer in (("", "NVIDIA"), ("6.1", "not tried"), ("7.5", ""), ("12.0", "")):
                reason = onicaption.unsupported("Card", capability, ROOT)
                self.assertTrue(answer in reason if answer else not reason, reason)
        with patch.object(onicaption, "_read_torch", return_value="2.8.0+cu126"):
            self.assertIn("Setup", onicaption.unsupported("Card", "8.9", ROOT))

    def test_panel_is_installed_and_removed_without_its_engine(self):
        with patch.dict(os.environ, {"APPDATA": str(self.root)}), \
                patch.object(anime_vfi_gui, "_allow_unsigned_cep_panels") as allow:
            target = anime_vfi_gui.install_onicaption()
            self.assertTrue((target / "engine" / "transcribe.py").is_file())
            allow.assert_called_once()
            self.assertEqual(anime_vfi_gui.ae_extension_installed_version(anime_vfi_gui.ONICAPTION_ID),
                             anime_vfi_gui.APP_VERSION)
            self.home.mkdir()
            anime_vfi_gui.remove_onicaption()
            self.assertFalse(anime_vfi_gui.onicaption_installed())
            self.assertTrue(self.home.is_dir())
            # A panel put there by hand is not renewed.
            (target / "CSXS").mkdir(parents=True)
            (target / "CSXS" / "manifest.xml").write_text("mine")
            anime_vfi_gui.AnimeVfiPro._refresh_onicaption(MagicMock())
            self.assertEqual((target / "CSXS" / "manifest.xml").read_text(), "mine")


class OnicaptionContractTests(unittest.TestCase):
    def test_panel_finds_what_is_downloaded(self):
        source = ROOT / "onicaption-extension"
        code = "".join(path.read_text(encoding="utf-8") for path in (source / "engine").glob("*.py"))
        for file in (file for files in onicaption.FILES.values() for file in files):
            for name in file.place.strip("/").split("/")[:2] if "large-v3" in file.place else file.place.strip("/").split("/"):
                if not file.place.startswith("torch/"):
                    self.assertIn(f'"{name}"', code)
            self.assertRegex(file.sha256, "^[0-9a-f]{64}$")
            if "huggingface.co" in file.url:
                self.assertRegex(file.url, "/resolve/[0-9a-f]{40}/")  # one version, whatever its maker changes
        panel = (source / "panel" / "main.js").read_text(encoding="utf-8")
        self.assertIn('path.join(HOME, "venv", "Scripts", "python.exe")', panel)
        manifest = (source / "CSXS" / "manifest.xml").read_text(encoding="utf-8")
        self.assertIn(f'ExtensionBundleId="{anime_vfi_gui.ONICAPTION_ID}"', manifest)
        self.assertFalse(list(source.rglob("__pycache__")))

    def test_log_hides_the_name_of_the_windows_account(self):
        with patch.dict(os.environ, {"USERPROFILE": r"E:\People\Jane Doe"}):
            said = onicaption.masked(r"in use: 'E:\People\Jane Doe\.katapas\a' e:/people/jane doe/b C:\Users\other\c")
        self.assertEqual(said, r"in use: '~\.katapas\a' ~/b ~\c")


if __name__ == "__main__":
    unittest.main()
