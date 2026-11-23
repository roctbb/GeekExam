from contextlib import redirect_stdout
from copy import deepcopy
import io
import ipaddress
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
import platform_only_test as platform


MAC = "02:00:00:00:00:01"
PHONE = "192.0.2.139"
ROUTER = "192.0.2.1"
MANAGEMENT = "192.0.2.54"
SERVER = "93.184.215.14"
ACL = "CP_TEST_020000000001_1234abcd"


class Clock:
    def __init__(self):
        self.now = 0

    def sleep(self, seconds):
        self.now += seconds


class FakeClient:
    base_url = "http://192.0.2.1"
    router_ip = ROUTER
    target_mac = MAC
    target_ip = PHONE
    server_ip = SERVER
    acl_name = ACL

    def __init__(self):
        self.rules = platform.make_rules(PHONE, SERVER, ROUTER)
        self.rows = []
        self.binding_rows = []
        self.calls = []
        self.host = {"mac": MAC, "ip": PHONE, "access": "permit", "policy": "", "registered": False, "interface": {"id": "Bridge0"}}
        self.ipv6_routes = {"route6": [{"destination": "fd00:1234::/64", "interface": "Bridge0"}]}
        self.reverse_rule_order = False
        self.fail_create_after_commit = False
        self.fail_attach_after_commit = False
        self.fail_delete = False
        self.add_other_binding_during_create = False

    def read(self, source):
        if source == "hotspot":
            return {"host": [deepcopy(self.host), {"mac": "02:00:00:00:00:02", "ip": MANAGEMENT}]}
        if source == "associations":
            return {"station": [{"mac": MAC, "authenticated": True}]}
        raise AssertionError(source)

    def config(self, source):
        if source == "acls":
            return deepcopy(self.rows) if self.rows else {}
        if source == "bridge_ip":
            result = {"address": {"address": ROUTER, "mask": "255.255.255.0"}}
            if self.binding_rows:
                result["access-group"] = deepcopy(self.binding_rows)
            return result
        if source == "ipv6_routes":
            return deepcopy(self.ipv6_routes)
        raise AssertionError(source)

    def create(self):
        self.calls.append("create")
        rows = [{**row, "acl": ACL, "index": str(index)} for index, row in enumerate(self.rules)]
        self.rows.extend(reversed(rows) if self.reverse_rule_order else rows)
        if self.add_other_binding_during_create:
            self.binding_rows.append({"acl": "OTHER", "direction": "in"})
        if self.fail_create_after_commit:
            raise platform.RouterError("network_error")

    def attach(self):
        self.calls.append("attach")
        self.binding_rows.append({"acl": ACL, "direction": "in"})
        if self.fail_attach_after_commit:
            raise platform.RouterError("network_error")

    def detach(self):
        self.calls.append("detach")
        self.binding_rows = [entry for entry in self.binding_rows if entry["acl"] != ACL]

    def delete(self):
        self.calls.append("delete")
        if self.fail_delete:
            raise platform.RouterError("network_error")
        self.rows = [row for row in self.rows if row["acl"] != ACL]

    def binding_payload(self, remove=False):
        return {"acl": ACL, "remove": remove}

    def delete_payload(self):
        return {"acl": ACL, "delete": True}


class PlatformRulesTests(unittest.TestCase):
    def action(self, src, dst, protocol, dst_port, src_port=12345):
        for item in platform.make_rules(PHONE, SERVER, ROUTER):
            if item["protocol"] not in {"ip", protocol}:
                continue
            if any(ipaddress.IPv4Address(value) not in ipaddress.IPv4Network(f"{item[field]}/{item[field + '-mask']}")
                   for field, value in (("source", src), ("destination", dst))):
                continue
            if "destination-port" in item and int(item["destination-port"]) != dst_port:
                continue
            if "source-port" in item and int(item["source-port"]) != src_port:
                continue
            return item["action"]
        return "unmatched"

    def test_only_platform_https_and_local_dns_dhcp_are_allowed_for_phone(self):
        self.assertEqual(self.action(PHONE, SERVER, "tcp", 443), "permit")
        for protocol in ("tcp", "udp"):
            self.assertEqual(self.action(PHONE, ROUTER, protocol, 53), "permit")
        self.assertEqual(self.action(PHONE, ROUTER, "udp", 67, 68), "permit")
        self.assertEqual(self.action(PHONE, "255.255.255.255", "udp", 67, 68), "permit")

    def test_external_web_dns_dot_quic_and_router_admin_are_denied(self):
        for dst, protocol, port in (("1.1.1.1", "tcp", 443), (SERVER, "tcp", 80),
                                    (SERVER, "udp", 443), ("8.8.8.8", "udp", 53),
                                    ("8.8.8.8", "tcp", 853), (ROUTER, "tcp", 80),
                                    (ROUTER, "udp", 67)):
            with self.subTest(dst=dst, protocol=protocol, port=port):
                self.assertEqual(self.action(PHONE, dst, protocol, port), "deny")

    def test_other_clients_are_not_restricted(self):
        self.assertEqual(self.action(MANAGEMENT, "1.1.1.1", "tcp", 443), "permit")
        self.assertEqual(self.action("192.0.2.80", "8.8.8.8", "udp", 53), "permit")

    def test_ipv6_external_or_unknown_routes_reject_trial(self):
        for routes in ({}, {"route6": [{"destination": "::/0", "interface": "ISP"}]},
                       {"route6": [{"destination": "2000::/3", "interface": "ISP"}]}):
            with self.subTest(routes=routes), self.assertRaises(platform.RouterError):
                platform.check_ipv6(routes)
        platform.check_ipv6({"route6": []})
        platform.check_ipv6({"route6": [{"destination": "fd00::/64", "interface": "Bridge0"}]})


class PlatformLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.clock = Clock()
        self.temporary = tempfile.TemporaryDirectory()
        self.report_path = Path(self.temporary.name) / "report.json"

    def tearDown(self):
        self.temporary.cleanup()

    def run_trial(self, sleep=None):
        with redirect_stdout(io.StringIO()):
            return platform.run_test(self.client, MANAGEMENT, 15, self.report_path,
                                     sleep=sleep or self.clock.sleep, monotonic=lambda: self.clock.now)

    def test_timed_trial_detaches_before_deleting_and_preserves_other_acls(self):
        other = {"acl": "OTHER", "action": "deny"}
        self.client.rows = [other]
        report = self.run_trial()
        self.assertEqual(self.client.calls, ["create", "attach", "detach", "delete"])
        self.assertEqual(self.client.rows, [other])
        self.assertEqual(self.client.binding_rows, [])
        self.assertTrue(report["restored"])
        self.assertFalse(report["existing_connections_reset"])
        self.assertEqual(self.report_path.stat().st_mode & 0o777, 0o600)

    def test_wrong_rule_order_is_never_attached(self):
        self.client.reverse_rule_order = True
        with self.assertRaisesRegex(platform.RouterError, "content_or_order"):
            self.run_trial()
        self.assertEqual(self.client.calls, ["create", "detach", "delete"])
        self.assertTrue(json.loads(self.report_path.read_text())["restored"])

    def test_timeout_after_create_or_attach_is_cleaned_up(self):
        for field in ("fail_create_after_commit", "fail_attach_after_commit"):
            with self.subTest(field=field):
                self.client = FakeClient()
                setattr(self.client, field, True)
                with self.assertRaisesRegex(platform.RouterError, "network_error"):
                    self.run_trial()
                self.assertEqual(self.client.rows, [])
                self.assertEqual(self.client.binding_rows, [])
                self.assertTrue(json.loads(self.report_path.read_text())["restored"])

    def test_changed_ip_during_trial_restores_rules(self):
        def changed_ip(seconds):
            self.clock.sleep(seconds)
            self.client.host["ip"] = "192.0.2.140"

        with self.assertRaisesRegex(platform.RouterError, "target_mac_ip_changed"):
            self.run_trial(changed_ip)
        self.assertEqual(self.client.binding_rows, [])
        self.assertEqual(self.client.rows, [])

    def test_keyboard_interrupt_during_trial_restores_rules(self):
        def interrupted(_seconds):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_trial(interrupted)
        self.assertEqual(self.client.binding_rows, [])
        self.assertTrue(json.loads(self.report_path.read_text())["restored"])

    def test_existing_binding_prevents_writes(self):
        self.client.binding_rows = [{"acl": "OTHER", "direction": "in"}]
        with self.assertRaisesRegex(platform.RouterError, "existing_bridge_firewall"):
            self.run_trial()
        self.assertEqual(self.client.calls, [])
        self.assertEqual(json.loads(self.report_path.read_text())["phase"], "not_started")

    def test_new_binding_added_by_another_process_is_preserved(self):
        self.client.add_other_binding_during_create = True
        with self.assertRaisesRegex(platform.RouterError, "bindings_changed_before_attach"):
            self.run_trial()
        self.assertEqual(self.client.binding_rows, [{"acl": "OTHER", "direction": "in"}])
        self.assertNotIn("attach", self.client.calls)

    def test_failed_acl_deletion_still_detaches_and_reports_manual_cleanup(self):
        self.client.fail_delete = True
        with self.assertRaisesRegex(platform.RouterError, "manual_restore_required"):
            self.run_trial()
        self.assertEqual(self.client.binding_rows, [])
        self.assertFalse(json.loads(self.report_path.read_text())["restored"])


class WriteScopeTests(unittest.TestCase):
    def test_cli_and_json_commands_cannot_modify_other_interfaces_or_acls(self):
        client = platform.PlatformClient("http://192.0.2.1", "admin", lambda: "secret",
                                         target_mac=MAC, target_ip=PHONE, server_ip=SERVER, acl_name=ACL)
        calls = []
        client._exchange = lambda path, payload: (calls.append((path, payload)) or (200, {}, b'{}'))
        client.create()
        client.attach()
        client.detach()
        client.delete()
        self.assertEqual(calls[0], ("/rci/parse", f"access-list {ACL}"))
        for path, payload in (("/rci/parse", "system reboot"),
                              ("/rci/", {"access-list": {"acl": "OTHER", "no": True}}),
                              ("/rci/", {"interface": {"Bridge1": {"down": True}}})):
            with self.subTest(path=path), self.assertRaises(ValueError):
                client.api(path, payload)
        self.assertEqual(len(calls), 11)


if __name__ == "__main__":
    unittest.main()
