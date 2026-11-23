from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
import temporary_access_test as access


MAC = "02:00:00:00:00:01"
IP = "192.0.2.10"
MANAGEMENT_IP = "192.0.2.20"


class FakeClient:
    base_url = "http://192.0.2.1"
    target_mac = MAC
    test_name = "network-probe-020000000001"

    def __init__(self):
        self.calls = []
        self.known = {}
        self.rules = []
        self.host = {"mac": MAC, "ip": IP, "registered": False, "access": "permit", "policy": ""}
        self.associations = {"station": [{"mac": MAC, "authenticated": True}]}
        self.error_after_register = False
        self.error_after_deny = False
        self.error_after_unregister = False
        self.refuse_unregister = False

    def read(self, source):
        if source == "hotspot":
            return {"host": [deepcopy(self.host), {"mac": "02:00:00:00:00:02", "ip": MANAGEMENT_IP}]}
        if source == "associations":
            return deepcopy(self.associations)
        raise AssertionError(source)

    def read_config(self, source):
        return deepcopy(self.known if source == "known" else self.rules)

    def register(self):
        self.calls.append("register")
        self.known[self.test_name] = {"mac": MAC}
        self.rules = [{"mac": MAC, "access": "permit", "permit": True}]
        self.host["registered"] = True
        if self.error_after_register:
            raise access.RouterError("network_error")

    def deny(self):
        self.calls.append("deny")
        self.rules = [{"mac": MAC, "access": "deny", "deny": True}]
        self.host["access"] = "deny"
        if self.error_after_deny:
            raise access.RouterError("network_error")

    def unregister(self):
        self.calls.append("unregister")
        if self.refuse_unregister:
            raise access.RouterError("network_error")
        self.known = {}
        self.rules = []
        self.host.update(registered=False, access="permit")
        if self.error_after_unregister:
            self.error_after_unregister = False
            raise access.RouterError("network_error")


class TemporaryTestTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.temporary = tempfile.TemporaryDirectory()
        self.report = Path(self.temporary.name) / "report.json"
        self.sleeps = []

    def tearDown(self):
        self.temporary.cleanup()

    def run_experiment(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return access.run_test(self.client, IP, MANAGEMENT_IP, 5, self.report,
                                   sleep=self.sleeps.append, monotonic=lambda: 0, **kwargs)

    def test_restores_registration_and_deny_after_timer(self):
        report = self.run_experiment()
        self.assertEqual(self.client.calls, ["register", "deny", "unregister"])
        self.assertEqual(self.sleeps, [5])
        self.assertTrue(report["restored"])
        self.assertEqual(report["phase"], "restored")
        self.assertEqual(self.client.known, {})
        self.assertEqual(self.client.rules, [])
        self.assertEqual(self.report.stat().st_mode & 0o777, 0o600)
        self.assertEqual(report["traffic_result"], "requires_observation_on_phone")

    def test_ambiguous_registration_timeout_still_removes_applied_change(self):
        self.client.error_after_register = True
        with self.assertRaisesRegex(access.RouterError, "network_error"):
            self.run_experiment()
        self.assertEqual(self.client.calls, ["register", "unregister"])
        self.assertEqual(self.client.known, {})
        self.assertTrue(json.loads(self.report.read_text())["restored"])

    def test_ambiguous_deny_timeout_still_restores_access(self):
        self.client.error_after_deny = True
        with self.assertRaisesRegex(access.RouterError, "network_error"):
            self.run_experiment()
        self.assertEqual(self.client.calls, ["register", "deny", "unregister"])
        self.assertEqual(self.client.host["access"], "permit")
        self.assertTrue(json.loads(self.report.read_text())["restored"])

    def test_ambiguous_cleanup_timeout_verifies_actual_clean_state(self):
        self.client.error_after_unregister = True
        report = self.run_experiment()
        self.assertTrue(report["restored"])
        self.assertEqual(self.client.calls.count("unregister"), 1)

    def test_interruption_during_block_still_restores(self):
        def interrupted(_seconds):
            raise KeyboardInterrupt

        with redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            access.run_test(self.client, IP, MANAGEMENT_IP, 5, self.report,
                            sleep=interrupted, monotonic=lambda: 0)
        self.assertEqual(self.client.rules, [])
        self.assertTrue(json.loads(self.report.read_text())["restored"])

    def test_failed_cleanup_is_reported_as_manual_restore(self):
        self.client.refuse_unregister = True
        with self.assertRaisesRegex(access.RouterError, "manual_restore_required"):
            self.run_experiment()
        report = json.loads(self.report.read_text())
        self.assertFalse(report["restored"])
        self.assertEqual(report["phase"], "manual_restore_required")
        self.assertEqual(self.client.calls.count("unregister"), 3)

    def test_existing_registered_device_is_not_modified(self):
        self.client.host["registered"] = True
        with self.assertRaisesRegex(access.RouterError, "test_requires_unregistered"):
            self.run_experiment()
        self.assertEqual(self.client.calls, [])

    def test_management_ip_is_protected(self):
        with self.assertRaisesRegex(access.RouterError, "protected_management_ip"):
            access.prepare(self.client, MANAGEMENT_IP, MANAGEMENT_IP)
        self.assertEqual(self.client.calls, [])

    def test_ip_reassignment_is_not_accepted(self):
        with self.assertRaisesRegex(access.RouterError, "target_mac_ip_changed"):
            access.prepare(self.client, "192.0.2.11", MANAGEMENT_IP)
        self.assertEqual(self.client.calls, [])

    def test_unknown_or_unauthenticated_wifi_state_cannot_start_test(self):
        for associations in ({}, {"station": [{"mac": MAC, "authenticated": False}]}):
            with self.subTest(associations=associations):
                self.client.associations = associations
                with self.assertRaises(access.RouterError):
                    self.run_experiment()
                self.assertEqual(self.client.calls, [])

    def test_nondefault_policy_cannot_be_overwritten(self):
        self.client.host["policy"] = "Policy99"
        with self.assertRaisesRegex(access.RouterError, "test_requires_default"):
            self.run_experiment()
        self.assertEqual(self.client.calls, [])

    def test_other_registration_owner_is_not_deleted(self):
        self.client.known = {"someone-else": {"mac": MAC}}
        with self.assertRaisesRegex(access.RouterError, "restore_registration_ownership_changed"):
            access.restore(self.client)
        self.assertEqual(self.client.calls, [])


class WriteScopeTests(unittest.TestCase):
    def test_writes_use_only_selected_mac_and_expected_endpoints(self):
        client = access.AccessTestClient("http://192.0.2.1", "admin", lambda: "secret", target_mac=MAC)
        requests = []

        def exchange(path, payload):
            requests.append((path, payload))
            return 200, {}, b'{"status":[{"status":"message"}]}'

        client._exchange = exchange
        client.register()
        client.deny()
        client.unregister()
        self.assertEqual(requests, [
            ("/rci/known/host", {"mac": MAC, "name": client.test_name}),
            ("/rci/ip/hotspot/host", {"mac": MAC, "deny": True}),
            ("/rci/known/host", {"mac": MAC, "no": True}),
        ])
        with self.assertRaises(ValueError):
            client._access_request("access", {"mac": "02:00:00:00:00:ff", "deny": True})
        with self.assertRaises(ValueError):
            client._access_request("access", {"mac": MAC, "policy": "other"})
        self.assertEqual(len(requests), 3)


if __name__ == "__main__":
    unittest.main()
