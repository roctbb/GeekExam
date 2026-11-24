"""Device association as observed by Guard, independent of portal lease renewals."""
from datetime import timedelta

from flask import current_app
from .models import db, AuditEvent, Device, NetworkSession, WifiTransition
from .policy import stamp, parse_time
from .security import now


def freshness_end(router):
    if router.last_seen and router.observation_at:
        ttl = timedelta(seconds=current_app.config["PRESENCE_TTL_SECONDS"])
        return min(router.last_seen, router.observation_at) + ttl


def record(router, detected, complete):
    # Called under the router lock, after applying this sample to Device and
    # before advancing last_seen. One indexed lookup per previously bound device.
    latest = db.select(WifiTransition.id).where(WifiTransition.device_id == Device.id,
        WifiTransition.room_id == router.room_id).order_by(WifiTransition.detected_at.desc(),
        WifiTransition.id.desc()).limit(1).correlate(Device).scalar_subquery()
    rows = db.session.execute(db.select(Device.id, Device.associated, Device.observation_uncertain, WifiTransition.state,
        WifiTransition.detected_at).outerjoin(WifiTransition, WifiTransition.id == latest)
        .where(Device.router_id == router.id,
               db.exists().where(NetworkSession.device_id == Device.id))).all()
    end = freshness_end(router)
    for device_id, associated, uncertain, previous, since in rows:
        if end and end < detected and previous in ('online', 'offline'):
            db.session.add(WifiTransition(room_id=router.room_id, device_id=device_id,
                detected_at=max(end, since), state='unknown'))
            previous = 'unknown'
        state = ('online' if associated else 'offline') if complete and not uncertain else 'unknown'
        if state != previous:
            db.session.add(WifiTransition(room_id=router.room_id, device_id=device_id,
                                         detected_at=detected, state=state))


def history(device, router, hours):
    until = now()
    start = until - timedelta(hours=hours)
    rows = WifiTransition.query.filter_by(room_id=router.room_id, device_id=device.id)
    before = rows.filter(WifiTransition.detected_at <= start).order_by(
        WifiTransition.detected_at.desc(), WifiTransition.id.desc()).first()
    state = before.state if before else 'unknown'
    changes = [(r.detected_at, r.state) for r in rows.filter(WifiTransition.detected_at > start,
        WifiTransition.detected_at <= until).order_by(WifiTransition.detected_at, WifiTransition.id)]
    end = freshness_end(router)
    if end and end < until and (not changes or end > changes[-1][0]):
        changes.append((max(start, end), 'unknown'))
    segments = []
    since = start
    for at, new_state in changes:
        if new_state == state:
            continue
        if at > since:
            segments.append(dict(start=stamp(since), end=stamp(at), state=state))
        since, state = at, new_state
    segments.append(dict(start=stamp(since), end=stamp(until), state=state))

    # Old session-scoped notices establish individual observations. They do
    # not establish uninterrupted coverage prior to the first tracked sample.
    first = rows.order_by(WifiTransition.detected_at, WifiTransition.id).first()
    legacy_until = min(until, first.detected_at) if first else until
    events = []
    if start < legacy_until:
        bindings = db.select(NetworkSession.id).where(NetworkSession.device_id == device.id)
        kinds = {'network.device_disconnected': 'offline', 'network.device_reconnected': 'online',
                 'session.portal_authenticated': 'bound', 'session.manually_confirmed': 'bound'}
        found = AuditEvent.query.filter(AuditEvent.room_id == router.room_id, AuditEvent.target_id.in_(bindings),
            AuditEvent.created_at.between(start, legacy_until), AuditEvent.event.in_(list(kinds))).order_by(AuditEvent.created_at)
        for event in found:
            at = parse_time(event.details['occurred_at']) if event.details.get('occurred_at') else event.created_at
            if start <= at <= legacy_until:
                events.append(dict(at=stamp(at), kind=kinds[event.event]))
    return dict(start=stamp(start), end=stamp(until), segments=segments, events=events)
