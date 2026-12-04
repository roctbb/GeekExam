import io
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import Flask
from PIL import Image
from models import db, User, Test, Variant, Question, Attempt, Answer
from presence_models import PresenceConfig, PresenceEvent, ExamWifiAlert
from recording_models import ScreenSession, ScreenFrame, PauseAction
from routes.recordings import recordings_bp
from routes.attempts import attempts_bp
from routes.answers import answers_bp
from attempt_lifecycle import attempt_deadline, finish_if_expired
from attempt_pauses import apply_pause, timing
from time_utils import utc_iso
import screen_recording as screen


@pytest.fixture
def platform():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='screen-test', SQLALCHEMY_DATABASE_URI=os.getenv('GEEKEXAM_TEST_DATABASE_URL', 'sqlite://'))
    db.init_app(app)
    for blueprint in (recordings_bp, attempts_bp, answers_bp):
        app.register_blueprint(blueprint)
    with tempfile.TemporaryDirectory() as directory, patch('config.SCREEN_SPOOL_DIR', directory):
        with app.app_context():
            db.create_all()
            db.session.add_all([User(id=1, name='Teacher', role='teacher'), User(id=2, name='Student', role='student'),
                                User(id=3, name='Other', role='student')])
            test = Test(id=1, title='Test', code='SCREEN', created_by=1, is_active=True, time_limit=40)
            variant = Variant(id=1, test=test, title='V')
            question = Question(id=1, variant=variant, title='Q', type='text_input', check_type='manual', max_points=5)
            attempt = Attempt(test=test, variant=variant, user_id=2, max_points=5)
            db.session.add_all([test, question, attempt, Answer(attempt=attempt, question=question)])
            db.session.commit()
        def login(user_id, role='student'):
            client = app.test_client()
            with client.session_transaction() as session:
                session.update(user_id=user_id, role=role)
            return client
        yield SimpleNamespace(app=app, student=login(2), other=login(3), teacher=login(1, 'teacher'), directory=directory)
        with app.app_context():
            db.session.remove()
            db.drop_all()


def image():
    stream = io.BytesIO()
    Image.new('RGB', (800, 450), 'white').save(stream, 'WEBP')
    return stream.getvalue()


def preparation(platform):
    with platform.app.app_context():
        attempt = db.session.get(Attempt, 1)
        attempt.recording_required = True
        return screen.prepare(1, 2, 1, attempt=attempt)


def post_frame(client, prepared, body=None):
    return client.post(f'/api/screen-sessions/{prepared["id"]}/frames', data=image() if body is None else body,
        content_type='image/webp', headers={'X-Screen-Token': prepared['token']})


def test_recording_is_required_on_server_and_only_owner_with_token_can_upload(platform):
    prepared = preparation(platform)
    assert platform.student.get('/api/attempts/1').status_code == 423
    assert platform.student.put('/api/answers/1', json={'value': {'text': 'bypass'}}).status_code == 423
    assert post_frame(platform.other, prepared).status_code == 403
    assert post_frame(platform.student, {**prepared, 'token': 'forged'}).status_code == 403
    assert post_frame(platform.student, prepared).status_code == 200
    assert platform.student.get('/api/attempts/1').status_code == 423  # Another tab has no capture token.
    assert platform.student.get('/api/attempts/1', headers={'X-Screen-Token': prepared['token']}).status_code == 200
    assert platform.teacher.get('/api/attempts/1').json['user_name'] == 'Student'
    assert post_frame(platform.student, prepared).status_code == 429
    assert platform.student.get('/api/attempts/1/recording').status_code == 403
    snapshot = platform.teacher.get('/api/attempts/1/recording').json
    assert snapshot['pending_uploads'] == 1
    assert len(snapshot['frames']) == 1
    assert platform.student.get(snapshot['frames'][0]['url']).status_code == 403
    assert platform.teacher.get(snapshot['frames'][0]['url']).data == image()


def test_invalid_oversized_and_full_spool_frames_do_not_confirm_capture(platform):
    prepared = preparation(platform)
    assert post_frame(platform.student, prepared, b'x'*(screen.MAX_BYTES+1)).status_code == 413
    assert post_frame(platform.student, prepared, b'not-webp').status_code == 422
    with patch('config.SCREEN_SPOOL_MAX_BYTES', 1):
        assert post_frame(platform.student, prepared).status_code == 423
    with platform.app.app_context():
        assert db.session.get(ScreenSession, prepared['id']).last_frame_at is None
        assert db.session.query(ScreenFrame).count() == 0


