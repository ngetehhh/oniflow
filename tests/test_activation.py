import json
import http.cookiejar
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.parse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import activation_server


class ActivationServerTests(unittest.TestCase):
    def request(self, endpoint, payload):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{endpoint}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_register_activate_status_and_consume(self):
        with tempfile.TemporaryDirectory() as directory:
            original = activation_server.DATABASE
            activation_server.DATABASE = Path(directory) / "activation.db"
            connection = activation_server.connect()
            connection.execute(
                "INSERT INTO codes(code, days, max_devices, created_at) VALUES (?, ?, ?, ?)",
                ("FRIEND-30D", 30, 1, activation_server.now().isoformat()),
            )
            connection.commit()
            connection.close()
            server = activation_server.ThreadingHTTPServer(("127.0.0.1", 0), activation_server.Handler)
            self.port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                registered = self.request("/register", {"device_id": "device-a", "device_name": "Test PC"})
                self.assertTrue(registered["ok"])
                self.assertEqual(registered["clips_available"], 15)
                activated = self.request(
                    "/activate", {"code": "FRIEND-30D", "device_id": "device-a", "device_name": "Test PC"}
                )
                self.assertTrue(activated["pro"])
                status = self.request("/status", {"device_id": "device-a", "token": activated["token"]})
                self.assertTrue(status["pro"])
                consumed = self.request("/consume", {"device_id": "device-a", "token": activated["token"]})
                self.assertEqual(consumed["clips_used"], 0)
            finally:
                server.shutdown()
                server.server_close()
                activation_server.DATABASE = original

    def test_trial_and_license_codes_give_licenses_the_app_accepts(self):
        """Uses a throwaway key pair, so the owner's private key is not needed or read."""
        import base64
        import urllib.error
        from datetime import timedelta
        from unittest.mock import patch

        import offline_license
        try:
            import offline_license_admin  # noqa: F401  (owner-only, not in the public repository)
        except ImportError:
            self.skipTest("the owner-only signing tool is not here")

        def number(value):
            return base64.b64encode(value.to_bytes((value.bit_length() + 7) // 8, "big")).decode()

        p, q = (1 << 521) - 1, (1 << 607) - 1  # Mersenne primes: fine for a test, never for a real key
        public = {"modulus": number(p * q), "exponent": number(65537)}
        private = {"modulus": public["modulus"], "private_exponent": number(pow(65537, -1, (p - 1) * (q - 1)))}
        first, second = "-".join(["AAAAAAAA"] * 4), "-".join(["BBBBBBBB"] * 4)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "public.json").write_text(json.dumps(public))
            (folder / "private.json").write_text(json.dumps(private))

            def check(answer, device, when=None):
                (folder / "license.json").write_text(json.dumps(answer["license"]))
                with patch.object(offline_license, "public_key_is_trusted", return_value=True):
                    return offline_license.verify_license(folder / "license.json", folder / "public.json", device, when)[0]

            def refused(endpoint, payload):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.request(endpoint, payload)
                message = json.loads(caught.exception.read())["error"]
                caught.exception.close()
                return message

            clock = [activation_server.now()]
            with patch.object(activation_server, "DATABASE", folder / "a.db"), \
                    patch.object(activation_server, "LICENSE_KEY", folder / "missing.json"), \
                    patch.object(activation_server, "now", lambda: clock[0]):
                connection = activation_server.connect()
                for code, days in (("LIFETIME", 0), ("MONTH", 30)):
                    connection.execute("INSERT INTO codes(code, days, max_devices, created_at) VALUES (?, ?, 1, ?)",
                                       (code, days, clock[0].isoformat()))
                connection.commit()
                connection.close()
                server = activation_server.ThreadingHTTPServer(("127.0.0.1", 0), activation_server.Handler)
                self.port = server.server_address[1]
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    start = clock[0]
                    self.assertIn("not set up", refused("/trial", {"device_id": first}))
                    self.assertIn("not set up", refused("/license", {"device_id": first, "code": "LIFETIME"}))
                    activation_server.LICENSE_KEY = folder / "private.json"

                    clock[0] = start + timedelta(days=2)  # The failed try above did not start the trial.
                    trial = self.request("/trial", {"device_id": first})
                    self.assertTrue(check(trial, first, clock[0]))
                    self.assertFalse(check(trial, second, clock[0]))
                    self.assertFalse(check(trial, first, clock[0] + timedelta(days=7, seconds=1)))
                    ends = trial["license"]["payload"]["expires_at"]
                    clock[0] += timedelta(days=3)
                    self.assertEqual(self.request("/trial", {"device_id": first})["license"]["payload"]["expires_at"], ends)
                    clock[0] += timedelta(days=5)
                    self.assertIn("has ended", refused("/trial", {"device_id": first}))

                    lifetime = self.request("/license", {"device_id": second, "code": " lifetime "})
                    self.assertTrue(check(lifetime, second, clock[0] + timedelta(days=9999)))
                    self.request("/license", {"device_id": second, "code": "LIFETIME"})  # reinstalled
                    self.assertIn("device limit", refused("/license", {"device_id": first, "code": "LIFETIME"}))
                    self.assertIn("invalid", refused("/license", {"device_id": first, "code": "NOPE"}))
                    self.assertIn("Device ID", refused("/license", {"device_id": "x", "code": "LIFETIME"}))

                    month = self.request("/license", {"device_id": first, "code": "MONTH"})["license"]["payload"]
                    clock[0] += timedelta(days=10)
                    again = self.request("/license", {"device_id": first, "code": "MONTH"})["license"]["payload"]
                    self.assertEqual(month["expires_at"], again["expires_at"])  # asking again adds no time
                    clock[0] += timedelta(days=21)
                    self.assertIn("expired", refused("/license", {"device_id": first, "code": "MONTH"}))
                finally:
                    server.shutdown()
                    server.server_close()

    def test_root_redirects_to_admin_login(self):
        with tempfile.TemporaryDirectory() as directory:
            original = activation_server.DATABASE
            original_password = activation_server.ADMIN_PASSWORD
            activation_server.DATABASE = Path(directory) / "activation.db"
            activation_server.ADMIN_PASSWORD = "test-password"
            server = activation_server.ThreadingHTTPServer(("127.0.0.1", 0), activation_server.Handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as response:
                    body = response.read().decode("utf-8")
                self.assertIn("Sign in to manage access codes and devices.", body)
            finally:
                server.shutdown()
                server.server_close()
                activation_server.DATABASE = original
                activation_server.ADMIN_PASSWORD = original_password

    def test_admin_dashboard_login_and_create_code(self):
        with tempfile.TemporaryDirectory() as directory:
            original = activation_server.DATABASE
            original_password = activation_server.ADMIN_PASSWORD
            activation_server.DATABASE = Path(directory) / "activation.db"
            activation_server.ADMIN_PASSWORD = "test-password"
            activation_server.ADMIN_SESSIONS.clear()
            activation_server.connect().close()
            server = activation_server.ThreadingHTTPServer(("127.0.0.1", 0), activation_server.Handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            try:
                login = urllib.request.Request(
                    f"http://127.0.0.1:{port}/admin/login",
                    data=urllib.parse.urlencode({"password": "test-password"}).encode(),
                    method="POST",
                )
                dashboard = opener.open(login, timeout=3).read().decode()
                self.assertIn("Create Access Code", dashboard)
                csrf = activation_server.ADMIN_SESSIONS[next(iter(activation_server.ADMIN_SESSIONS))]
                create = urllib.request.Request(
                    f"http://127.0.0.1:{port}/admin/codes/create",
                    data=urllib.parse.urlencode(
                        {"csrf": csrf, "code": "DASHBOARD-30D", "days": "30", "devices": "2"}
                    ).encode(),
                    method="POST",
                )
                result = opener.open(create, timeout=3).read().decode()
                self.assertIn("DASHBOARD-30D", result)
            finally:
                server.shutdown()
                server.server_close()
                activation_server.DATABASE = original
                activation_server.ADMIN_PASSWORD = original_password
                activation_server.ADMIN_SESSIONS.clear()


if __name__ == "__main__":
    unittest.main()
