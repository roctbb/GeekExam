#!/usr/bin/env python3
"""Temporary IPv4 allowlist for one verified Wi-Fi client on Bridge0."""

from __future__ import annotations

import argparse
import fcntl
import getpass
import ipaddress
import json
from pathlib import Path
import re
import signal
import socket
import sys
import time
import uuid
from urllib.parse import urlsplit

from router_probe import RciClient, RouterError, has_rci_error, normalize_mac, utc_now, write_private_json
from temporary_access_test import current_target, management_ipv4


READ_CONFIG = {
    "acls": "/rci/access-list",
    "bridge_ip": "/rci/interface/Bridge0/ip",
    "ipv6_routes": "/rci/show/ipv6/route",
}
HOST_MASK = "255.255.255.255"


def rule(action, protocol, source, destination, port=None, source_port=None):
    item = {
        "action": action, "protocol": protocol,
        "source": source, "source-mask": HOST_MASK if source != "0.0.0.0" else "0.0.0.0",
        "destination": destination,
        "destination-mask": HOST_MASK if destination != "0.0.0.0" else "0.0.0.0",
    }
    if port is not None:
        item.update({"destination-port": str(port), "dst-port-operator": "eq"})
    if source_port is not None:
        item.update({"source-port": str(source_port), "src-port-operator": "eq"})
    return item


def make_rules(target_ip, server_ip, router_ip):
    return [
        rule("permit", "tcp", target_ip, server_ip, 443),
        rule("permit", "udp", target_ip, router_ip, 53),
        rule("permit", "tcp", target_ip, router_ip, 53),
        rule("permit", "udp", target_ip, router_ip, 67, 68),
        rule("permit", "udp", target_ip, "255.255.255.255", 67, 68),
        rule("deny", "ip", target_ip, "0.0.0.0"),
        rule("permit", "ip", "0.0.0.0", "0.0.0.0"),
    ]


def acl_rows(value):
    # This endpoint returns {} when empty and an ordered flat array when populated.
    if value == {}:
        return []
    if not isinstance(value, list) or not all(isinstance(row, dict) and isinstance(row.get("acl"), str) for row in value):
        raise RouterError("unsupported_acl_schema")
    return value


def bindings(value):
    if not isinstance(value, dict):
        raise RouterError("unsupported_bridge_schema")
    items = value.get("access-group", [])
    if not isinstance(items, list) or not all(
        isinstance(item, dict) and isinstance(item.get("acl"), str) and item.get("direction") in {"in", "out"}
        for item in items
    ):
        raise RouterError("unsupported_binding_schema")
    return items


def check_ipv6(value):
    if not isinstance(value, dict) or not isinstance(value.get("route6"), list):
        raise RouterError("unsupported_ipv6_routes")
    local_networks = [ipaddress.IPv6Network("fc00::/7"), ipaddress.IPv6Network("fe80::/10")]
    for route in value["route6"]:
        try:
            network = ipaddress.IPv6Network(route["destination"], strict=False)
            interface = route["interface"]
        except (TypeError, ValueError, KeyError):
            raise RouterError("unsupported_ipv6_route") from None
        if not isinstance(interface, str) or not interface.startswith("Bridge") or not any(network.subnet_of(local) for local in local_networks):
            raise RouterError("external_ipv6_requires_separate_filter")