def test_stop_alert_deduplicates_and_recovery_closes_gap(platform):
    prepared = preparation(platform)
    assert post_frame(platform.student, prepared).status_code == 200
    url = f'/api/screen-sessions/{prepared["id"]}/stop'
    for _ in range(2):
        assert platform.student.post(url, json={'reason': 'capture_stopped'}, headers={'X-Screen-Token': prepared['token']}).status_code == 200
    with platform.app.app_context():
        assert db.session.query(PresenceEvent).count() == 1
        assert db.session.query(ExamWifiAlert).count() == 1
        assert db.session.query(ExamWifiAlert).one().payload['teacher_id'] == 1
    renewed = preparation(platform)
    assert post_frame(platform.student, renewed).status_code == 200
    with platform.app.app_context():
        assert db.session.query(PresenceEvent).one().ended_at is not None
        row = db.session.get(ScreenSession, renewed['id'])
        row.last_frame_at = datetime.utcnow()-timedelta(seconds=21)
        db.session.commit()
        screen.interrupted(db.session.get(Attempt, 1), 'no_frames')
        db.session.commit()
        assert db.session.query(ExamWifiAlert).count() == 2


def test_unconfirmed_lan_blocks_access_and_alerts_even_while_frames_continue(platform):
    import guard_admission as guard
    from guard_client import GuardUnavailable
    from presence_models import AttemptPresence
    platform.app.before_request(guard.verify_request_proof)
    prepared = preparation(platform)
    assert post_frame(platform.student, prepared).status_code == 200
    with platform.app.app_context():
        db.session.add(PresenceConfig(test_id=1, strict_mode=True, require_guard=True, record_screen=True,
                                     guard_room_id='room', configured_by=1))
        db.session.add(AttemptPresence(attempt_id=1, guard_session_id='session', guard_device_id='device',
                                       guard_router_id='router', restriction_id='lease'))
        db.session.commit()
    with platform.student.session_transaction() as session:
        session['guard_attempts'] = [[1, 2, 1, 'lease']]
    proof_round = dict(state='ready',items=[dict(id='proof',url='https://lan/v1/browser-proof',token='opaque')])
    with patch('guard_cache.get', return_value=None), patch('guard_client.call', return_value=proof_round):
        challenge = platform.student.get('/api/attempts/1/control')
    assert challenge.status_code == 428
    headers = {'X-Guard-Ticket':challenge.json['guard_proof']['ticket'], 'X-Guard-Proofs':'proof',
               'X-Screen-Token':prepared['token']}
    with patch('guard_client.call', side_effect=GuardUnavailable('proof_not_ready')):
        for _ in range(2):
            denied = platform.student.get('/api/attempts/1/control',headers=headers)
            assert denied.status_code == 403 and denied.json['error_code'] == 'guard_proof_unconfirmed'
    with platform.app.app_context():
        event = db.session.query(PresenceEvent).one()
        began = event.started_at
        attempt = db.session.get(Attempt,1)
        screen.check_lan_alert(attempt, began+timedelta(seconds=19))
        assert db.session.query(ExamWifiAlert).count() == 0
        db.session.get(ScreenSession,prepared['id']).last_frame_at = datetime.utcnow()-timedelta(seconds=4)
        db.session.commit()
    assert post_frame(platform.student, prepared).status_code == 200
    with platform.app.app_context():
        assert screen.fresh(screen.active(db.session.get(Attempt,1)))
        assert db.session.query(PresenceEvent).one().ended_at is None
        for _ in range(2):
            screen.check_lan_alert(db.session.get(Attempt,1),began+timedelta(seconds=21))
            db.session.commit()
        alert = db.session.query(ExamWifiAlert).one()
        assert alert.payload['reason'] == 'local_network_unconfirmed'
        assert alert.payload['disconnected_at'] == utc_iso(began)
    stamp = utc_iso(datetime.utcnow())
    candidate = dict(user_id=2,method='browser_lan_proof',authorized=True,session_id='session',device_id='device',
                     router_id='router',restriction_id='lease',proved_at=stamp,last_confirmed_at=stamp)
    with patch('guard_client.call', return_value=candidate):
        restored = platform.student.get('/api/attempts/1/control',headers=headers)
        assert restored.status_code == 200 and restored.json['recording_ready']
    with platform.app.app_context():
        assert db.session.query(PresenceEvent).one().ended_at is not None
        assert db.session.query(ExamWifiAlert).count() == 1
        screen.lan_observation(1,2,confirmed=False)
        screen.lan_observation(1,2,confirmed=True)
        screen.check_lan_alert(db.session.get(Attempt,1),datetime.utcnow()+timedelta(seconds=30))
        assert db.session.query(PresenceEvent).count() == 2
        assert db.session.query(ExamWifiAlert).count() == 1  # A brief recovered failure is not sent later.


