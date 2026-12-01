from datetime import timedelta, timezone
from uuid import uuid4

import pytest

from conftest import observation
from test_service import CSRF, device_id, service_header, sync
from test_browser_proof import ENDPOINT, complete, exam
from guard_service.models import (db, BattleRestriction, BrowserProof, ExamRestriction, Segment)
from guard_agent.policy import profile_for

ORIGIN = 'https://battle.geekclass.ru'
BATTLE = str(uuid4())


@pytest.fixture
def battle(app, login, enroll):
    app.config['BATTLE_SERVICE_SECRET'] = 'separate-battle-key-' * 3
    with app.app_context():
        db.session.get(Segment, 'segment-a').name = 'exam'
        db.session.commit()
    headers, _ = enroll('router-a')
    sample = observation(mode='enforce', capabilities={'ipv4_filter': True})
    sync(app, headers, sample)
    assert login(1).put('/api/v1/routers/router-a/browser-proof', headers=CSRF,
        json={'version': 0, 'origin': ENDPOINT, 'enabled': True}).status_code == 200
    device = device_id(app)
    assert login(1).post(f'/api/v1/devices/{device}/binding', headers=CSRF,
                         json={'epoch': 'connection-1', 'confirmed': True, 'user_id': 4}).status_code == 201
    key = service_header(app, 'BATTLE_SERVICE_SECRET', 'guard:battles', 'geekcodebattle')

    def call(path, **values):
        data = {'renew': [], 'release': []} if path == 'restrictions/sync' else {
            'actor_id': 2, 'room_id': 'room-a', 'user_id': 4, 'battle_id': BATTLE, 'client_id': str(uuid4())}
        return app.test_client().post('/api/v1/internal/battles/network/' + path, headers=key, json={**data, **values})

    def start(**values):
        client_id = str(uuid4())
        response = call('proofs/start', client_id=client_id, **values)
        assert response.status_code == 200, response.json
        return client_id, response.json['items'][0]

    def acknowledge(sequence):
        result = sync(app, headers, {**sample, 'sequence': sequence})
        response = app.test_client().post('/api/v1/agent/report', headers=headers, json={
            'id': str(uuid4()), 'revision': result['policy']['revision'], 'policy_hash': result['policy_hash'],
            'boot_id': 'boot-one', 'mode': 'enforce', 'verified': True, 'connections_revoked': False})
        assert response.status_code == 200, response.json
        return result['policy']

    return headers, sample, call, start, acknowledge


def test_battle_waits_for_enforcement_and_scopes_lease_by_battle_and_service(app, battle):
    headers, sample, call, start, acknowledge = battle
    client, item = start()
    assert complete(app, headers, item).json['error'] == 'origin_mismatch'
    assert complete(app, headers, item, origin=ORIGIN).status_code == 200
    proof = {'client_id': client, 'proof_id': item['id'], 'restriction': {}}
    assert call('proofs/consume', **proof).json['error'] == 'restriction_pending'
    policy = acknowledge(1)
    row = next(row for row in policy['devices'] if row['mac'] == sample['devices'][0]['mac'])
    at = app.clock().replace(tzinfo=timezone.utc)
    assert profile_for(row, sample['devices'][0], False, at) == 'platform_only'
    assert profile_for(row, sample['devices'][0], False, at + timedelta(minutes=4)) == 'full'
    assert call('proofs/consume', **{**proof, 'battle_id': str(uuid4())}).status_code == 403
    assert exam(app, 'consume', test_id=1, client_id=client, proof_id=item['id'], restriction={}).status_code == 403
    result = call('proofs/consume', **proof)
    assert result.status_code == 200 and result.json['authorized'] is True
    handle = result.json['restriction_id']
    assert call('proofs/consume', **proof).status_code == 409
    with app.app_context():
        assert db.session.get(BattleRestriction, handle).battle_id == BATTLE
        # Independent Exam restriction on the same physical device.
        db.session.add(ExamRestriction(id='exam-only', test_id=10, user_id=4, device_id=result.json['device_id'],
                                      minimum_revision=1, expires_at=app.clock() + timedelta(minutes=5)))
        db.session.commit()
    exam_key = service_header(app, 'EXAM_SERVICE_SECRET', 'guard:exams', 'geekexam')
    assert app.test_client().post('/api/v1/internal/exams/network/restrictions/sync', headers=exam_key,
                                 json={'renew': [], 'release': [handle]}).status_code == 200
    with app.app_context():
        assert db.session.get(BattleRestriction, handle) is not None
    assert call('restrictions/sync', release=[handle, 'exam-only']).status_code == 200
    with app.app_context():
        assert db.session.get(BattleRestriction, handle) is None
        assert db.session.get(ExamRestriction, 'exam-only') is not None
    assert profile_for(acknowledge(2)['devices'][0], sample['devices'][0], False, at) == 'platform_only'


