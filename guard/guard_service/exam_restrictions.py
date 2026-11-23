"""Device-scoped, renewable restrictions for strict GeekExam attempts."""
from datetime import timedelta

from flask import jsonify

from .exam_presence import exam_presence
from .models import db, Device, ExamRestriction, PolicySnapshot, Router, Segment
from .policy import parse_time
from .security import ApiError, body, machine_user, now, text

LEASE = timedelta(minutes=3)


def confirmed_policy(router, device, minimum_revision):
    at = now()
    # Agents report on changes; live association freshness is checked on proof consumption.
    if (router.applied_revision or 0) < minimum_revision or router.apply_error:
        return False
    applied = db.session.get(PolicySnapshot, (router.id, router.applied_revision))
    if not applied:
        return False
    for row in applied.document['devices']:
        if (row['id'], row['epoch'], row['ip'], row['segment_id']) == (device.id, device.epoch, device.ip, device.segment_id):
            return any(c.get('exam_until') and parse_time(c['exam_until']) > at for c in row['choices'])
    return False


def restrict_proved_device(proof, router, device, expected):
    if not isinstance(expected, dict) or set(expected) not in (set(), {'id', 'device_id', 'router_id'}):
        raise ApiError('invalid_restriction')
    if expected and (expected['device_id'], expected['router_id']) != (device.id, router.id):
        raise ApiError('different_device', 409)
    segment = db.session.get(Segment, device.segment_id)
    if router.mode != 'enforce' or not router.capabilities.get('ipv4_filter') or segment.purpose != 'student':
        raise ApiError('enforcement_unavailable', 409)

    row = db.session.scalar(db.select(ExamRestriction).where(
        ExamRestriction.test_id == proof.target_id, ExamRestriction.user_id == proof.user_id).with_for_update())
    at = now()
    if row and row.expires_at <= at and not expected:
        db.session.delete(row)
        db.session.flush()
        row = None
    if expected and (not row or row.id != expected['id']):
        raise ApiError('restriction_missing', 409)
    if row and not expected and row.id != proof.id:
        # A new attempt must never inherit an old handle. A delayed release of
        # the old attempt could otherwise remove the new attempt's restriction.
        raise ApiError('restriction_busy' if row.device_id == device.id else 'different_device', 409)
    if row and row.device_id != device.id:
        raise ApiError('different_device', 409)
    if not row:
        row = ExamRestriction(id=proof.id, test_id=proof.target_id, user_id=proof.user_id,
                              device_id=device.id, expires_at=at + LEASE, minimum_revision=router.desired_revision + 1)
        db.session.add(row)
        router.desired_revision += 1
    elif row.expires_at < at + LEASE / 2:
        if row.expires_at <= at:
            row.minimum_revision = router.desired_revision + 1
        row.expires_at = at + LEASE
        router.desired_revision += 1
    if not confirmed_policy(router, device, row.minimum_revision):
        # The same unconsumed LAN proof can poll until the agent verifies the ACL.
        db.session.commit()
        raise ApiError('restriction_pending', 409)
    return row.id


@exam_presence.post('/restrictions/sync')
def sync_restrictions():
    claims = machine_user('EXAM_SERVICE_SECRET', 'guard:exams')
    if claims['sub'] != 'geekexam':
        raise ApiError('unauthorized_service', 401)
    data = body({'renew', 'release'}, {'renew', 'release'})
    for ids in data.values():
        if not isinstance(ids, list) or len(ids) > 200:
            raise ApiError('invalid_restrictions')
        for value in ids:
            text(value, 36)
    release = set(data['release'])
    ids = release.union(data['renew'])
    # Take router locks in the same order as policy compilation and proof consumption.
    routers = db.session.scalars(db.select(Router).join(Device).join(ExamRestriction).where(
        ExamRestriction.id.in_(ids)).order_by(Router.id).with_for_update(of=Router)).unique().all()
    changed = set()
    at = now()
    for row in db.session.scalars(db.select(ExamRestriction).where(ExamRestriction.id.in_(ids)).with_for_update()):
        router_id = db.session.get(Device, row.device_id).router_id
        if row.id in release:
            db.session.delete(row)
        elif row.expires_at < at + LEASE / 2:
            if row.expires_at <= at:
                row.minimum_revision = db.session.get(Router, router_id).desired_revision + 1
            row.expires_at = at + LEASE
        else:
            continue
        changed.add(router_id)
    for router in routers:
        if router.id in changed:
            router.desired_revision += 1
    db.session.commit()
    return jsonify(ok=True)