def test_recording_states_and_effective_pause_intervals_are_available_to_teacher(platform):
    prepared = preparation(platform)
    with platform.app.app_context():
        attempt = db.session.get(Attempt,1)
        assert screen.states([attempt])[1]['state'] == 'waiting'
    assert post_frame(platform.student, prepared).status_code == 200
    with platform.app.app_context():
        attempt = db.session.get(Attempt,1)
        assert screen.states([attempt])[1]['state'] == 'recording'
        assert screen.states([attempt],datetime.utcnow()+timedelta(seconds=21))[1]['state'] == 'stale'
        at = datetime.utcnow()
        apply_pause(attempt,1,'student',True,at)
        attempt.test.attempts_paused = True
        apply_pause(attempt,1,'classroom',True,at+timedelta(seconds=2))
        attempt.test.attempts_paused = False
        apply_pause(attempt,1,'classroom',False,at+timedelta(seconds=4))
        apply_pause(attempt,1,'student',False,at+timedelta(seconds=6))
        db.session.commit()
    result = platform.teacher.get('/api/attempts/1/recording').json
    assert result['pause_intervals'] == [dict(start=utc_iso(at),end=utc_iso(at+timedelta(seconds=6)))]
    assert len(result['pauses']) == 4
    assert platform.student.post(f'/api/screen-sessions/{prepared["id"]}/stop',
        headers={'X-Screen-Token':prepared['token']}).status_code == 200
    with platform.app.app_context():
        attempt = db.session.get(Attempt,1)
        assert screen.states([attempt])[1]['state'] == 'stopped'
        attempt.finished_at = datetime.utcnow()
        assert screen.states([attempt])[1]['state'] == 'finished'


def test_concurrent_old_and_new_recording_frames_lock_attempt_before_sessions(platform):
    with platform.app.app_context():
        if db.engine.dialect.name != 'postgresql':
            pytest.skip('row lock regression requires PostgreSQL')
    first = preparation(platform)
    assert post_frame(platform.student,first).status_code == 200
    with platform.app.app_context():
        db.session.get(ScreenSession,first['id']).last_frame_at = datetime.utcnow()-timedelta(seconds=5)
        db.session.commit()
    second = preparation(platform)
    new_client = platform.app.test_client()
    with new_client.session_transaction() as session:
        session.update(user_id=2,role='student')
    entered, new_started, new_saved, release = Event(), Event(), Event(), Event()
    save, lock = screen.save_frame, screen.lock_session
    def delayed(row, body):
        if row.id == first['id']:
            entered.set()
            assert release.wait(5)
        else:
            new_saved.set()
        return save(row,body)
    def traced(session_id,user_id):
        if str(session_id) == second['id']:
            new_started.set()
        return lock(session_id,user_id)
    with patch('screen_recording.save_frame',side_effect=delayed), patch('screen_recording.lock_session',side_effect=traced), ThreadPoolExecutor(2) as pool:
        old = pool.submit(post_frame,platform.student,first)
        assert entered.wait(5)
        new = pool.submit(post_frame,new_client,second)
        try:
            assert new_started.wait(5)
            assert not new_saved.wait(.3)  # The old request already owns Attempt, not just its session.
        finally:
            release.set()
        assert old.result(timeout=5).status_code == 200
        assert new.result(timeout=5).status_code == 200
    with platform.app.app_context():
        assert db.session.get(Attempt,1).screen_session_id == second['id']
        assert db.session.get(ScreenSession,first['id']).stopped_at is not None
    assert post_frame(platform.student,first).status_code == 410


