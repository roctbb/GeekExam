#!/usr/bin/env python3
"""A bounded deny/restore experiment for one unregistered test device."""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
from pathlib import Path
import signal
import socket
import sys
import time
from urllib.parse import urlsplit

from router_probe import (
    RciClient, RouterError, has_rci_error, normalize_mac, table_rows,
    utc_now, write_private_json,
)


CONFIG_PATHS = {"known": "/rci/known/host", "access": "/rci/ip/hotspot/host"}


class AccessTestClient(RciClient):
    """Write capability is scoped to the selected MAC and three commands."""

    def __init__(self, *args, target_mac: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.target_mac = normalize_mac(target_mac)
        if not self.target_mac:
            raise ValueError("Некорректный MAC")
        self.test_name = "network-probe-" + self.target_mac.replace(":", "")

    def _access_request(self, source, payload=None):
        path = CONFIG_PATHS[source]
        if payload is not None:
            allowed = (
                source == "known" and payload in (
                    {"mac": self.target_mac, "name": self.test_name},
                    {"mac": self.target_mac, "no": True},
                )
            ) or (source == "access" and payload == {"mac": self.target_mac, "deny": True})
            if not allowed:
                raise ValueError("Команда не входит в сценарий выбранного устройства")
        status, _, raw = self._exchange(path, payload)
        if status == 401:
            self.authenticate()
            status, _, raw = self._exchange(path, payload)
        if status != 200:
            raise RouterError(f"access_http_{status}")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            raise RouterError("access_invalid_json") from None
        if has_rci_error(result):
            raise RouterError("access_rci_error")
        return result

    def read_config(self, source):
        return self._access_request(source)

    def register(self):
        return self._access_request("known", {"mac": self.target_mac, "name": self.test_name})

    def deny(self):
        return self._access_request("access", {"mac": self.target_mac, "deny": True})

    def unregister(self):
        return self._access_request("known", {"mac": self.target_mac, "no": True})


def config_entries(client):
    known = client.read_config("known")
    access = client.read_config("access")
    if not isinstance(known, dict) or not all(
        isinstance(value, dict) and normalize_mac(value.get("mac")) for value in known.values()
    ):
        raise RouterError("unsupported_known_schema")
    if not isinstance(access, list) or not all(
        isinstance(value, dict) and normalize_mac(value.get("mac")) for value in access
    ):
        raise RouterError("unsupported_access_schema")
    registrations = [(name, value) for name, value in known.items() if normalize_mac(value["mac"]) == client.target_mac]
    rules = [value for value in access if normalize_mac(value["mac"]) == client.target_mac]
    return registrations, rules, known


def current_target(client, target_ip, management_ip):
    router_ip = urlsplit(client.base_url).hostname
    ip = ipaddress.IPv4Address(target_ip)
    if not ip.is_private or ip.is_unspecified or ip.is_loopback or ip.is_multicast:
        raise RouterError("invalid_test_ip")
    if target_ip in {management_ip, router_ip}:
        raise RouterError("protected_management_ip")
    hosts, complete, _ = table_rows({"data": client.read("hotspot")}, "host")
    stations, stations_complete, _ = table_rows({"data": client.read("associations")}, "station")
    if not complete or not stations_complete:
        raise RouterError("incomplete_device_observation")
    targets = [host for host in hosts if normalize_mac(host["mac"]) == client.target_mac]
    if len(targets) != 1 or targets[0].get("ip") != target_ip:
        raise RouterError("target_mac_ip_changed")
    if any(normalize_mac(host["mac"]) == client.target_mac and host.get("ip") == management_ip for host in hosts):
        raise RouterError("protected_management_mac")
    station = next((row for row in stations if normalize_mac(row["mac"]) == client.target_mac), None)
    if not station or station.get("authenticated") is not True:
        raise RouterError("target_not_authenticated_in_wifi")
    return targets[0]


def prepare(client, target_ip, management_ip):
    target = current_target(client, target_ip, management_ip)
    if target.get("registered") is not False:
        raise RouterError("test_requires_unregistered_device")
    if target.get("access") != "permit" or target.get("policy") not in {None, ""}:
        raise RouterError("test_requires_default_permitted_access")
    registrations, rules, known = config_entries(client)
    if registrations or rules or client.test_name in known:
        raise RouterError("target_has_existing_configuration")
    return {key: target.get(key) for key in ("mac", "ip", "hostname", "registered", "access", "policy")}


def restore(client):
    registrations, rules, _ = config_entries(client)
    if not registrations and not rules:
        return  # A failed or ambiguous registration may not have changed anything.
    if len(registrations) != 1 or registrations[0][0] != client.test_name:
        raise RouterError("restore_registration_ownership_changed")
    client.unregister()  # Removing the temporary known host also removes its deny rule.
    registrations, rules, _ = config_entries(client)
    if registrations or rules:
        raise RouterError("restore_verification_failed")


def run_test(client, target_ip, management_ip, seconds, report_path, *, sleep=time.sleep, monotonic=time.monotonic):
    if not 5 <= seconds <= 30:
        raise ValueError("Длительность должна быть от 5 до 30 секунд")
    baseline = prepare(client, target_ip, management_ip)
    report = {
        "started_at": utc_now(), "router_url": client.base_url,
        "transport": "python_lan_rci", "target": baseline,
        "management_ip": management_ip, "seconds": seconds,
        "phase": "prepared", "restored": False,
        "traffic_result": "requires_observation_on_phone",
    }
    # Verify that the report can be saved BEFORE any write to the router.
    write_private_json(report_path, report)
    registration_attempted = False
    failure = None
    try:
        registration_attempted = True  # Set before sending: a timeout may have applied it.
        client.register()
        registrations, _, _ = config_entries(client)
        if len(registrations) != 1 or registrations[0][0] != client.test_name:
            raise RouterError("registration_verification_failed")
        target = current_target(client, target_ip, management_ip)
        if target.get("registered") is not True or target.get("access") != "permit" or target.get("policy") not in {None, ""}:
            raise RouterError("target_changed_before_deny")
        deadline = monotonic() + seconds
        client.deny()
        _, rules, _ = config_entries(client)
        if len(rules) != 1 or not (rules[0].get("deny") is True or rules[0].get("access") == "deny"):
            raise RouterError("deny_verification_failed")
        report.update(phase="blocked", blocked_at=utc_now())
        write_private_json(report_path, report)
        print(f"БЛОКИРОВКА {target_ip}: проверяйте внешний сайт на телефоне. Возврат по таймеру.", flush=True)
        sleep(max(0, deadline - monotonic()))
    except BaseException as exc:
        failure = exc
        report["error"] = str(exc) if isinstance(exc, RouterError) else type(exc).__name__
    finally:
        if registration_attempted:
            # Reads verify the actual state even after an ambiguous write timeout.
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
    print("ВОССТАНОВЛЕНО: временная регистрация и правило блокировки удалены.", flush=True)
    if failure:
        raise failure
    return report


def management_ipv4(router_url):
    host = urlsplit(router_url).hostname
    address = ipaddress.IPv4Address(host)
    if not address.is_private or address.is_loopback or address.is_unspecified:
        raise RouterError("lan_router_ipv4_required")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((str(address), 80))  # Select the route; sends no UDP packet.
        return sock.getsockname()[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Кратковременный тест одного незарегистрированного Wi-Fi-устройства с возвратом настроек")
    parser.add_argument("--router", default="http://192.168.2.1")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--mac", required=True)
    parser.add_argument("--ip", required=True)
    parser.add_argument("--seconds", type=int, default=20, choices=range(5, 31), metavar="5..30")
    parser.add_argument("--report", type=Path, default=Path.home() / ".codex/router-prototype/access-test.json")
    parser.add_argument("--apply", action="store_true", help="Выполнить тест; без флага только проверить исходное состояние")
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
        client = AccessTestClient(args.router, args.user, password, target_mac=args.mac, timeout=5)
        management_ip = management_ipv4(args.router)
        print(f"Тестовое устройство: {args.ip}; MAC {client.target_mac}. Управляющий компьютер: {management_ip}.", flush=True)
        print(f"Режим: {'БЛОКИРОВКА на ' + str(args.seconds) + ' секунд' if args.apply else 'только проверка, без изменений'}.", flush=True)
        if args.apply:
            run_test(client, args.ip, management_ip, args.seconds, args.report)
        else:
            print(json.dumps(prepare(client, args.ip, management_ip), ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        print("Проверка прервана; результат возврата настроек указан в отчёте.", file=sys.stderr)
        return 130
    except (RouterError, ValueError, OSError) as exc:
        message = str(exc) if isinstance(exc, RouterError) else type(exc).__name__
        print(f"Ошибка: {message}. Отчёт: {args.report.expanduser()}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
