#!/usr/bin/env python3
"""Read-only Keenetic LAN RCI probe. Uses only the Python standard library."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import http.client
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import sys
import tempfile
from typing import Callable
import urllib.error
import urllib.parse
import urllib.request


READ_PATHS = {
    "version": "/rci/show/version",
    "system": "/rci/show/system",
    "hotspot": "/rci/show/ip/hotspot",
    "associations": "/rci/show/associations",
    "interfaces": "/rci/show/interface",
}
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAC_PATTERN = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\Z")


class RouterError(Exception):
    """An intentionally redacted error, safe to print without response bodies."""


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward login material or cookies to another URL.
        return None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_mac(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.lower().replace("-", ":")
    return value if MAC_PATTERN.fullmatch(value) else None


def has_rci_error(value) -> bool:
    if isinstance(value, dict):
        if value.get("status") == "error":
            return True
        return any(has_rci_error(item) for item in value.values())
    if isinstance(value, list):
        return any(has_rci_error(item) for item in value)
    return False


class RciClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: Callable[[], str],
        *,
        timeout: float = 8,
        ca_file: str | None = None,
    ):
        parsed = urllib.parse.urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Укажите адрес роутера без пути, пароля и параметров")
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("Некорректный порт роутера") from exc
        if timeout <= 0:
            raise ValueError("Тайм-аут должен быть положительным")
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.cookies = http.cookiejar.CookieJar()
        context = ssl.create_default_context(cafile=ca_file)
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirects(),
            urllib.request.HTTPCookieProcessor(self.cookies),
            urllib.request.HTTPSHandler(context=context),
        )

    def _request(self, path: str, payload=None):
        if path not in {*READ_PATHS.values(), "/auth"}:
            raise ValueError("Путь отсутствует в списке диагностических методов")
        if payload is not None and path != "/auth":
            raise ValueError("Изменения конфигурации в этом прототипе выключены")
        return self._exchange(path, payload)

    def _exchange(self, path: str, payload=None):
        """Same-origin transport; callers must restrict paths and payloads."""
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        try:
            try:
                response = self.opener.open(request, timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                status = response.code
                headers = response.headers
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            raise RouterError("network_error") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RouterError("response_too_large")
        return status, headers, raw

    def authenticate(self):
        status, headers, _ = self._request("/auth")
        if status == 200:
            return  # Existing session; the following RCI request still validates it.
        if status != 401:
            raise RouterError(f"auth_http_{status}")
        realm = headers.get("X-NDM-Realm")
        challenge = headers.get("X-NDM-Challenge")
        if not realm or not challenge:
            raise RouterError("unsupported_auth_scheme")
        digest = hashlib.md5(
            f"{self.username}:{realm}:{self.password()}".encode("utf-8")
        ).hexdigest()
        key = hashlib.sha256((challenge + digest).encode("utf-8")).hexdigest()
        status, _, raw = self._request(
            "/auth", {"login": self.username, "password": key}
        )
        if status != 200:
            raise RouterError(f"auth_http_{status}")
        if raw:
            try:
                result = json.loads(raw)
            except (ValueError, UnicodeError):
                raise RouterError("auth_invalid_json") from None
            if has_rci_error(result):
                raise RouterError("auth_rci_error")

    def read(self, source: str):
        path = READ_PATHS[source]
        status, _, raw = self._request(path)
        if status == 401:
            self.authenticate()
            status, _, raw = self._request(path)
        if status != 200:
            raise RouterError(f"http_{status}")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            raise RouterError("invalid_json") from None
        if has_rci_error(result):
            raise RouterError("rci_error")
        return result


def table_rows(observation: dict, key: str):
    if observation.get("error"):
        return [], False, observation["error"]
    value = observation.get("data")
    if not isinstance(value, dict) or not isinstance(value.get(key), list):
        return [], False, "unsupported_schema"
    rows = value[key]
    complete = all(isinstance(row, dict) and normalize_mac(row.get("mac")) for row in rows)
    valid = [row for row in rows if isinstance(row, dict) and normalize_mac(row.get("mac"))]
    return valid, bool(complete), None if complete else "invalid_rows"


def normalize_devices(observations: dict) -> dict:
    hosts, hosts_complete, hosts_error = table_rows(observations["hotspot"], "host")
    stations, stations_complete, stations_error = table_rows(
        observations["associations"], "station"
    )
    devices = {}
    for host in hosts:
        mac = normalize_mac(host["mac"])
        device = devices.setdefault(mac, {"mac": mac, "associations": []})
        for field in ("ip", "name", "hostname", "registered", "access", "interface"):
            if field in host:
                device[field] = host[field]
        # Hotspot/DHCP 'active' is deliberately not treated as Wi-Fi presence.
    for station in stations:
        mac = normalize_mac(station["mac"])
        device = devices.setdefault(mac, {"mac": mac, "associations": []})
        device["associations"].append(
            {key: station[key] for key in ("ap", "interface", "ssid", "rssi", "uptime") if key in station}
        )
    for device in devices.values():
        device["wifi_observation"] = (
            "associated" if device["associations"]
            else "not_associated" if stations_complete
            else "unknown"
        )
    return {
        "hotspot_complete": hosts_complete,
        "hotspot_error": hosts_error,
        "associations_complete": stations_complete,
        "associations_error": stations_error,
        "devices": sorted(devices.values(), key=lambda device: device["mac"]),
    }


def collect_snapshot(client: RciClient) -> dict:
    observations = {}
    for source in READ_PATHS:
        started_at = utc_now()
        try:
            observations[source] = {"started_at": started_at, "data": client.read(source)}
        except RouterError as exc:
            observations[source] = {"started_at": started_at, "error": str(exc)}
            observations[source]["observed_at"] = utc_now()
            if str(exc).startswith(("auth_", "unsupported_auth")) or str(exc) in {"http_401", "interactive_password_required"}:
                # Wrong password must not be retried once per source.
                for skipped in READ_PATHS:
                    if skipped not in observations:
                        observations[skipped] = {"error": "skipped_after_auth_failure"}
                break
        observations[source]["observed_at"] = utc_now()
    return {
        "schema_version": 1,
        "router_url": client.base_url,
        "captured_at": utc_now(),
        "observations": observations,
        "normalized": normalize_devices(observations),
    }


def write_private_json(path: Path, data):
    """Atomically replace a snapshot; files are never world-readable."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".router-probe-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def access_preview(snapshot: dict, mac: str, ip: str, mode: str) -> dict:
    """Describe one prospective native access change; never send a write."""
    normalized_mac = normalize_mac(mac)
    if not normalized_mac:
        raise ValueError("Некорректный MAC")
    ipaddress.ip_address(ip)
    if mode not in {"permit", "deny"}:
        raise ValueError("Режим должен быть permit или deny")
    devices = snapshot.get("normalized", {}).get("devices", [])
    target = next((device for device in devices if device.get("mac") == normalized_mac), None)
    if not target or target.get("ip") != ip:
        raise ValueError("Устройство с такой парой MAC/IP отсутствует в снимке")
    return {
        "write_enabled": False,
        "snapshot_at": snapshot.get("captured_at"),
        "target": {key: target.get(key) for key in ("mac", "ip", "name", "registered", "access", "wifi_observation")},
        "proposed_request": {
            "method": "POST",
            "path": "/rci/",
            "body": {"ip": {"hotspot": {"host": {"mac": normalized_mac, mode: True}}}},
        },
        "remaining_checks": [
            "Проверить регистрацию и исходное правило доступа на самом роутере",
            "Выбрать отдельное тестовое устройство, проверить свежие MAC/IP и защитить управляющий компьютер",
            "Проверить команду отката и её исполнение до включения записи",
        ],
        "effect": "Полная блокировка интернета, включая Coding Projects" if mode == "deny" else "Полный доступ в интернет",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Диагностика Keenetic по LAN RCI без изменения настроек")
    subparsers = parser.add_subparsers(dest="command", required=True)
    snapshot_parser = subparsers.add_parser("snapshot", help="Прочитать диагностический снимок")
    snapshot_parser.add_argument("--router", default="http://192.168.2.1")
    snapshot_parser.add_argument("--user", default="admin")
    snapshot_parser.add_argument("--timeout", type=float, default=8)
    snapshot_parser.add_argument("--ca-file")
    snapshot_parser.add_argument("--output", type=Path, default=Path.home() / ".codex/router-prototype/snapshot.json")
    preview_parser = subparsers.add_parser("preview-access", help="Показать будущее изменение без отправки")
    preview_parser.add_argument("--snapshot", type=Path, required=True)
    preview_parser.add_argument("--mac", required=True)
    preview_parser.add_argument("--ip", required=True)
    preview_parser.add_argument("--mode", choices=("permit", "deny"), required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "preview-access":
            snapshot = json.loads(args.snapshot.expanduser().read_text(encoding="utf-8"))
            print(json.dumps(access_preview(snapshot, args.mac, args.ip, args.mode), ensure_ascii=False, indent=2))
            return 0
        cached_password = None

        def password():
            nonlocal cached_password
            if cached_password is None:
                if not sys.stdin.isatty():
                    raise RouterError("interactive_password_required")
                cached_password = getpass.getpass("Пароль роутера (ввод скрыт): ")
            return cached_password

        client = RciClient(args.router, args.user, password, timeout=args.timeout, ca_file=args.ca_file)
        snapshot = collect_snapshot(client)
        write_private_json(args.output, snapshot)
        normalized = snapshot["normalized"]
        errors = {key: value["error"] for key, value in snapshot["observations"].items() if value.get("error")}
        associated = sum(device["wifi_observation"] == "associated" for device in normalized["devices"])
        print(f"Снимок: {args.output.expanduser()}")
        print(f"Устройств: {len(normalized['devices'])}; наблюдаются в Wi-Fi: {associated}")
        if errors:
            print("Ошибки источников: " + json.dumps(errors, ensure_ascii=False))
        if not normalized["associations_complete"]:
            print("Данные ассоциаций неполны: отсутствие устройства не означает offline.")
        return 1 if errors or not normalized["associations_complete"] or not normalized["hotspot_complete"] else 0
    except (RouterError, ValueError, OSError) as exc:
        # OS/JSON exceptions may contain file contents; don't print them.
        message = str(exc) if isinstance(exc, RouterError) else "Проверьте параметры и доступность файла"
        print(f"Ошибка: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