def test_upload_failure_keeps_durable_spool_and_private_retry_succeeds(platform):
    prepared = preparation(platform)
    post_frame(platform.student, prepared)
    client = Mock()
    with platform.app.app_context(), patch('screen_recording.s3', return_value=client), patch('config.S3_BUCKET', 'private'):
        frame = db.session.query(ScreenFrame).one()
        client.put_object.side_effect = OSError('S3 offline')
        with pytest.raises(OSError):
            screen.maintain()
        assert screen.local_path(frame).exists() and not frame.uploaded
        client.put_object.side_effect = None
        screen.maintain()
        assert frame.uploaded and not screen.local_path(frame).exists()
        assert client.put_object.call_args.kwargs['CacheControl'] == 'private, no-store'
    with patch('screen_recording.s3', return_value=client):
        client.generate_presigned_url.return_value = 'https://private.example/signed'
        assert platform.teacher.get(f'/api/recording-frames/{frame.id}').status_code == 302


def test_pruning_retries_remote_delete_before_removing_metadata(platform):
    prepared = preparation(platform)
    post_frame(platform.student, prepared)
    client = Mock()
    with platform.app.app_context(), patch('screen_recording.s3', return_value=client):
        frame = db.session.query(ScreenFrame).one()
        frame.uploaded = True
        db.session.get(Attempt, 1).finished_at = datetime.utcnow()-timedelta(days=91)
        db.session.commit()
        client.delete_objects.return_value = {'Errors': [{'Code': 'AccessDenied'}]}
        with pytest.raises(RuntimeError):
            screen.prune()
        assert db.session.query(ScreenFrame).count() == 1
        client.delete_objects.return_value = {}
        screen.prune()
        assert db.session.query(ScreenFrame).count() == 0


def test_overlapping_manual_and_classroom_pauses_credit_time_once(platform):
    with platform.app.app_context():
        attempt = db.session.get(Attempt, 1)
        start = attempt.started_at
        apply_pause(attempt, 1, 'student', True, start+timedelta(minutes=10))
        attempt.test.attempts_paused = True
        apply_pause(attempt, 1, 'classroom', True, start+timedelta(minutes=12))
        assert timing(attempt, at=start+timedelta(minutes=25))['time_left'] == 30*60
        assert not finish_if_expired(attempt, start+timedelta(hours=2))
        attempt.test.attempts_paused = False
        apply_pause(attempt, 1, 'classroom', False, start+timedelta(minutes=20))
        assert attempt.paused_at == start+timedelta(minutes=10)
        apply_pause(attempt, 1, 'student', False, start+timedelta(minutes=25))
        assert attempt.paused_seconds == 15*60
        assert attempt_deadline(attempt) == start+timedelta(minutes=55)


def test_teacher_pause_blocks_questions_and_answers_and_new_join_inherits_class_pause(platform):
    with patch('socket_events.publish_attempt_change'), patch('attempt_lifecycle.release_restrictions'):
        assert platform.student.post('/api/tests/1/pause', json={'paused': True}).status_code == 403
        assert platform.teacher.post('/api/tests/1/pause', json={'paused': True}).status_code == 200
        assert platform.student.get('/api/attempts/1').status_code == 423
        assert platform.student.get('/api/attempts/1/control').json['paused'] is True
        assert platform.student.put('/api/answers/1', json={'value': {'text': 'bypass'}}).status_code == 423
        assert platform.other.post('/api/join', json={'code': 'SCREEN'}).status_code == 201
        with platform.app.app_context():
            assert db.session.get(Attempt, 2).paused_at is not None
        assert platform.teacher.post('/api/attempts/1/pause', json={'paused': True}).status_code == 200
        assert platform.teacher.post('/api/tests/1/pause', json={'paused': False}).status_code == 200
        assert platform.student.get('/api/attempts/1/control').json['paused'] is True
        assert platform.teacher.post('/api/attempts/1/pause', json={'paused': False}).status_code == 200
        assert platform.student.get('/api/attempts/1').status_code == 200


