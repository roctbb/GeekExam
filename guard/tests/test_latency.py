"""Real broker checks: admission expiry, invalidation and immediate device ACK."""
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import shutil
import subprocess
import time
import tempfile
from uuid import uuid4

import pytest
import redis

from guard_service.models import db, Device, Router, Room
from guard_service.realtime import GENERATION
from conftest import observation
from test_network_login import prepare, begin, complete


@pytest.fixture
def events(app, tmp_path):
    executable = shutil.which('redis-server')
    if not executable:
        pytest.skip('Requires local redis-server')
    directory = tempfile.TemporaryDirectory(prefix='guard-events-', dir='/tmp')
    sock = directory.name + '/redis.sock'
    process = subprocess.Popen([executable, '--port', '0', '--unixsocket', sock, '--save', '', '--appendonly', 'no'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = redis.Redis(unix_socket_path=sock, decode_responses=True)
    try:
        for _ in range(100):
            try:
                client.ping()
                break
            except redis.RedisError:
                time.sleep(.01)
        client.ping()
        app.config['REALTIME_REDIS_URL'] = 'unix://' + sock
        app.config['GUARD_REALTIME_REDIS_URL'] = 'unix://' + sock
        yield client
    finally:
        process.terminate()
        process.wait(timeout=5)
        directory.cleanup()


@pytest.mark.parametrize('relative', ['backend/guard_cache.py', '../GeekCodeBattle/backend/app/services/guard_cache.py'])
def test_admission_cache_is_non_sliding_scoped_and_invalidated(app, events, monkeypatch, relative):
    path = Path(__file__).resolve().parents[2] / relative
    spec = importlib.util.spec_from_file_location('tested_guard_cache', path)
    cache = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cache)
    at = time.time()
    stamp = lambda seconds: datetime.fromtimestamp(at + seconds, timezone.utc).isoformat()
    evidence = {'cache_generation': 'before', 'cache_until': stamp(10), 'proved_at': stamp(0), 'last_confirmed_at': stamp(0)}
    events.set(GENERATION, 'before')
    with app.test_request_context():
        cache.put(['browser-a', 'exam-1', 'device-a', 1], evidence)
        assert cache.get(['browser-a', 'exam-1', 'device-a', 1]) == evidence
        assert cache.get(['browser-b', 'exam-1', 'device-a', 1]) is None
        assert cache.get(['browser-a', 'exam-1', 'device-a', 2]) is None
        monkeypatch.setattr(cache.time, 'time', lambda: at + 9)
        assert cache.get(['browser-a', 'exam-1', 'device-a', 1]) == evidence
        monkeypatch.setattr(cache.time, 'time', lambda: at + 10.01)
        assert cache.get(['browser-a', 'exam-1', 'device-a', 1]) is None
        monkeypatch.setattr(cache.time, 'time', lambda: at)
        room = db.session.get(Room, 'room-a')
        room.manual_restriction = True
        db.session.commit()
        assert events.get(GENERATION) != 'before'
        assert cache.get(['browser-a', 'exam-1', 'device-a', 1]) is None


def test_report_confirms_portal_without_waiting_for_next_observation(app, events, login, enroll):
    agent, headers = prepare(app, enroll)
    browser = login(4)
    proof = begin(browser).json
    assert complete(agent, headers, proof['token']).status_code == 200
    sample = observation(sequence=1, mode='enforce', capabilities={'ipv4_filter': True, 'signed_proofs': True})
    synced = agent.post('/api/v1/agent/sync', headers=headers, json=sample).json
    result = agent.post('/api/v1/agent/report', headers=headers, json={
        'id': str(uuid4()), 'boot_id': 'boot-one', 'revision': synced['policy']['revision'],
        'policy_hash': synced['policy_hash'], 'mode': 'enforce', 'verified': True, 'connections_revoked': False,
        'portal_profiles': [{'mac': sample['devices'][0]['mac'], 'ip': sample['devices'][0]['ip'],
                             'epoch': 'connection-1', 'profile': 'full'}]})
    assert result.status_code == 200, result.json
    url = '/api/v1/network-login/' + proof['id']
    assert browser.get(url).json['access_confirmed'] is True
    assert login(5).get(url + '/events').status_code == 404
    stream = browser.get(url + '/events')
    assert stream.status_code == 200 and stream.mimetype == 'text/event-stream'
    assert b'"access_confirmed":true' in stream.data


def test_policy_build_has_bounded_query_count(app):
    from sqlalchemy import event
    from guard_service.policy import compile_policy
    with app.app_context():
        router = db.session.get(Router, 'router-a')
        for i in range(30):
            db.session.add(Device(router_id=router.id, segment_id='segment-a', mac=f'02:00:00:01:00:{i:02x}',
                                 ip=f'10.1.1.{i+1}', epoch='one'))
        db.session.commit()
        statements = []
        def count(*args):
            statements.append(args[2])
        event.listen(db.engine, 'before_cursor_execute', count)
        try:
            assert len(compile_policy(router)['devices']) == 30
        finally:
            event.remove(db.engine, 'before_cursor_execute', count)
        assert len(statements) <= 12, len(statements)


def test_signed_challenge_is_bound_to_token_origin_operation_and_expiry():
    import hashlib
    from types import SimpleNamespace
    from guard_service.challenge import signed_challenge
    from guard_agent.browser_proof import LanProofServer
    from guard_agent.rci import RouterError
    token, machine = 'opaque-challenge', 'isolated-agent-key'
    router = SimpleNamespace(id='router-a', token_digest=hashlib.sha256(machine.encode()).hexdigest(), capabilities={'signed_proofs': True})
    row = SimpleNamespace(token_digest=hashlib.sha256(token.encode()).hexdigest(), endpoint_origin='https://lan.test',
                          expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=40))
    challenge = signed_challenge(router, row, 'https://exam.test', 'proofs')['challenge']
    agent = LanProofServer.__new__(LanProofServer)
    agent.cloud = SimpleNamespace(token=machine)
    context = {'token': token, 'origin': 'https://exam.test', 'endpoint_origin': 'https://lan.test'}
    agent.verify_challenge(challenge, context, 'proofs')
    for changed in ({'token': 'another-token'}, {'origin': 'https://battle.test'}, {'endpoint_origin': 'https://other.test'}):
        with pytest.raises(RouterError):
            agent.verify_challenge(challenge, {**context, **changed}, 'proofs')
    with pytest.raises(RouterError):
        agent.verify_challenge(challenge[:-1] + ('a' if challenge[-1] != 'a' else 'b'), context, 'proofs')
    with pytest.raises(RouterError):
        agent.verify_challenge(challenge, context, 'network-login')


def test_websocket_wakes_agent_after_committed_policy_change(app, events, enroll):
    import json
    import threading
    import websocket
    from werkzeug.serving import make_server
    headers, _ = enroll('router-a')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ws = websocket.create_connection(f'ws://127.0.0.1:{server.server_port}/api/v1/agent/events',
                                     header=headers, timeout=3, http_no_proxy=['*'])
    try:
        assert json.loads(ws.recv())['type'] == 'ready'
        with app.app_context():
            db.session.get(Router, 'router-a').desired_revision += 1
            db.session.commit()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if json.loads(ws.recv())['type'] == 'policy_changed':
                break
        else:
            pytest.fail('Policy notification was not delivered')
    finally:
        ws.close()
        server.shutdown()
        thread.join(timeout=5)