class PlatformClient(RciClient):
    def __init__(self, *args, target_mac, target_ip, server_ip, acl_name=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.target_mac = normalize_mac(target_mac)
        if not self.target_mac:
            raise ValueError("Некорректный MAC")
        self.target_ip = str(ipaddress.IPv4Address(target_ip))
        self.server_ip = str(ipaddress.IPv4Address(server_ip))
        if not ipaddress.IPv4Address(self.server_ip).is_global:
            raise ValueError("Сервер платформы должен иметь публичный IPv4")
        self.router_ip = str(ipaddress.IPv4Address(urlsplit(self.base_url).hostname))
        self.acl_name = acl_name or f"CP_TEST_{self.target_mac.replace(':', '')}_{uuid.uuid4().hex[:8]}"
        if not re.fullmatch(r"CP_TEST_" + self.target_mac.replace(":", "") + r"_[0-9a-f]{8}", self.acl_name):
            raise ValueError("Некорректное имя тестового ACL")
        self.rules = make_rules(self.target_ip, self.server_ip, self.router_ip)
        self.commands = [f"access-list {self.acl_name}"]
        for item in self.rules:
            parts = ["access-list", self.acl_name, item["action"], item["protocol"], item["source"], item["source-mask"]]
            if "source-port" in item:
                parts += ["port", "eq", item["source-port"]]
            parts += [item["destination"], item["destination-mask"]]
            if "destination-port" in item:
                parts += ["port", "eq", item["destination-port"]]
            self.commands.append(" ".join(parts))

    def binding_payload(self, remove=False):
        entry = {"acl": self.acl_name, "direction": "in"}
        if remove:
            entry["no"] = True
        return {"interface": {"Bridge0": {"ip": {"access-group": entry}}}}

    def delete_payload(self):
        return {"access-list": {"acl": self.acl_name, "no": True}}

    def api(self, path, payload=None):
        allowed = payload is None and path in READ_CONFIG.values()
        allowed = allowed or (path == "/rci/parse" and isinstance(payload, str) and payload in self.commands)
        allowed = allowed or (path == "/rci/" and payload in (self.binding_payload(), self.binding_payload(True), self.delete_payload()))
        if not allowed:
            raise ValueError("Команда не входит в сценарий этого телефона")
        status, _, raw = self._exchange(path, payload)
        if status == 401:
            self.authenticate()
            status, _, raw = self._exchange(path, payload)
        if status != 200:
            raise RouterError(f"platform_http_{status}")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise RouterError("platform_invalid_json") from None
        if has_rci_error(data):
            raise RouterError("platform_rci_error")
        return data

    def config(self, source):
        return self.api(READ_CONFIG[source])

    def create(self):
        for command in self.commands:
            self.api("/rci/parse", command)

    def attach(self):
        return self.api("/rci/", self.binding_payload())

    def detach(self):
        return self.api("/rci/", self.binding_payload(True))

    def delete(self):
        return self.api("/rci/", self.delete_payload())


def verify_rules(client, observed=None):
    rows = [row for row in acl_rows(client.config("acls") if observed is None else observed) if row["acl"] == client.acl_name]
    if len(rows) != len(client.rules):
        raise RouterError("acl_rule_count_mismatch")
    keys = set().union(*(item.keys() for item in client.rules))
    for actual, expected in zip(rows, client.rules):
        if {key: actual[key] for key in keys if key in actual} != expected or actual.get("disable") not in {None, False} or "schedule" in actual:
            raise RouterError("acl_rule_content_or_order_mismatch")


def validate_target(client, management_ip):
    target = current_target(client, client.target_ip, management_ip)
    interface = target.get("interface")
    if not isinstance(interface, dict) or interface.get("id") != "Bridge0":
        raise RouterError("target_not_on_bridge0")
    if target.get("access") != "permit" or target.get("policy") not in {None, ""}:
        raise RouterError("target_has_nondefault_access")
    return target


def prepare(client, management_ip):
    target = validate_target(client, management_ip)
    ip_config = client.config("bridge_ip")
    if bindings(ip_config):
        raise RouterError("existing_bridge_firewall_bindings")
    address = ip_config.get("address", {})
    if address.get("address") != client.router_ip:
        raise RouterError("router_address_mismatch")
    try:
        network = ipaddress.IPv4Network(f"{client.router_ip}/{address['mask']}", strict=False)
    except (KeyError, ValueError):
        raise RouterError("unsupported_lan_network") from None
    if ipaddress.IPv4Address(client.target_ip) not in network or ipaddress.IPv4Address(management_ip) not in network:
        raise RouterError("target_or_management_outside_lan")
    if any(row["acl"] == client.acl_name for row in acl_rows(client.config("acls"))):
        raise RouterError("test_acl_already_exists")
    check_ipv6(client.config("ipv6_routes"))
    return {key: target.get(key) for key in ("mac", "ip", "hostname", "registered", "access", "policy")}


def restore(client):
    # Both operations are exact and idempotent. Attempt them before reading state:
    # an unexpected reply schema must not prevent the actual rollback.
    for operation in (client.detach, client.delete):
        try:
            operation()
        except (RouterError, OSError):
            pass  # The request may have completed; the reads below decide.
    if any(item["acl"] == client.acl_name for item in bindings(client.config("bridge_ip"))):
        raise RouterError("test_binding_remains")
    if any(row["acl"] == client.acl_name for row in acl_rows(client.config("acls"))):
        raise RouterError("test_acl_remains")


def run_test(client, management_ip, seconds, report_path, *, sleep=time.sleep, monotonic=time.monotonic):
    if not 15 <= seconds <= 120:
        raise ValueError("Длительность должна быть от 15 до 120 секунд")
    report = {
        "started_at": utc_now(), "phase": "checking", "restored": False,
        "router_url": client.base_url, "management_ip": management_ip,
        "target_mac": client.target_mac, "target_ip": client.target_ip,
        "server_ip": client.server_ip, "acl": client.acl_name, "seconds": seconds,
        "rules": client.rules,
        "rollback": [client.binding_payload(True), client.delete_payload()],
        "existing_connections_reset": False,
        "traffic_result": "requires_observation_on_phone",
    }
    write_private_json(report_path, report)
    try:
        report["target"] = prepare(client, management_ip)
    except BaseException as exc:
        report.update(phase="not_started", changes_attempted=False,
                      error=str(exc) if isinstance(exc, RouterError) else type(exc).__name__)
        write_private_json(report_path, report)
        raise
    attempted = False
    failure = None
    try:
        attempted = True  # A request that times out may still have changed the router.
        client.create()
        observed = client.config("acls")
        report["observed_acl"] = [row for row in acl_rows(observed) if row["acl"] == client.acl_name]
        write_private_json(report_path, report)
        verify_rules(client, observed)
        validate_target(client, management_ip)
        if bindings(client.config("bridge_ip")):
            raise RouterError("bridge_bindings_changed_before_attach")
        check_ipv6(client.config("ipv6_routes"))
        deadline = monotonic() + seconds
        client.attach()
        expected_binding = [{"acl": client.acl_name, "direction": "in"}]
        observed_ip = client.config("bridge_ip")
        report["observed_bindings"] = observed_ip.get("access-group") if isinstance(observed_ip, dict) else observed_ip
        if bindings(observed_ip) != expected_binding:
            raise RouterError("binding_verification_failed")
        report.update(phase="platform_only", applied_at=utc_now(), changes_attempted=True)
        write_private_json(report_path, report)
        print(f"ТОЛЬКО CODING PROJECTS: https://codingprojects.ru, телефон {client.target_ip}, {seconds} секунд.", flush=True)
        print("Проверяйте платформу и новые внешние страницы. Мобильные данные должны быть выключены.", flush=True)
        while monotonic() < deadline:
            sleep(min(2, max(0, deadline - monotonic())))
            if monotonic() >= deadline:
                break
            validate_target(client, management_ip)
            check_ipv6(client.config("ipv6_routes"))
            if bindings(client.config("bridge_ip")) != expected_binding:
                raise RouterError("bridge_bindings_changed_during_test")
    except BaseException as exc:
        failure = exc
        report["error"] = str(exc) if isinstance(exc, RouterError) else type(exc).__name__
    finally:
        if attempted:
            for attempt in range(3):
                try:
                    restore(client)
                    report.update(restored=True, restored_at=utc_now())
                    break
                except (RouterError, OSError, ValueError) as exc:
                    report["restore_error"] = str(exc) if isinstance(exc, RouterError) else type(exc).__name__
                    if attempt < 2:
                        sleep(1)
            if not report["restored"]:
                report["phase"] = "manual_restore_required"
                write_private_json(report_path, report)
                raise RouterError("manual_restore_required")
        report["phase"] = "restored_after_error" if failure else "restored"
        write_private_json(report_path, report)
    print("ВОССТАНОВЛЕНО: тестовая привязка и ACL удалены; обычный доступ возвращён.", flush=True)
    if failure:
        raise failure
    return report


def check_platform_dns(server_ip):
    addresses = {item[4][0] for item in socket.getaddrinfo("codingprojects.ru", 443, type=socket.SOCK_STREAM)}
    if addresses != {server_ip}:
        raise RouterError("platform_dns_changed")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Временный режим доступа к серверу Coding Projects для одного телефона")
    parser.add_argument("--router", default="http://192.168.2.1")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--mac", required=True)
    parser.add_argument("--ip", required=True)
    parser.add_argument("--server-ip", required=True)
    parser.add_argument("--seconds", type=int, default=60, choices=range(15, 121), metavar="15..120")
    parser.add_argument("--report", type=Path, default=Path.home() / ".codex/router-prototype/platform-test.json")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    cached_password = None

    def password():
        nonlocal cached_password
        if cached_password is None:
            if not sys.stdin.isatty():
                raise RouterError("interactive_password_required")
            cached_password = getpass.getpass("Пароль роутера (ввод скрыт): ")
        return cached_password

    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        client = PlatformClient(args.router, args.user, password, target_mac=args.mac,
                                target_ip=args.ip, server_ip=args.server_ip, timeout=5)
        check_platform_dns(client.server_ip)
        management_ip = management_ipv4(args.router)
        print(f"Телефон {client.target_ip}, сервер {client.server_ip}:443, управляющий Mac {management_ip}.", flush=True)
        print(f"Режим: {'проба на ' + str(args.seconds) + ' секунд' if args.apply else 'проверка без изменений'}.", flush=True)
        # Prevent overlapping platform tests in separate terminals.
        lock_path = Path.home() / ".codex/router-prototype/platform-test.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with lock_path.open("a") as lock:
            lock_path.chmod(0o600)
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RouterError("another_platform_test_is_running") from None
            if args.apply:
                run_test(client, management_ip, args.seconds, args.report)
            else:
                print(json.dumps({"target": prepare(client, management_ip), "rules": client.rules}, ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        print("Проверка прервана. Результат возврата настроек указан в отчёте.", file=sys.stderr)
        return 130
    except (RouterError, ValueError, OSError) as exc:
        message = str(exc) if isinstance(exc, RouterError) else type(exc).__name__
        print(f"Ошибка: {message}. Путь отчёта: {args.report.expanduser()}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