def test_strict_join_creates_no_attempt_until_network_and_first_screen_frame(platform):
    with platform.app.app_context():
        db.session.add(PresenceConfig(test_id=1, strict_mode=True, require_guard=True, record_screen=True,
                                     guard_room_id='room', configured_by=1))
        db.session.commit()
    def call(path, actor, **payload):
        if path == 'proofs/start':
            return dict(state='ready', items=[dict(id='proof', url='https://agent/v1/browser-proof', token='opaque')])
        at = utc_iso(datetime.utcnow())
        return dict(user_id=3, method='browser_lan_proof', authorized=True, session_id='session', device_id='device',
                    router_id='router', proved_at=at, last_confirmed_at=at, restriction_id='lease')
    with patch('guard_client.call', side_effect=call), patch('course_access.confirm'), patch('course_access.active_bindings', return_value=[{}]), patch('socket_events.publish_attempt_change'):
        proof = platform.other.post('/api/join', json={'code': 'SCREEN'}).json['guard_proof']
        response = platform.other.post('/api/join', json={'code': 'SCREEN', 'guard_ticket': proof['ticket'], 'proof_ids': ['proof']})
        prepared = response.json['screen_recording']
        with platform.app.app_context():
            assert db.session.query(Attempt).count() == 1
        headers = {'X-Screen-Token': prepared['token']}
        assert platform.other.post('/api/join', json={'code': 'SCREEN', 'recording_id': prepared['id']}, headers=headers).status_code == 423
        assert post_frame(platform.other, prepared).status_code == 200
        result = platform.other.post('/api/join', json={'code': 'SCREEN', 'recording_id': prepared['id']}, headers=headers)
        assert result.status_code == 201
        with platform.app.app_context():
            attempt = db.session.get(Attempt, result.json['attempt_id'])
            assert attempt.recording_required and attempt.screen_session_id == prepared['id']


def test_recording_migration_preserves_existing_rows_and_rolls_back():
    import importlib.util
    from pathlib import Path
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = Path(__file__).parents[1]/'migrations/versions/ab41d72e9c03_screen_recording_and_pauses.py'
    spec = importlib.util.spec_from_file_location('recording_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with sa.create_engine('sqlite://').begin() as connection:
        for table in ('users', 'tests', 'attempts', 'presence_configs'):
            connection.exec_driver_sql(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY)')
            connection.exec_driver_sql(f'INSERT INTO {table} VALUES (1)')
        with patch.object(migration, 'op', Operations(MigrationContext.configure(connection))):
            migration.upgrade()
            assert connection.exec_driver_sql('SELECT recording_required, paused_seconds, manual_paused FROM attempts').one() == (False, 0, False)
            assert connection.exec_driver_sql('SELECT record_screen FROM presence_configs').scalar() == False
            migration.downgrade()
        assert set(sa.inspect(connection).get_table_names()) == {'users','tests','attempts','presence_configs'}
        assert connection.exec_driver_sql('SELECT id FROM attempts').scalar() == 1


def test_stopped_or_finished_attempt_cannot_accept_late_frames(platform):
    prepared = preparation(platform)
    post_frame(platform.student, prepared)
    with platform.app.app_context():
        db.session.get(Attempt, 1).finished_at = datetime.utcnow()
        db.session.commit()
    assert post_frame(platform.student, prepared).status_code == 410
    with platform.app.app_context():
        assert db.session.query(ScreenFrame).count() == 1


def test_pause_cannot_rescue_an_already_expired_attempt(platform):
    with platform.app.app_context():
        attempt = db.session.get(Attempt, 1)
        attempt.started_at = datetime.utcnow()-timedelta(minutes=50)
        deadline = attempt_deadline(attempt)
        db.session.commit()
    with patch('attempt_lifecycle.release_restrictions'), patch('attempt_lifecycle.publish_attempt_finished'), patch('socket_events.publish_attempt_change'):
        assert platform.teacher.post('/api/tests/1/pause', json={'paused': True}).status_code == 200
    with platform.app.app_context():
        attempt = db.session.get(Attempt, 1)
        assert attempt.finished_at == deadline
        assert attempt.paused_at is None


@pytest.mark.skipif(not os.getenv('GEEKEXAM_TEST_DATABASE_URL', '').startswith('postgresql'), reason='Requires PostgreSQL row locks')
def test_pause_waits_for_inflight_save_then_blocks_later_writes(platform):
    locked, release = Event(), Event()
    from routes.answers import validate_answer as original
    def validate(*args):
        locked.set()
        assert release.wait(5)
        return original(*args)
    with patch('routes.answers.validate_answer', side_effect=validate), patch('socket_events.publish_attempt_change'), ThreadPoolExecutor(2) as pool:
        saving = pool.submit(platform.student.put, '/api/answers/1', json={'value': {'text': 'before pause'}})
        try:
            assert locked.wait(5)
            pausing = pool.submit(platform.teacher.post, '/api/tests/1/pause', json={'paused': True})
            assert not pausing.done()
        finally:
            release.set()
        assert saving.result(timeout=5).status_code == 200
        assert pausing.result(timeout=5).status_code == 200
    assert platform.student.put('/api/answers/1', json={'value': {'text': 'after pause'}}).status_code == 423
    with platform.app.app_context():
        assert db.session.get(Answer, 1).value == {'text': 'before pause'}
