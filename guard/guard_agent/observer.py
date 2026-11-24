"""Only current Wi-Fi association evidence is treated as online."""
import ipaddress
import math
import time
import uuid

from .rci import RouterError, normalize_mac

OBSERVATION_TTL = 20


class Observation(list):
    def __init__(self):
        super().__init__()
        self.unresolved_macs = []


def station_bridge(interfaces, ap):
    station_ap = interfaces.get(ap) if isinstance(ap, str) else None
    if not isinstance(station_ap, dict) or station_ap.get("type") != "AccessPoint":
        return None
    bridge = station_ap.get("group")
    segment = interfaces.get(bridge) if isinstance(bridge, str) else None
    if not isinstance(segment, dict) or segment.get("type") != "Bridge":
        return None
    details = segment.get("bridge")
    members = details.get("interface") if isinstance(details, dict) else None
    if isinstance(members, list) and any(isinstance(row, dict) and row.get("interface") == ap
                                         and row.get("link") is True for row in members):
        return bridge
    return None


def table(value, key):
    if not isinstance(value, dict) or not isinstance(value.get(key), list):
        raise RouterError("unsupported_" + key + "_schema")
    rows = value[key]
    if any(not isinstance(row, dict) or not normalize_mac(row.get("mac")) for row in rows):
        raise RouterError("invalid_" + key + "_row")
    return rows


def uptime(value):
    if isinstance(value, str):
        try:
            parts = value.split(":")
            if len(parts) == 3:
                value = int(parts[0])*3600 + int(parts[1])*60 + float(parts[2])
            else:
                value = float(value)
        except ValueError:
            pass
    if type(value) in {int, float} and math.isfinite(value) and value >= 0:
        return float(value)
    # Without a reconnection indicator we cannot safely preserve a user grant.
    raise RouterError("unsupported_association_uptime")


class Observer:
    def __init__(self, client, interfaces, aliases=None, address_resolver=None):
        self.client, self.interfaces, self.previous = client, set(interfaces), {}
        self.aliases = aliases or {}
        self.address_resolver = address_resolver
        self.address_resolver_interfaces = set()

    def read(self):
        read_started = time.monotonic()
        hosts = table(self.client.read("hotspot"), "host")
        association_started = time.monotonic()
        stations = table(self.client.read("associations"), "station")
        association_received = time.monotonic()
        hosts = {normalize_mac(host["mac"]): host for host in hosts}
        current, records, seen_ips, stations_seen = {}, Observation(), set(), set()
        interfaces = None
        for station in stations:
            mac = normalize_mac(station["mac"])
            if mac in stations_seen:
                raise RouterError("duplicate_wifi_association")
            stations_seen.add(mac)
            host = hosts.get(mac, {})
            entry = host.get("interface")
            interface = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(interface, str) or not interface:
                if interfaces is None:
                    try:
                        topology = self.client.read("interfaces")
                    except (RouterError, OSError):
                        topology = None
                    interfaces = topology if isinstance(topology, dict) else {}
                interface = station_bridge(interfaces, station.get("ap"))
                if not interface or (interface in self.interfaces and
                                     (not self.address_resolver or interface not in self.address_resolver_interfaces)):
                    records.unresolved_macs.append(mac)
                    if mac in self.previous:
                        current[mac] = self.previous[mac]
                    continue
            interface = self.aliases.get(interface, interface)
            if interface not in self.interfaces:
                continue
            address = host.get("ip")
            if interface in self.interfaces and self.address_resolver and (interface in self.address_resolver_interfaces or address in {None, '', '0.0.0.0'}):
                address = self.address_resolver(mac, interface)
            if address:
                try:
                    parsed = ipaddress.IPv4Address(address)
                except (ValueError, TypeError):
                    raise RouterError("invalid_hotspot_ip") from None
                if parsed.is_multicast or parsed.is_loopback:
                    raise RouterError("invalid_hotspot_ip")
                address = None if parsed.is_unspecified else str(parsed)
                if address and address in seen_ips:
                    raise RouterError("duplicate_active_ip")
                if address:
                    seen_ips.add(address)
            else:
                address = None
            age = uptime(station.get("uptime"))
            previous = self.previous.get(mac)
            context = (address, interface, str(station.get("ap", "")))
            sampled_at = association_started
            continuous = False
            if previous and previous["context"] == context:
                # The current association must predate the earliest possible
                # previous sample, allowing one second for router rounding.
                gap = association_received - previous["sampled_at"]
                if age == previous["age"]:
                    # Rapid reads can share a router tick. Keep its first
                    # timestamp so repeated reads cannot mask a stopped timer.
                    sampled_at = previous["sampled_at"]
                progressing = age > previous["age"] or (age == previous["age"] and gap <= OBSERVATION_TTL)
                continuous = progressing and age > gap + 1
            epoch = previous["epoch"] if continuous else str(uuid.uuid4())
            current[mac] = {"context": context, "age": age, "epoch": epoch, "sampled_at": sampled_at}
            records.append({"mac": mac, "ip": address, "interface": interface, "epoch": epoch,
                            "name": "".join(c for c in str(host.get("name") or host.get("hostname") or "") if ord(c) >= 32)[:160]})
        if time.monotonic() - read_started > OBSERVATION_TTL:
            raise RouterError("stale_observation")
        self.previous = current
        return records
