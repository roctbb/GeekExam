"""Device-scoped, renewable restrictions for strict GeekExam attempts."""
from datetime import timedelta

from flask import jsonify

from .exam_presence import exam_presence, battle_presence, network_service
from .models import db, BattleRestriction, BrowserProof, Device, ExamRestriction, PolicySnapshot, Router, Segment
from .policy import parse_time
from .security import ApiError, body, now, text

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
    if proof.scope == 'battle' and segment.name.lower() != 'exam':
        raise ApiError('exam_network_required', 403)
    if router.mode != 'enforce' or not router.capabilities.get('ipv4_filter') or segment.purpose != 'student':
        raise ApiError('enforcement_unavailable', 409)

    model = BattleRestriction if proof.scope == 'battle' else ExamRestriction
    target = {'battle_id': proof.battle_id} if proof.scope == 'battle' else {'test_id': proof.target_id}
    row = db.session.scalar(db.select(model).filter_by(**target, user_id=proof.user_id).with_for_update())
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
        row = model(id=proof.id, **target, user_id=proof.user_id,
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
@battle_presence.post('/restrictions/sync')
def sync_restrictions():
    model = BattleRestriction if network_service() == 'battle' else ExamRestriction
    data = body({'renew', 'release'}, {'renew', 'release'})
    for ids in data.values():
        if not isinstance(ids, list) or len(ids) > 200:
            raise ApiError('invalid_restrictions')
        for value in ids:
            text(value, 36)
    release = set(data['release'])
    ids = release.union(data['renew'])
    # Take router locks in the same order as policy compilation and proof consumption.
    router_ids = db.select(Device.router_id).join(model).where(model.id.in_(ids))
    condition = Router.id.in_(router_ids)
    if model is BattleRestriction:
        # A release also cancels a proof which has not installed its lease yet.
        # Router -> proof -> lease lock order matches consume and agent reports.
        condition = db.or_(condition, Router.id.in_(db.select(BrowserProof.router_id).where(
            BrowserProof.scope == 'battle', BrowserProof.id.in_(release))))
    routers = db.session.scalars(db.select(Router).where(condition).order_by(Router.id).with_for_update()).all()
    changed = set()
    at = now()
    if model is BattleRestriction:
        for proof in db.session.scalars(db.select(BrowserProof).where(
                BrowserProof.scope == 'battle', BrowserProof.id.in_(release)).with_for_update()):
            proof.consumed_at = proof.consumed_at or at
    for row in db.session.scalars(db.select(model).where(model.id.in_(ids)).with_for_update()):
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
