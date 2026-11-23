import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import stat
import tempfile
import threading
import unittest


SPEC = importlib.util.spec_from_file_location("router_probe", Path(__file__).parents[1] / "router_probe.py")
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)

MAC = "02:00:00:00:00:01"


class FakeRouter(BaseHTTPRequestHandler):
    realm = "Test Challenger"
    challenge = "abc123"

    def log_message(self, *_):
        pass

    def reply(self, status, value, headers=None):
        raw = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.requests.append(("GET", self.path))
        if self.path == "/auth":
            self.reply(401, {}, {
                "X-NDM-Realm": self.realm,
                "X-NDM-Challenge": self.challenge,
                "Set-Cookie": "random_session_name=initial; Path=/; HttpOnly",
            })
            return
        if self.path == "/rci/show/system" and self.server.redirect:
            self.reply(302, {}, {"Location": self.server.redirect})
            return
        authenticated = "random_session_name=logged-in" in self.headers.get("Cookie", "")
        if not authenticated or self.server.expire_once:
            self.server.expire_once = False
            self.reply(401, {})
            return
        self.reply(200, self.server.responses.get(self.path, {}))

    def do_POST(self):
        self.server.requests.append(("POST", self.path))
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        digest = hashlib.md5(b"admin:Test Challenger:secret").hexdigest()
        expected = hashlib.sha256((self.challenge + digest).encode()).hexdigest()
        if (
            self.path == "/auth"
            and value == {"login": "admin", "password": expected}
            and "random_session_name=initial" in self.headers.get("Cookie", "")
        ):
            self.reply(200, {}, {"Set-Cookie": "random_session_name=logged-in; Path=/; HttpOnly"})
        else:
            self.reply(401, {})


class RciTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeRouter)
        self.server.requests = []
        self.server.redirect = None
        self.server.expire_once = False
        self.server.responses = {
            "/rci/show/system": {"uptime": 123},
            "/rci/show/version": {"title": "5.1.8", "model": "Test Challenger"},
            "/rci/show/ip/hotspot": {"host": [{"mac": MAC, "ip": "192.0.2.10", "active": True}]},
            "/rci/show/associations": {"station": []},
            "/rci/show/interface": {},
        }
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.client = probe.RciClient(self.url, "admin", lambda: "secret")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_challenge_auth_preserves_random_cookie_and_uses_hash(self):
        self.assertEqual(self.client.read("system"), {"uptime": 123})
        self.assertEqual(self.server.requests, [
            ("GET", "/rci/show/system"), ("GET", "/auth"),
            ("POST", "/auth"), ("GET", "/rci/show/system"),
        ])

    def test_expired_session_reauthenticates_once(self):
        self.client.read("system")
        self.server.expire_once = True
        self.assertEqual(self.client.read("system"), {"uptime": 123})
        self.assertEqual(self.server.requests.count(("POST", "/auth")), 2)

    def test_bad_password_stops_snapshot_without_retrying_each_source(self):
        client = probe.RciClient(self.url, "admin", lambda: "wrong")
        snapshot = probe.collect_snapshot(client)
        self.assertEqual(self.server.requests.count(("POST", "/auth")), 1)
        self.assertEqual(snapshot["observations"]["version"]["error"], "auth_http_401")
        self.assertEqual(snapshot["observations"]["associations"]["error"], "skipped_after_auth_failure")
        self.assertFalse(snapshot["normalized"]["associations_complete"])

    def test_redirect_is_not_followed(self):
        self.server.redirect = self.url + "/should-not-be-called"
        with self.assertRaisesRegex(probe.RouterError, "http_302"):
            self.client.read("system")
        self.assertEqual(self.server.requests, [("GET", "/rci/show/system")])

    def test_embedded_rci_error_is_not_success(self):
        self.server.responses["/rci/show/system"] = {
            "show": {"status": [{"status": "error", "message": "private data"}]}
        }
        with self.assertRaisesRegex(probe.RouterError, "^rci_error$"):
            self.client.read("system")

    def test_native_config_writes_are_blocked(self):
        with self.assertRaises(ValueError):
            self.client._request("/rci/show/system", {"anything": True})
        with self.assertRaises(ValueError):
            self.client._request("/rci/")
        self.assertEqual(self.server.requests, [])

    def test_snapshot_never_calls_config_endpoint(self):
        snapshot = probe.collect_snapshot(self.client)
        self.assertEqual(snapshot["normalized"]["devices"][0]["wifi_observation"], "not_associated")
        self.assertTrue(snapshot["normalized"]["associations_complete"])
        self.assertEqual([path for method, path in self.server.requests if method == "POST"], ["/auth"])
        self.assertNotIn(("GET", "/rci/"), self.server.requests)


class NormalizationTests(unittest.TestCase):
    def observations(self, associations, hosts=None):
        return {
            "hotspot": {"data": {"host": hosts or [{"mac": MAC, "ip": "192.0.2.10", "active": True}]}},
            "associations": associations,
        }

    def test_active_dhcp_record_does_not_prove_wifi_presence(self):
        value = probe.normalize_devices(self.observations({"data": {"station": []}}))
        self.assertEqual(value["devices"][0]["wifi_observation"], "not_associated")

    def test_failed_or_unrecognized_observation_is_unknown(self):
        for observation in ({"error": "network_error"}, {"data": []}, {"data": {}}):
            with self.subTest(observation=observation):
                value = probe.normalize_devices(self.observations(observation))
                self.assertFalse(value["associations_complete"])
                self.assertEqual(value["devices"][0]["wifi_observation"], "unknown")

    def test_multiple_radios_join_by_mac_and_keep_positive_evidence(self):
        value = probe.normalize_devices(self.observations({"data": {"station": [
            {"mac": MAC.upper(), "ap": "WifiMaster0/AccessPoint0"},
            {"mac": MAC.replace(":", "-"), "ap": "WifiMaster1/AccessPoint0"},
            {"unexpected": "invalid"},
        ]}}))
        self.assertFalse(value["associations_complete"])
        self.assertEqual(len(value["devices"]), 1)
        self.assertEqual(len(value["devices"][0]["associations"]), 2)
        self.assertEqual(value["devices"][0]["wifi_observation"], "associated")

    def test_private_snapshot_permissions_replace_existing_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "snapshot.json"
            path.write_text("old")
            path.chmod(0o644)
            probe.write_private_json(path, {"ok": True})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(path.read_text()), {"ok": True})

    def test_preview_requires_exact_mac_and_ip_and_disables_writes(self):
        snapshot = {"normalized": probe.normalize_devices(self.observations({"data": {"station": []}}))}
        with self.assertRaises(ValueError):
            probe.access_preview(snapshot, MAC, "192.0.2.99", "deny")
        preview = probe.access_preview(snapshot, MAC, "192.0.2.10", "deny")
        self.assertFalse(preview["write_enabled"])
        self.assertEqual(preview["proposed_request"]["body"]["ip"]["hotspot"]["host"], {"mac": MAC, "deny": True})

    def test_url_cannot_embed_credentials_or_paths(self):
        for url in ("http://admin:secret@192.0.2.1", "http://192.0.2.1/rci/", "file:///tmp/secret", "http://192.0.2.1?a=b"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                probe.RciClient(url, "admin", lambda: "secret")


if __name__ == "__main__":
    unittest.main()
