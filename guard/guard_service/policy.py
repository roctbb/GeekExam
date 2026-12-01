import hashlib
import json
from datetime import datetime, timezone

from .models import (db, BattleRestriction, Device, DeviceOverride, ExamRestriction, NetworkSession, PolicySnapshot,
                     Restriction, Room, Segment, StudentRule, User)


def stamp(value):
    return value.isoformat(timespec="milliseconds") + "Z" if value else None


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def room_restricted(room, restrictions, now):
    return room.manual_restriction or any(
        item.released_at is None and (item.expires_at is None or item.expires_at > now)
        for item in restrictions
    )


def resolve_profile(choices, restricted, now):
    for choice in choices:
        if choice.get("expires_at") and parse_time(choice["expires_at"]) <= now:
            continue
        if choice["when"] == "restricted" and not restricted:
            continue
        if choice["when"] == "unrestricted" and restricted:
            continue
        return choice["profile"], choice["reason"]
    return "bootstrap", "Нет действующей сетевой авторизации"


def active_session(device, router, cache=None):
    if cache is not None:
        return cache['sessions'].get(device.id)
    return db.session.execute(db.select(NetworkSession).where(
        NetworkSession.device_id == device.id, NetworkSession.revoked_at.is_(None),
        NetworkSession.boot_id == router.boot_id, NetworkSession.epoch == device.epoch,
    ).order_by(NetworkSession.expires_at.desc())).scalars().first()


def choices_for(device, router, cache=None):
    choices = []
    net_session = active_session(device, router, cache)
    from .security import now
    until = cache['exam'].get(device.id) if cache is not None else db.session.scalar(db.select(db.func.max(ExamRestriction.expires_at)).where(
        ExamRestriction.device_id == device.id, ExamRestriction.expires_at > now()))
    battle_until = cache['battle'].get(device.id) if cache is not None else db.session.scalar(db.select(db.func.max(BattleRestriction.expires_at)).where(
        BattleRestriction.device_id == device.id, BattleRestriction.expires_at > now()))
    until = max(filter(None, (until, battle_until)), default=None)
    reason = 'Честный режим CodeBattle' if battle_until else 'Строгий режим GeekExam'
    if until:
        if net_session:
            user = cache['users'].get(net_session.user_id) if cache is not None else db.session.get(User, net_session.user_id)
            choices.append({"profile": "platform_only", "when": "always", "requires_session": True,
                            "expires_at": stamp(min(until, net_session.expires_at, user.role_expires_at)),
                            "reason": reason})
        choices.append({"profile": "bootstrap", "when": "always", "requires_session": False,
                        "expires_at": stamp(until), "exam_until": stamp(until), "reason": reason})
    override = cache['overrides'].get(device.id) if cache is not None else db.session.get(DeviceOverride, device.id)
    if override:
        choices.append({"profile": "full", "when": "always", "expires_at": stamp(override.expires_at),
                        "requires_session": False,
                        "reason": "Исключение устройства: " + override.reason})
    if net_session:
        user = cache['users'].get(net_session.user_id) if cache is not None else db.session.get(User, net_session.user_id)
        valid_until = min(net_session.expires_at, user.role_expires_at)
        if user.role in {"teacher", "admin"}:
            choices.append({"profile": "full", "when": "always", "expires_at": stamp(valid_until),
                            "reason": "Роль " + user.role})
        elif user.role == "student":
            rule = cache['rules'].get(net_session.id) if cache is not None else db.session.get(StudentRule, net_session.id)
            if rule:
                choices.append({"profile": rule.profile, "when": "always",
                                "expires_at": stamp(min(valid_until, rule.expires_at)),
                                "reason": "Правило ученика: " + rule.reason})
            choices.extend([
                {"profile": "platform_only", "when": "restricted", "expires_at": stamp(valid_until),
                 "reason": "В кабинете действует ограничение"},
                {"profile": "full", "when": "unrestricted", "expires_at": stamp(valid_until),
                 "reason": "Ученическое ограничение выключено"},
            ])
    choices.append({"profile": "bootstrap", "when": "always", "expires_at": None,
                    "reason": "Нет действующей сетевой авторизации"})
    for choice in choices:
        choice.setdefault("requires_session", choice["profile"] != "bootstrap")
    return choices


def compile_policy(router):
    room = db.session.get(Room, router.room_id)
    restrictions = db.session.execute(db.select(Restriction).where(
        Restriction.room_id == room.id, Restriction.released_at.is_(None))).scalars().all()
    segments = db.session.execute(db.select(Segment).where(Segment.router_id == router.id).order_by(Segment.id)).scalars().all()
    devices = db.session.execute(db.select(Device).where(Device.router_id == router.id).order_by(Device.id)).scalars().all()
    # Fixed-size query batch instead of several queries for every station.
    ids = [dev.id for dev in devices]
    sessions = {}
    by_id = {dev.id: dev for dev in devices}
    for row in db.session.scalars(db.select(NetworkSession).where(NetworkSession.device_id.in_(ids),
            NetworkSession.revoked_at.is_(None), NetworkSession.boot_id == router.boot_id).order_by(NetworkSession.expires_at.desc())):
        device = by_id.get(row.device_id)
        if device and row.epoch == device.epoch:
            sessions.setdefault(row.device_id, row)
    from .security import now
    cache = {'sessions': sessions,
        'users': {u.id: u for u in db.session.scalars(db.select(User).where(User.id.in_([r.user_id for r in sessions.values()])))},
        'overrides': {x.device_id: x for x in db.session.scalars(db.select(DeviceOverride).where(DeviceOverride.device_id.in_(ids)))},
        'rules': {x.session_id: x for x in db.session.scalars(db.select(StudentRule).where(StudentRule.session_id.in_([r.id for r in sessions.values()])))}}
    for model, name in ((ExamRestriction, 'exam'), (BattleRestriction, 'battle')):
        cache[name] = dict(db.session.execute(db.select(model.device_id, db.func.max(model.expires_at)).where(
            model.device_id.in_(ids), model.expires_at > now()).group_by(model.device_id)).all())
    return {
        "schema_version": 1, "router_id": router.id, "room_id": room.id,
        "revision": router.desired_revision,
        "manual_restriction": room.manual_restriction,
        "restrictions": [{"id": item.id, "expires_at": stamp(item.expires_at)} for item in sorted(restrictions, key=lambda r: r.id)],
        "resources": room.resources,
        "segments": [{"id": seg.id, "interface": seg.interface, "purpose": seg.purpose} for seg in segments],
        "devices": [{"id": dev.id, "mac": dev.mac, "ip": dev.ip, "epoch": dev.epoch,
                     "segment_id": dev.segment_id, "choices": choices_for(dev, router, cache)} for dev in devices],
        "unknown_profile": "bootstrap",
    }


def snapshot(router):
    saved = db.session.get(PolicySnapshot, (router.id, router.desired_revision))
    if saved is None:
        document = compile_policy(router)
        saved = PolicySnapshot(router_id=router.id, revision=router.desired_revision,
                               digest=fingerprint(document), document=document)
        db.session.add(saved)
        db.session.flush()
    return saved