def test_battle_denies_other_student_network_even_on_same_router(app, battle):
    headers, sample, call, start, acknowledge = battle
    client, item = start()
    with app.app_context():
        db.session.get(Segment, 'segment-a').name = 'ordinary-wifi'
        db.session.commit()
    assert complete(app, headers, item, origin=ORIGIN).json['error'] == 'exam_network_required'
    response = call('proofs/start')
    assert response.status_code == 200 and response.json['items'] == []


def test_battle_proof_requires_existing_guard_authorization(app, battle):
    from guard_service.models import NetworkSession
    headers, sample, call, start, acknowledge = battle
    client, item = start()
    with app.app_context():
        db.session.query(NetworkSession).delete()
        db.session.commit()
    assert complete(app, headers, item, origin=ORIGIN).json['error'] == 'device_not_authorized'


def test_battle_machine_key_room_and_target_validation(app, battle):
    headers, sample, call, start, acknowledge = battle
    path = '/api/v1/internal/battles/network/rooms'
    exam_key = service_header(app, 'EXAM_SERVICE_SECRET', 'guard:exams', 'geekexam')
    assert app.test_client().post(path, headers=exam_key, json={'actor_id': 2}).status_code == 401
    key = service_header(app, 'BATTLE_SERVICE_SECRET', 'guard:battles', 'geekcodebattle')
    assert app.test_client().post(path, headers=key, json={'actor_id': 2}).json['items'][0]['id'] == 'room-a'
    assert call('proofs/start', room_id='room-b').status_code == 404
    assert call('proofs/start', user_id=5).status_code == 403
    assert call('proofs/start', battle_id='invalid').status_code == 400
    assert call('proofs/start', test_id=10).status_code == 400


def test_battle_schema_upgrade_is_additive_idempotent_and_preserves_proofs(app, battle):
    headers, sample, call, start, acknowledge = battle
    client, item = start()
    with app.app_context(), db.engine.begin() as connection:
        BattleRestriction.__table__.drop(connection)
        connection.execute(db.text('ALTER TABLE browser_proof DROP COLUMN battle_id'))
    for _ in range(2):
        result = app.test_cli_runner().invoke(args=['upgrade-battle-schema'])
        assert result.exit_code == 0, result.output
    with app.app_context():
        assert db.session.get(BrowserProof, item['id']).client_id == client


@pytest.mark.parametrize('pending', [False, True])
def test_cancellation_prevents_late_consume_from_reinstalling_restriction(app, battle, pending):
    headers, sample, call, start, acknowledge = battle
    client, item = start()
    assert complete(app, headers, item, origin=ORIGIN).status_code == 200
    proof = {'client_id': client, 'proof_id': item['id'], 'restriction': {}}
    if pending:
        assert call('proofs/consume', **proof).json['error'] == 'restriction_pending'
    assert call('restrictions/sync', release=[item['id']]).status_code == 200
    assert call('restrictions/sync', release=[item['id']]).status_code == 200
    acknowledge(1)
    assert call('proofs/consume', **proof).status_code == 409
    with app.app_context():
        assert db.session.get(BattleRestriction, item['id']) is None
        assert db.session.get(BrowserProof, item['id']).consumed_at is not None
    # A new explicit admission uses a different, uncancelled proof.
    fresh_client, fresh = start()
    assert complete(app, headers, fresh, origin=ORIGIN).status_code == 200
    assert call('proofs/consume', client_id=fresh_client, proof_id=fresh['id'], restriction={}).json['error'] == 'restriction_pending'
    acknowledge(2)
    assert call('proofs/consume', client_id=fresh_client, proof_id=fresh['id'], restriction={}).status_code == 200
