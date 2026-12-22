import copy
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
from flask_socketio import SocketIO

from models import db, User, Test, Variant, Question, Attempt, Answer
from routes.answers import answers_bp
from routes.attempts import attempts_bp
from routes.executor import executor_bp
from execution_models import ExecutionRun
from celery_tasks.execution import dispatch_execution
import executor_transport as transport
import hashlib, jwt, time, tempfile
from routes.tests import tests_bp
from socket_events import register_socket_handlers
from celery_tasks.check_answer import (
    check_single_answer, check_attempt_answers, finish_expired_attempts,
    _finalize_attempt_if_done_inner,
)
from validation import validate_answer
from attempt_lifecycle import finish_locked_attempt
from answer_limits import SHORT_FIELD_LIMIT, TEXT_LIMIT, CODE_LIMIT, REQUEST_LIMIT
from presence_models import AttemptPresence, PresenceConfig
from time_utils import utc_iso
from guard_client import GuardUnavailable
from course_access import CourseAccessUnavailable

TEST_DATABASE_URL = os.getenv('GEEKEXAM_TEST_DATABASE_URL', 'sqlite://')


class PlatformRegressionTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='test-only', SQLALCHEMY_DATABASE_URI=TEST_DATABASE_URL)
        db.init_app(self.app)
        for blueprint in (answers_bp, attempts_bp, executor_bp, tests_bp):
            self.app.register_blueprint(blueprint)
        self.socketio = SocketIO(self.app, async_mode='threading')
        register_socket_handlers(self.socketio)
        self.patch(patch.dict('sys.modules', dict.fromkeys(('manage', 'application', 'realtime'), SimpleNamespace(app=self.app, socketio=self.socketio))))
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.secret='native-regression-secret-'*3
        self.patch(patch('config.GEEKEXECUTOR_SECRET',self.secret))
        self.patch(patch('config.EXECUTOR_STORAGE_DIR',self.directory.name))
        self.patch(patch.object(dispatch_execution,'delay'))
        self.enqueue_answer=self.patch(patch.object(check_single_answer,'delay'))
        self.enqueue_attempt=self.patch(patch.object(check_attempt_answers,'delay'))
        with self.app.app_context():
            db.create_all()
            db.session.add_all([User(id=1, name='Teacher', role='teacher'),
                                User(id=2, name='Student', role='student'),
                                User(id=3, name='Other', role='student')])
            test = Test(title='Test', created_by=1, code='TEST', is_active=True)
            variant = Variant(title='Variant', test=test)
            question = Question(variant=variant, title='Question', type='text_input', max_points=10,
                                check_type='exact', check_config={'answer': 'reference'}, ui_config={},
                                allow_intermediate_check=True)
            attempt = Attempt(test=test, variant=variant, user_id=2, max_points=10)
            answer = Answer(attempt=attempt, question=question, value={'text': 'reference'})
            db.session.add_all([test, attempt, answer])
            db.session.commit()
        self.client = self.login()

    def patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def login(self, user_id=2, role='student'):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session.update(user_id=user_id, role=role)
        return client

    def change(self, *, attempt=None, answer=None, question=None, test=None):
        with self.app.app_context():
            for model, changes in ((Attempt, attempt), (Answer, answer), (Question, question), (Test, test)):
                for key, value in (changes or {}).items():
                    setattr(db.session.get(model, 1), key, value)
            db.session.commit()

    def state(self):
        with self.app.app_context():
            attempt, answer = db.session.get(Attempt, 1), db.session.get(Answer, 1)
            return SimpleNamespace(finished_at=attempt.finished_at, is_checked=attempt.is_checked,
                                   total_points=attempt.total_points, state=answer.check_state,
                                   points=answer.points, value=answer.value)

    def finish(self):
        self.assertEqual(self.client.post('/api/attempts/1/finish').status_code, 200)

    def callback(self, points=9):
        with self.app.app_context():
            answer=db.session.get(Answer,1)
            run=db.session.get(ExecutionRun,answer.latest_execution_id)
            value=dict(execution_id=run.id,state='done',points=points,comment='Native result')
            path=f'/api/executor/executions/{run.id}/result'
        raw=transport.json_bytes(value);now=int(time.time())
        token=jwt.encode(dict(iss='geekexecutor',aud='geekexam',purpose='execution-result',iat=now,exp=now+60,body_sha256=hashlib.sha256(raw).hexdigest()),self.secret,algorithm='HS256')
        return self.app.test_client().post(path,data=raw,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})

    def test_issued_variant_and_grade_survive_authoring_and_recheck(self):
        self.finish()
        check_single_answer.run(1)
        teacher = self.login(1, 'teacher')
        payload = teacher.get('/api/tests/1').json
        question = payload['variants'][0]['questions'][0]
        question.update(max_points=5, check_config={'answer': 'changed'}, body='New edition')
        self.assertEqual(teacher.put('/api/tests/1', json=payload).status_code, 200)
        results = self.client.get('/api/my-attempts/1/results').json
        self.assertEqual((results['total_points'], results['max_points']), (10, 10))
        self.assertEqual(results['questions'][0]['check_config']['answer'], 'reference')
        self.assertEqual(teacher.post('/api/attempts/1/recheck').status_code, 200)
        check_single_answer.run(*self.enqueue_answer.call_args.args, **self.enqueue_answer.call_args.kwargs)
        self.assertEqual(self.state().total_points, 10)
        history = teacher.get('/api/attempts/1').json['answers'][0]['grade_history']
        self.assertEqual((history[0]['action'], history[0]['teacher']), ('recheck', 'Teacher'))
        self.assertNotIn('grade_history', self.client.get('/api/my-attempts/1/results').json['answers'][0])
        other = self.login(3)
        joined = other.post('/api/join', json={'code': 'TEST'}).json
        updated = other.get(f"/api/attempts/{joined['attempt_id']}").json
        self.assertEqual((updated['max_points'], updated['questions'][0]['body']), (5, 'New edition'))

    @unittest.skipUnless(TEST_DATABASE_URL.startswith('postgresql'), 'Requires PostgreSQL row locks')
    def test_teacher_can_stop_while_strict_course_confirmation_is_waiting(self):
        start, resume = Event(), Event()
        with self.app.app_context():
            db.session.add(PresenceConfig(test_id=1, require_guard=True, strict_mode=True,
                                          guard_room_id='room', configured_by=1))
            db.session.commit()
        student = self.login(3)
        teacher = self.login(1, 'teacher')
        stamp = utc_iso(datetime.utcnow())
        proof = dict(user_id=3, authorized=True, method='browser_lan_proof', session_id='s',
                     device_id='d', router_id='r', restriction_id='lease', proved_at=stamp, last_confirmed_at=stamp)
        def confirm(*args):
            start.set()
            assert resume.wait(5)
        with patch('guard_client.call', return_value={'state': 'ready', 'items': [
                {'id': 'p', 'url': 'https://lan.test/', 'token': 't'}]}):
            ticket = student.post('/api/join', json={'code': 'TEST'}).json['guard_proof']['ticket']
        with patch('course_access.confirm', side_effect=confirm), patch('guard_client.call', return_value=proof), \
                patch('course_access.release') as release, ThreadPoolExecutor(2) as pool:
            entering = pool.submit(student.post, '/api/join', json={'code': 'TEST', 'guard_ticket': ticket, 'proof_ids': ['p']})
            try:
                self.assertTrue(start.wait(5))
                self.assertEqual(pool.submit(teacher.post, '/api/tests/1/deactivate').result(timeout=2).status_code, 200)
            finally:
                resume.set()
            self.assertEqual(entering.result(timeout=5).status_code, 404)
            release.assert_any_call(['lease'])
        with self.app.app_context():
            self.assertIsNone(Attempt.query.filter_by(user_id=3).first())

    def test_stale_tab_and_retry_cannot_overwrite_saved_text(self):
        other = self.login()
        old = other.get('/api/attempts/1').json['answers'][0]['value_revision']
        payload = dict(value={'text': 'first'}, value_revision=old)
        url = '/api/answers/1'
        saved = self.client.put(url, json=payload).json
        self.assertEqual(self.client.put(url, json=payload).json, saved)
        stale = other.put(url, json=dict(value={'text': 'stale'}, value_revision=old))
        self.assertEqual((stale.status_code, stale.json['value']), (409, {'text': 'first'}))
        self.assertEqual(other.put(url, json=dict(value={'text': 'old client'})).status_code, 409)
        self.assertEqual(other.put(url, json=dict(value={'text': 'chosen'}, value_revision=saved['value_revision'])).status_code, 200)

    def test_grading_resumes_after_broker_outage_and_ignores_late_duplicate(self):
        from celery_tasks.check_answer import recover_pending_answers
        self.enqueue_answer.side_effect = OSError('broker unavailable')
        self.enqueue_attempt.side_effect = OSError('broker unavailable')
        self.assertEqual(self.client.post('/api/answers/1/check').status_code, 200)
        self.finish()
        self.change(answer={'updated_at': datetime.utcnow() - timedelta(minutes=3)})
        self.enqueue_answer.side_effect = None
        recover_pending_answers.run()
        args, kwargs = self.enqueue_answer.call_args
        check_single_answer.run(*args, **kwargs)
        self.assertEqual(self.state().total_points, 10)
        self.login(1, 'teacher').put('/api/answers/1/grade', json={'points': 7})
        check_single_answer.run(*args, **kwargs)
        self.assertEqual(self.state().total_points, 7)

    def test_references_require_finished_owned_attempt(self):
        response = self.client.get('/api/my-attempts/1/results')
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('reference', response.get_data(as_text=True))
        self.assertNotIn('check_config', self.client.get('/api/attempts/1').json['questions'][0])
        self.finish()
        self.assertEqual(self.client.get('/api/my-attempts/1/results').json['questions'][0]['check_config'],
                         {'answer': 'reference'})
        self.assertEqual(self.login(3).get('/api/my-attempts/1/results').status_code, 403)
        self.assertEqual(self.app.test_client().get('/api/my-attempts/1/results').status_code, 401)

    def test_test_without_guard_opt_in_joins_without_contacting_guard(self):
        with self.app.app_context():
            db.session.add(PresenceConfig(test_id=1, guard_room_id='old-room', configured_by=1))
            db.session.commit()
        with patch('guard_client.call') as call:
            response = self.login(3).post('/api/join', json={'code': 'TEST'})
            self.assertEqual(response.status_code, 201)
            call.assert_not_called()

    def test_guard_proof_precedes_admission_and_is_bound_to_the_browser(self):
        with self.app.app_context():
            db.session.add(PresenceConfig(test_id=1, require_guard=True, guard_room_id='room', configured_by=1))
            db.session.commit()
        student = self.login(3)
        another_browser = self.login(3)
        code = {'code': 'TEST'}
        items = [{'id': 'proof', 'token': 'local-token', 'url': 'https://lan.example.test/v1/browser-proof'}]
        with patch('guard_client.call', return_value={'state': 'ready', 'items': items}) as start:
            first = student.post('/api/join', json=code)
            self.assertEqual(first.status_code, 202)
            self.assertEqual(start.call_args.args, ('proofs/start', 1))
            self.assertEqual(start.call_args.kwargs['test_id'], 1)
        ticket = {**code, 'guard_ticket': first.json['guard_proof']['ticket'], 'proof_ids': ['proof']}

        with patch('guard_client.call', side_effect=GuardUnavailable('proof_not_ready')) as consume:
            self.assertEqual(another_browser.post('/api/join', json=ticket).status_code, 403)
            consume.assert_not_called()
            refused = student.post('/api/join', json=ticket)
            self.assertEqual(refused.status_code, 403)
            self.assertEqual(refused.json['error_code'], 'guard_authorization_required')
        with self.app.app_context():
            self.assertIsNone(Attempt.query.filter_by(user_id=3).first())

        stamp = utc_iso(datetime.utcnow())
        proof = {'user_id': 3, 'authorized': True, 'method': 'browser_lan_proof', 'session_id': 'session',
                 'device_id': 'device', 'router_id': 'router', 'last_confirmed_at': stamp, 'proved_at': stamp}
        with patch('guard_client.call', return_value={**proof, 'authorized': False}):
            self.assertEqual(student.post('/api/join', json=ticket).status_code, 403)
        with patch('guard_client.call', return_value=proof):
            accepted = student.post('/api/join', json=ticket)
            self.assertEqual(accepted.status_code, 201)
        attempt_id = accepted.json['attempt_id']
        details = f'/api/attempts/{attempt_id}'
        first_detail = student.get(details).json
        self.assertTrue(first_detail['guard_required'])
        self.assertEqual(another_browser.get(details).status_code, 403)
        self.assertEqual(another_browser.post(details + '/finish').status_code, 403)
        answer_id = student.get(details).json['answers'][0]['id']
        self.assertEqual(another_browser.put(f'/api/answers/{answer_id}', json={'value': {'text': 'blocked'}}).status_code, 403)
        with self.app.app_context():
            self.assertEqual(db.session.get(AttemptPresence, attempt_id).guard_session_id, 'session')
        with patch('guard_client.call', return_value={'state': 'ready', 'items': items}):
            resume = another_browser.post('/api/join', json=code).json['guard_proof']['ticket']
        with patch('guard_client.call', return_value={**proof, 'session_id': 'new-session'}):
            joined = another_browser.post('/api/join', json={**ticket, 'guard_ticket': resume})
        self.assertEqual(joined.status_code, 200)
        self.assertEqual(joined.json['attempt_id'], attempt_id)
        self.assertEqual(another_browser.get(details).json['started_at'], first_detail['started_at'])
        self.assertEqual(student.get(details).status_code, 403)

    def test_strict_attempt_rechecks_lan_and_releases_only_its_device_restriction(self):
        with self.app.app_context():
            db.session.add(PresenceConfig(test_id=1, require_guard=True, strict_mode=True,
                                          guard_room_id='room', configured_by=1))
            db.session.commit()
        student = self.login(3)
        proof_round = {'state': 'ready', 'items': [{'id': 'proof', 'token': 'token', 'url': 'https://lan/v1/browser-proof'}]}
        at = utc_iso(datetime.utcnow())
        candidate = dict(user_id=3, authorized=True, method='browser_lan_proof', session_id='session',
                         device_id='device', router_id='router', restriction_id='lease', proved_at=at, last_confirmed_at=at)
        def join_ticket(browser):
            with patch('guard_client.call', return_value=proof_round):
                ticket = browser.post('/api/join', json={'code': 'TEST'}).json['guard_proof']['ticket']
            return dict(code='TEST', guard_ticket=ticket, proof_ids=['proof'])

        join = join_ticket(student)
        with patch('guard_client.call', side_effect=GuardUnavailable('restriction_pending')):
            self.assertEqual(student.post('/api/join', json=join).status_code, 409)
        with self.app.app_context():
            self.assertIsNone(Attempt.query.filter_by(user_id=3).first())
        course_sync = self.patch(patch('course_access.sync', return_value={'confirmed': ['lease'], 'stale': []}))
        with patch('guard_client.call', return_value=candidate), patch('course_access.confirm', side_effect=CourseAccessUnavailable):
            self.assertEqual(student.post('/api/join', json=join).status_code, 503)
        with self.app.app_context():
            self.assertIsNone(Attempt.query.filter_by(user_id=3).first())
        course_sync.assert_called_once_with(release=['lease'])
        course_sync.reset_mock()
        join = join_ticket(student)
        with patch('guard_client.call', return_value=candidate):
            joined = student.post('/api/join', json=join)
            self.assertEqual(joined.status_code, 201)
            attempt_id = joined.json['attempt_id']
            course_sync.assert_called_once_with(active=[{'id': 'lease', 'user_id': 3}])
        url = f'/api/attempts/{attempt_id}'
        def protected_read(revision=None):
            headers = {'X-Attempt-Revision': revision} if revision else {}
            with patch('guard_client.call', return_value=proof_round):
                challenge = student.get(url, headers=headers)
            self.assertEqual(challenge.status_code, 428)
            headers.update({'X-Guard-Ticket': challenge.json['guard_proof']['ticket'], 'X-Guard-Proofs': 'proof'})
            with patch('guard_client.call', return_value=candidate):
                return student.get(url, headers=headers).json

        initial = protected_read()
        with patch('routes.attempts._attempt_detail', side_effect=AssertionError('serialized unchanged test')):
            unchanged = protected_read(initial['revision'])
        self.assertTrue(unchanged['unchanged'])
        self.assertIn('server_time', unchanged)
        self.assertNotIn('questions', unchanged)
        self.assertNotIn('answers', unchanged)
        self.assertEqual(self.login(3).get(url, headers={'X-Attempt-Revision': initial['revision']}).status_code, 403)
        self.change(test={'time_limit': 20})
        extended = protected_read(initial['revision'])
        self.assertIn('questions', extended)
        self.assertNotEqual(extended['revision'], initial['revision'])
        socket = self.socketio.test_client(self.app, flask_test_client=student)
        room = {'room': f'attempt_{attempt_id}'}
        with patch('guard_client.call', return_value=proof_round):
            challenge = socket.emit('join', room, callback=True)['guard_proof']
        self.socketio.emit('answer_checked', {'checked_value': 'private'}, room=room['room'])
        self.assertFalse(socket.get_received())
        with patch('guard_client.call', return_value=candidate):
            joined = socket.emit('join', {**room, 'guard': {'ticket': challenge['ticket'], 'proof_ids': ['proof']}}, callback=True)
            self.assertEqual(joined, {'status': 'joined'})
        socket.disconnect()
        second = self.login(3)
        self.assertEqual(second.get(url).status_code, 403)
        rejoin = join_ticket(second)
        with patch('guard_client.call', return_value={**candidate, 'device_id': 'other'}) as call:
            self.assertEqual(second.post('/api/join', json=rejoin).status_code, 403)
            self.assertEqual(call.call_args.kwargs['restriction'], dict(id='lease', device_id='device', router_id='router'))
        with self.app.app_context():
            answer_id = Answer.query.filter_by(attempt_id=attempt_id).one().id
        save_url = f'/api/answers/{answer_id}'
        with patch('guard_client.call', return_value=proof_round):
            blocked = student.put(save_url, json={'value': {'text': '42'}})
            self.assertEqual(blocked.status_code, 428)
            ticket = blocked.json['guard_proof']['ticket']
        headers = {'X-Guard-Ticket': ticket, 'X-Guard-Proofs': 'proof'}
        self.assertEqual(student.get(url, headers=headers).status_code, 403)
        with patch('guard_client.call', side_effect=GuardUnavailable('proof_not_ready')):
            refused = student.put(save_url, headers=headers, json={'value': {'text': '42'}})
            self.assertEqual(refused.status_code, 403)
            self.assertEqual(refused.json['error_code'], 'guard_proof_unconfirmed')
        with self.app.app_context():
            self.assertIsNone(db.session.get(Answer, answer_id).value)
        candidate['session_id'] = 'renewed-on-original-device'
        with patch('guard_client.call', return_value=candidate):
            self.assertEqual(student.put(save_url, headers=headers, json={'value': {'text': '42'}}).status_code, 200)
        self.assertTrue(protected_read(extended['revision'])['unchanged'])
        with self.app.app_context():
            self.assertEqual(db.session.get(AttemptPresence, attempt_id).guard_session_id, candidate['session_id'])
        with patch('guard_client.call', return_value=proof_round):
            headers['X-Guard-Ticket'] = student.post(url+'/finish').json['guard_proof']['ticket']
        with patch('guard_client.call', side_effect=[candidate, {'ok': True}]) as call:
            self.assertEqual(student.post(url+'/finish', headers=headers).status_code, 200)
            self.assertEqual(call.call_args.args[0], 'restrictions/sync')
            self.assertEqual(call.call_args.kwargs, {'renew': [], 'release': ['lease']})
        course_sync.assert_called_with(release=['lease'])
        self.assertEqual(second.get(f'/api/my-attempts/{attempt_id}/results').status_code, 200)

    def test_strict_restriction_renews_without_browser_until_teacher_stops_test(self):
        from celery_tasks.presence import renew_restrictions
        with self.app.app_context():
            db.session.add(PresenceConfig(test_id=1, require_guard=True, strict_mode=True,
                                          guard_room_id='room', configured_by=1))
            db.session.add(AttemptPresence(attempt_id=1, guard_device_id='device', guard_router_id='router',
                                           guard_session_id='session', restriction_id='lease'))
            db.session.commit()
        self.patch(patch('config.GEEKEXAM_COURSE_ACCESS_SECRET', 'x'*32))
        sync = self.patch(patch('course_access.sync', return_value={'confirmed': [], 'stale': ['orphan', 'lease']}))
        with patch('guard_client.call', return_value={'ok': True}) as call:
            renew_restrictions.run()
            sync.assert_any_call(active=[{'id': 'lease', 'user_id': 2}])
            sync.assert_called_with(release_stale=['orphan'])
            call.assert_called_once_with('restrictions/sync', None, renew=['lease'], release=[])
            call.reset_mock()
            self.assertEqual(self.login(1, 'teacher').post('/api/tests/1/deactivate').status_code, 200)
            call.assert_called_once_with('restrictions/sync', None, renew=[], release=['lease'])
            sync.assert_called_with(release=['lease'])
            call.reset_mock()
            renew_restrictions.run()
            call.assert_not_called()
            sync.assert_called_with(release_stale=['orphan', 'lease'])

    def test_guard_admission_rechecks_test_after_network_verification(self):
        with self.app.app_context():
            db.session.add(PresenceConfig(test_id=1, require_guard=True, guard_room_id='room', configured_by=1))
            db.session.commit()
        student = self.login(3)
        items = [{'id': 'proof', 'token': 'local-token', 'url': 'https://lan.example.test/v1/browser-proof'}]
        with patch('guard_client.call', return_value={'state': 'ready', 'items': items}):
            ticket = student.post('/api/join', json={'code': 'TEST'}).json['guard_proof']['ticket']

        def verify_after_stop(*_args, **_kwargs):
            self.change(test={'is_active': False})
            stamp = utc_iso(datetime.utcnow())
            return {'user_id': 3, 'authorized': True, 'method': 'browser_lan_proof', 'session_id': 'session',
                    'device_id': 'device', 'router_id': 'router', 'last_confirmed_at': stamp, 'proved_at': stamp}

        with patch('guard_client.call', side_effect=verify_after_stop):
            response = student.post('/api/join', json={'code': 'TEST', 'guard_ticket': ticket, 'proof_ids': ['proof']})
        self.assertEqual(response.status_code, 404)
        with self.app.app_context():
            self.assertIsNone(Attempt.query.filter_by(user_id=3).first())

    def test_attempt_timestamps_have_explicit_utc_in_all_views(self):
        self.change(test={'time_limit': 5})
        detail = self.client.get('/api/attempts/1').json
        for key in ('started_at', 'server_time', 'time_deadline_at'):
            self.assertTrue(detail[key].endswith('Z'), key)
        self.finish()
        student = self.client.get('/api/my-attempts').json[0]
        teacher = self.login(1, 'teacher').get('/api/tests/1/attempts').json[0]
        result = self.client.get('/api/my-attempts/1/results').json
        for response in (student, teacher, result):
            self.assertEqual(response['started_at'], detail['started_at'])
            self.assertTrue(response['finished_at'].endswith('Z'))

    def test_test_results_rank_graded_questions_across_variants(self):
        finished_at = datetime.utcnow()
        self.change(attempt={'finished_at': finished_at, 'is_checked': True},
                    answer={'check_state': 'checked', 'points': 4.5},
                    question={'body': 'Условие первого варианта',
                              'check_config': {'answer': 'reference', 'private_instructions': 'internal'}})
        with self.app.app_context():
            test = db.session.get(Test, 1)
            original = db.session.get(Question, 1)
            second = Question(variant=original.variant, order=1, title='Second', type='text_input',
                              max_points=10, check_type='manual')
            other_variant = Variant(test=test, title='Other variant', order=1)
            other_question = Question(variant=other_variant, title=original.title, type='text_input',
                                      max_points=10, check_type='exact')
            unused_variant = Variant(test=test, title='Unused variant', order=2)
            unused_question = Question(variant=unused_variant, title='Third question', type='code_input',
                                       max_points=10, check_type='docker', check_config={'tests': [{'expected': '1'}]})
            perfect = Attempt(test=test, variant=original.variant, user_id=3, max_points=20,
                              finished_at=finished_at, is_checked=True)
            blank = Attempt(test=test, variant=other_variant, user_id=4, max_points=10,
                            finished_at=finished_at, is_checked=True)
            active = Attempt(test=test, variant=other_variant, user_id=5, max_points=10, is_checked=True)
            rechecking = Attempt(test=test, variant=other_variant, user_id=6, max_points=10,
                                 finished_at=finished_at)
            missing = Attempt(test=test, variant=other_variant, user_id=7, max_points=10,
                              finished_at=finished_at, is_checked=True)
            db.session.add(missing)
            db.session.add_all([User(id=i, name=f'Student {i}', role='student') for i in (4, 5, 6, 7)])
            db.session.add(unused_question)
            db.session.add_all([
                Answer(attempt_id=1, question=second, value={'text': 'Needs grading'}, points=0, check_state='error'),
                Answer(attempt=perfect, question=original, points=10, check_state='checked'),
                Answer(attempt=perfect, question=second, points=10, check_state='checked'),
                Answer(attempt=blank, question=other_question, points=0, check_state='checked'),
                Answer(attempt=active, question=other_question, points=10, check_state='checked'),
                Answer(attempt=rechecking, question=other_question, points=10, check_state='checked'),
            ])
            db.session.commit()
            other_question_id, second_id, unused_question_id = other_question.id, second.id, unused_question.id

        url = '/api/tests/1/results'
        self.assertEqual(self.client.get(url).status_code, 403)
        teacher = self.login(1, 'teacher')
        results = teacher.get(url).json
        self.assertEqual(len(results['attempts']), 6)
        self.assertEqual(results['question_summary'], [
            dict(question_id=other_question_id, order=0, title='Question', variant_title='Other variant',
                 below_max_count=1, graded_count=1),
            dict(question_id=1, order=0, title='Question', variant_title='Variant',
                 below_max_count=1, graded_count=2),
            dict(question_id=second_id, order=1, title='Second', variant_title='Variant',
                 below_max_count=0, graded_count=1),
        ])
        review = results['question_review']
        self.assertEqual([group['order'] for group in review], [0, 1])
        variants = review[0]['variants']
        self.assertEqual([row['question_id'] for row in variants], [1, other_question_id, unused_question_id])
        keys = ('correct_count', 'incorrect_count', 'skipped_count', 'ungraded_count')
        self.assertEqual([tuple(row[key] for key in keys) for row in variants],
                         [(1, 1, 0, 0), (0, 0, 2, 1), (0, 0, 0, 0)])
        self.assertEqual(tuple(review[1]['variants'][0][key] for key in keys), (1, 0, 0, 1))
        summary_url = '/api/tests/1/question-review'
        self.assertEqual(self.client.get(summary_url).status_code, 403)
        self.assertEqual(teacher.get('/api/tests/2/question-review').status_code, 404)
        self.assertEqual(teacher.get(summary_url).json, {'title': 'Test', 'question_review': review})
        details_url = '/api/tests/1/question-review/0'
        self.assertEqual(self.client.get(details_url).status_code, 403)
        self.assertEqual(teacher.get('/api/tests/2/question-review/0').status_code, 404)
        definitions = teacher.get(details_url).json['questions']
        self.assertEqual([question['id'] for question in definitions], [1, other_question_id, unused_question_id])
        self.assertEqual(definitions[0]['body'], 'Условие первого варианта')
        self.assertEqual(definitions[0]['check_config'], {'answer': 'reference'})
        self.assertEqual(definitions[2]['check_config'], {})

        self.assertEqual(teacher.put('/api/answers/1/grade', json={'points': 10}).status_code, 200)
        updated = teacher.get(url).json
        self.assertEqual(updated['question_summary'][1]['below_max_count'], 0)
        self.assertEqual(updated['question_review'][0]['variants'][0]['correct_count'], 2)

    def test_common_wrong_answers_use_the_same_grades_as_the_summary(self):
        finished_at = datetime.utcnow()
        self.change(attempt={'finished_at': finished_at, 'is_checked': True},
                    answer={'check_state': 'checked', 'points': 0, 'value': {'text': 'Синий'}})
        with self.app.app_context():
            question = db.session.get(Question, 1)
            for user_id, value, points, is_checked in (
                (3, {'text': ' синий  '}, 5, True),
                (4, {'text': '  ', 'mode': 'text', 'lang': 'text'}, 0, True),
                (5, {'text': 'синий'}, 10, True),
                (6, {'text': 'синий'}, 0, False),
            ):
                if user_id > 3:
                    db.session.add(User(id=user_id, name=f'Student {user_id}', role='student'))
                attempt = Attempt(test_id=1, variant=question.variant, user_id=user_id, max_points=10,
                                  finished_at=finished_at, is_checked=is_checked)
                db.session.add(Answer(attempt=attempt, question=question, value=value, points=points,
                                      check_state='checked'))
            db.session.commit()

        url = '/api/tests/1/questions/1/wrong-answers'
        self.assertEqual(self.client.get(url).status_code, 403)
        teacher = self.login(1, 'teacher')
        self.assertEqual(teacher.get('/api/tests/2/questions/1/wrong-answers').status_code, 404)
        result = teacher.get(url).json
        self.assertEqual(result['distinct_count'], 2)
        self.assertEqual(result['answers'][0], {'preview': 'Синий', 'count': 2, 'example_attempt_id': 1})
        self.assertIsNone(result['answers'][1]['preview'])
        summary = teacher.get('/api/tests/1/results').json['question_summary'][0]
        self.assertEqual(sum(row['count'] for row in result['answers']), summary['below_max_count'])
        self.assertEqual(teacher.get(url + '?include_skipped=0').json,
                         {'answers': result['answers'][:1], 'distinct_count': 1})

    def test_socket_rejects_anonymous_connections(self):
        self.assertFalse(self.socketio.test_client(self.app).is_connected())

    def test_socket_checks_room_owner_and_teacher_role(self):
        for user_id, role, allowed in [(2, 'student', True), (3, 'student', False),
                                       (1, 'teacher', True), (1, 'admin', True)]:
            with self.subTest(role=role, user=user_id):
                socket = self.socketio.test_client(self.app, flask_test_client=self.login(user_id, role))
                self.assertTrue(socket.is_connected())
                ack = socket.emit('join', {'room': 'attempt_1'}, callback=True)
                self.socketio.emit('answer_checked', {'checked_value': 'private'}, room='attempt_1')
                self.assertEqual(bool(socket.get_received()), allowed)
                self.assertEqual(ack, {'status': 'joined'} if allowed else {'error': 'Forbidden'})
                for data in [None, [], {}, {'room': '*'}, {'room': 'attempt_999'}, {'room': 1}]:
                    self.assertEqual(socket.emit('join', data, callback=True), {'error': 'Forbidden'})
                socket.disconnect()

    def test_result_list_socket_rooms_are_private_and_teacher_only(self):
        for user_id, role, room, allowed in [(2,'student','user_2',True),(3,'student','user_2',False),
                (2,'student','test_1',False),(1,'teacher','test_1',True),(1,'teacher','test_999',False)]:
            with self.subTest(user=user_id,room=room):
                socket=self.socketio.test_client(self.app,flask_test_client=self.login(user_id,role))
                ack=socket.emit('join',{'room':room},callback=True)
                self.assertEqual(ack,{'status':'joined'} if allowed else {'error':'Forbidden'})
                self.socketio.emit('attempt_list_updated',{'attempt_id':1},room=room)
                self.assertEqual(bool(socket.get_received()),allowed)
                socket.disconnect()

    def test_expired_save_finishes_at_deadline_without_accepting_value(self):
        started = datetime.utcnow() - timedelta(minutes=10)
        self.change(test={'time_limit': 1}, attempt={'started_at': started})
        response = self.client.put('/api/answers/1', json={'value': {'text': 'late'}})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.state().value, {'text': 'reference'})
        self.assertEqual(self.state().finished_at, started + timedelta(minutes=1))
        self.enqueue_attempt.assert_called_once_with(1)
        self.client.put('/api/answers/1', json={'value': None})
        self.enqueue_attempt.assert_called_once_with(1)

    def test_practice_mode_is_issued_at_join_without_overwriting_question_settings(self):
        teacher = self.login(1, 'teacher')
        self.change(question={'allow_intermediate_check': False})
        params = dict(title='Test', practice_mode=True)
        self.assertEqual(self.client.put('/api/tests/1/params', json=params).status_code, 403)
        self.assertEqual(teacher.put('/api/tests/1/params', json=params).status_code, 200)
        self.assertTrue(teacher.get('/api/tests/1?view=editor').json['practice_mode'])
        self.assertTrue(teacher.get('/api/tests/1').json['source_json']['practice_mode'])
        self.assertTrue(teacher.put('/api/tests/1/params', json={'title': 'Test'}).json['practice_mode'])
        self.assertFalse(self.client.get('/api/attempts/1').json['practice_mode'])
        self.assertEqual(self.client.post('/api/answers/1/check', json={'practice_mode': True}).status_code, 422)

        student = self.login(3)
        joined = student.post('/api/join', json={'code': 'TEST'})
        self.assertEqual(joined.status_code, 201)
        url = f"/api/attempts/{joined.json['attempt_id']}"
        detail = teacher.get('/api/tests/1').json
        self.assertFalse(detail['variants'][0]['questions'][0]['allow_intermediate_check'])
        detail['source_json']['practice_mode'] = False
        self.assertFalse(teacher.put('/api/tests/1', json=detail['source_json']).json['practice_mode'])
        attempt = student.get(url).json
        self.assertTrue(attempt['practice_mode'])
        self.assertTrue(attempt['questions'][0]['allow_intermediate_check'])
        self.assertNotIn('check_config', attempt['questions'][0])
        answer_url = f"/api/answers/{attempt['answers'][0]['id']}"
        self.assertEqual(self.client.post(answer_url + '/check').status_code, 403)
        for text, points in [('reference', 10), ('incorrect', 0)]:
            self.assertEqual(student.put(answer_url, json={'value': {'text': text}}).status_code, 200)
            before = student.get(url).json
            self.assertEqual(before['answers'][0]['check_state'], 'pending')
            self.assertEqual(student.post(answer_url + '/check').status_code, 200)
            args, kwargs = self.enqueue_answer.call_args
            check_single_answer.run(*args, **kwargs)
            data = student.get(url, headers={'X-Attempt-Revision': before['revision']}).json
            self.assertIsNone(data['total_points'])
            self.assertEqual(data['answers'][0]['check_state'], 'intermediate')
            self.assertEqual(data['answers'][0]['points'], points)
            if not points:
                self.assertNotIn('reference', str(data))

        self.assertEqual(student.post(url + '/finish').status_code, 200)
        self.assertEqual(student.post(answer_url + '/check').status_code, 422)
        check_attempt_answers.run(attempt['id'])
        result = student.get(url).json
        self.assertEqual(result['total_points'], 10)
        self.assertEqual(result['answers'][0]['value'], {'text': 'reference'})

    def test_practice_mode_does_not_enable_manual_checks(self):
        self.change(attempt={'practice_mode': True}, question={'check_type': 'manual'})
        self.assertFalse(self.client.get('/api/attempts/1').json['questions'][0]['allow_intermediate_check'])
        self.assertEqual(self.client.post('/api/answers/1/check').status_code, 422)
        self.enqueue_answer.assert_not_called()

    def test_practice_import_and_strict_boolean_validation(self):
        teacher = self.login(1, 'teacher')
        payload = teacher.get('/api/tests/1').json
        self.assertFalse(payload['practice_mode'])
        for value in ('false', 1, None):
            payload['practice_mode'] = value
            self.assertEqual(teacher.post('/api/tests', json=payload).status_code, 422)
            self.assertEqual(teacher.put('/api/tests/1/params', json=payload).status_code, 422)
        payload['practice_mode'] = True
        created = teacher.post('/api/tests', json=payload)
        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.json['practice_mode'])
        self.assertTrue(teacher.get(f"/api/tests/{created.json['id']}?view=preview").json['practice_mode'])

    def test_expired_intermediate_check_is_rejected(self):
        self.change(test={'time_limit': 1}, attempt={'started_at': datetime.utcnow() - timedelta(minutes=2)})
        self.assertEqual(self.client.post('/api/answers/1/check').status_code, 422)
        self.enqueue_answer.assert_not_called()
        self.assertIsNotNone(self.state().finished_at)

    def test_save_with_no_limit_or_before_deadline_still_works(self):
        for time_limit in [None, 10]:
            self.change(test={'time_limit': time_limit})
            self.assertEqual(self.client.put('/api/answers/1', json={'value': {'text': ''}}).status_code, 200)
            self.assertIsNone(self.state().finished_at)

    def test_expired_manual_finish_and_beat_use_actual_deadline(self):
        started = datetime.utcnow() - timedelta(minutes=2)
        self.change(test={'time_limit': 1}, attempt={'started_at': started})
        self.finish()
        self.assertEqual(self.state().finished_at, started + timedelta(minutes=1))
        self.assertEqual(self.client.post('/api/attempts/1/finish').status_code, 422)
        self.change(attempt={'finished_at': None})
        with self.app.app_context():
            db.session.add(AttemptPresence(attempt_id=1, restriction_id='expired'))
            db.session.commit()
        with patch('course_access.sync') as sync, patch('guard_client.call'):
            finish_expired_attempts.run()
            sync.assert_called_once_with(release=['expired'])
        self.assertEqual(self.state().finished_at, started + timedelta(minutes=1))

    def test_deleting_an_attempt_or_its_test_releases_the_corresponding_course_holds(self):
        with self.app.app_context():
            if db.engine.dialect.name == 'sqlite':
                db.session.connection().exec_driver_sql('PRAGMA foreign_keys=ON')
            second = Attempt(test_id=1, variant_id=1, user_id=3, max_points=10)
            db.session.add(second)
            db.session.flush()
            db.session.add_all([AttemptPresence(attempt_id=1, restriction_id='first'),
                                AttemptPresence(attempt_id=second.id, restriction_id='second')])
            db.session.commit()
        teacher = self.login(1, 'teacher')
        with patch('course_access.sync') as sync, patch('guard_client.call'):
            self.assertEqual(teacher.delete('/api/attempts/1').status_code, 204)
            sync.assert_called_once_with(release=['first'])
            sync.reset_mock()
            self.assertEqual(teacher.delete('/api/tests/1').status_code, 204)
            sync.assert_called_once_with(release=['second'])

    def test_single_recheck_invalidates_then_recalculates_total(self):
        self.change(question={'check_type': 'ai'}, attempt={'finished_at': datetime.utcnow(), 'is_checked': True,
                                                           'total_points': 2},
                    answer={'check_state': 'checked', 'points': 2})
        teacher = self.login(1, 'teacher')
        self.assertEqual(teacher.post('/api/answers/1/recheck').status_code, 200)
        self.assertFalse(self.state().is_checked)
        self.assertEqual(self.state().total_points,2)
        self.assertEqual(self.state().points,2)
        self.assertEqual(teacher.post('/api/answers/1/recheck').status_code, 422)
        self.assertEqual(self.callback().status_code, 200)
        self.assertEqual((self.state().points, self.state().total_points), (9, 9))
        self.assertTrue(self.state().is_checked)


    def test_checker_exception_finishes_instead_of_hanging(self):
        self.finish()
        with patch('checkers.check_types.exact.ExactChecker.check', side_effect=RuntimeError('failed')):
            check_single_answer.run(1)
        self.assertEqual(self.state().state, 'error')
        self.assertTrue(self.state().is_checked)


    def test_late_callback_cannot_overwrite_teacher_grade(self):
        self.change(question={'check_type': 'ai'})
        self.finish()
        self.assertEqual(self.callback().status_code,200)
        self.login(1, 'teacher').put('/api/answers/1/grade', json={'points': 5})
        self.assertEqual(self.callback().status_code,200)
        self.assertEqual((self.state().points, self.state().total_points), (5, 5))


    def test_teacher_is_notified_when_grading_becomes_available(self):
        socket = self.socketio.test_client(self.app, flask_test_client=self.login(1, 'teacher'))
        socket.emit('join', {'room': 'attempt_1'})
        self.finish()
        event = socket.get_received()[0]
        self.assertEqual(event['name'], 'attempt_finished')
        self.assertEqual(event['args'][0]['finished_at'], self.state().finished_at.isoformat() + 'Z')
        socket.disconnect()

    def test_finish_during_sync_intermediate_check_uses_final_result(self):
        def finish_during_check(*args):
            self.finish()
            check_attempt_answers.run(1)
            self.enqueue_answer.assert_not_called()
            return 7, 'Done'
        with patch('checkers.check_types.exact.ExactChecker.check', side_effect=finish_during_check):
            check_single_answer.run(1, intermediate=True)
        self.assertEqual((self.state().state, self.state().total_points), ('checked', 7))
        self.assertTrue(self.state().is_checked)
        # The final dispatch may arrive after the running check has already completed.
        check_attempt_answers.run(1)
        self.enqueue_answer.assert_not_called()
        self.assertEqual(self.state().total_points, 7)


    def test_intermediate_checks_keep_active_attempt_ungraded_including_empty_answers(self):
        for value in [None, {'text': 'reference'}]:
            self.change(answer={'value': value})
            check_single_answer.run(1, intermediate=True)
            self.assertEqual(self.state().state, 'pending')
            self.assertIsNone(self.state().points)
            self.assertFalse(self.state().is_checked)

    def test_old_sync_result_does_not_overwrite_new_answer(self):
        def edit_during_check(*args):
            self.assertEqual(self.client.put('/api/answers/1', json={'value': {'text': 'new'}}).status_code, 200)
            return 10, 'Old result'
        with patch('checkers.check_types.exact.ExactChecker.check', side_effect=edit_during_check):
            check_single_answer.run(1, intermediate=True)
        self.assertEqual(self.state().value, {'text': 'new'})
        self.assertEqual(self.state().state, 'pending')
        self.assertIsNone(self.state().points)

    def test_invalid_answer_shapes_are_rejected_without_replacing_saved_answer(self):
        for value in [[], ['bad'], 'bad', 5, {'text': []}, {'text': None}]:
            with self.subTest(value=value):
                self.assertEqual(self.client.put('/api/answers/1', json={'value': value}).status_code, 422)
                self.assertEqual(self.state().value, {'text': 'reference'})
        for body in [[], {'unrelated': 'value'}]:
            self.assertEqual(self.client.put('/api/answers/1', json=body).status_code, 422)

    def test_invalid_legacy_async_answer_becomes_error_instead_of_stuck_checking(self):
        self.change(question={'check_type': 'ai'}, answer={'value': ['bad legacy value']})
        self.finish()
        check_single_answer.run(1)
        self.assertEqual(self.state().state, 'error')
        self.assertTrue(self.state().is_checked)

    def test_unfinished_work_cannot_be_graded_or_rechecked(self):
        teacher = self.login(1, 'teacher')
        self.change(question={'check_type': 'manual'})
        self.assertEqual(teacher.put('/api/answers/1/grade', json={'points': 10}).status_code, 422)
        self.change(question={'check_type': 'ai'})
        self.assertEqual(teacher.post('/api/answers/1/recheck').status_code, 422)
        with self.app.app_context():
            db.session.get(Answer, 1).check_state = 'checked'
            db.session.commit()
            _finalize_attempt_if_done_inner(1, force_recalculate=True)
        self.assertFalse(self.state().is_checked)

    def test_grades_require_integer_points_in_range(self):
        self.finish()
        teacher = self.login(1, 'teacher')
        for points in [None, True, '5', -1, 11, 1000000, 1.5]:
            with self.subTest(points=points):
                self.assertEqual(teacher.put('/api/answers/1/grade', json={'points': points}).status_code, 422)
                self.assertIsNone(self.state().points)
        for points in [0, 10]:
            self.assertEqual(teacher.put('/api/answers/1/grade', json={'points': points}).status_code, 200)
            self.assertEqual(self.state().total_points, points)
        self.assertEqual(teacher.put('/api/answers/1/grade', json={'points': 5, 'comment': []}).status_code, 422)

    def test_grading_cannot_race_an_inflight_check(self):
        self.finish()
        self.change(answer={'check_state': 'checking'})
        self.assertEqual(self.login(1, 'teacher').put('/api/answers/1/grade', json={'points': 10}).status_code, 422)

    def test_partial_answer_drafts_and_custom_interactive_values_remain_valid(self):
        cases = [
            ('text_input', {}, {'text': ''}),
            ('code_input', {}, {'code': '', 'lang': 'python'}),
            ('multi_input', {'fields': [{'name': 'a'}]}, {'a': ''}),
            ('true_false_table', {'statements': ['a', 'b']}, {'answers': [False, None]}),
            ('choice_table', {'items': [{}], 'options': [{'value': 0}]}, {'answers': [0]}),
            ('matrix_input', {'size': 2}, {'matrix': [['', '0'], ['', '']], 'fields': {}}),
            ('interactive', {}, [1, 2]),
        ]
        for kind, ui, value in cases:
            with self.subTest(kind=kind):
                validate_answer(value, SimpleNamespace(type=kind, ui_config=ui, check_type='manual'))

    def test_answer_length_limits_reject_oversized_drafts_without_losing_saved_answer(self):
        for kind, value, limit in [
            ('text_input', lambda n: {'text': 'a' * n}, TEXT_LIMIT),
            ('code_input', lambda n: {'code': 'a' * n, 'lang': 'cpp'}, CODE_LIMIT),
            ('multi_input', lambda n: {'second': 'a' * n}, SHORT_FIELD_LIMIT),
            ('matrix_input', lambda n: {'matrix': [['a' * n]]}, SHORT_FIELD_LIMIT),
            ('interactive', lambda n: ['a' * n], CODE_LIMIT),
        ]:
            with self.subTest(kind=kind):
                self.change(question={'type': kind, 'ui_config': {'size': 1}, 'check_type': 'manual'})
                self.assertEqual(self.client.put('/api/answers/1', json={'value': value(limit)}).status_code, 200)
                before = self.state().value
                rejected = self.client.put('/api/answers/1', json={'value': value(limit + 1)})
                self.assertEqual(rejected.status_code, 422)
                self.assertIn('символов', rejected.json['error'])
                self.assertEqual(self.state().value, before)
        self.assertEqual(self.client.put('/api/answers/1', json={
            'value': ['x' * REQUEST_LIMIT]}).status_code, 413)

    def test_answer_limits_cover_unknown_fields_and_nested_interactive_data(self):
        for value in [{'text': 'ok', 'extra': 'x' * (TEXT_LIMIT + 1)},
                      {'text': '\U0001f600' * (TEXT_LIMIT // 2 + 1)}]:
            self.assertEqual(self.client.put('/api/answers/1', json={'value': value}).status_code, 422)
            self.assertEqual(self.state().value, {'text': 'reference'})
        self.change(question={'type': 'interactive', 'check_type': 'manual'})
        value = 'ok'
        for _ in range(22):
            value = [value]
        self.assertEqual(self.client.put('/api/answers/1', json={'value': value}).status_code, 422)



    def test_extending_55_to_70_adds_exactly_15_minutes_and_cannot_repeat_from_stale_page(self):
        started = datetime.utcnow() - timedelta(minutes=40)
        self.change(test={'time_limit': 55}, attempt={'started_at': started})
        before = self.client.get('/api/attempts/1').json
        teacher = self.login(1, 'teacher')
        payload = {'minutes': 15, 'expected_time_limit': 55}
        self.assertEqual(self.client.post('/api/tests/1/extend-time', json=payload).status_code, 403)
        response = teacher.post('/api/tests/1/extend-time', json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['time_limit'], 70)
        after = self.client.get('/api/attempts/1').json
        self.assertEqual(datetime.fromisoformat(after['time_deadline_at']) -
                         datetime.fromisoformat(before['time_deadline_at']), timedelta(minutes=15))
        self.assertEqual(after['started_at'], before['started_at'])
        self.assertIsNone(after['finished_at'])
        self.assertEqual(teacher.post('/api/tests/1/extend-time', json=payload).status_code, 409)
        self.assertEqual(teacher.put('/api/tests/1/params', json={
            'title': 'Stale editor', 'time_limit': 55, 'expected_time_limit': 55}).status_code, 409)
        self.assertEqual(teacher.get('/api/tests/1').json['source_json']['time_limit'], 70)

    def test_absolute_limit_change_55_to_70_moves_deadline_by_15_minutes(self):
        self.change(test={'time_limit': 55})
        before = self.client.get('/api/attempts/1').json['time_deadline_at']
        response = self.login(1, 'teacher').put('/api/tests/1/params', json={
            'title': 'Test', 'time_limit': 70, 'expected_time_limit': 55})
        self.assertEqual(response.status_code, 200)
        after = self.client.get('/api/attempts/1').json['time_deadline_at']
        self.assertEqual(datetime.fromisoformat(after) - datetime.fromisoformat(before), timedelta(minutes=15))

    def test_stopping_test_finishes_active_work_and_notifies_student(self):
        socket = self.socketio.test_client(self.app, flask_test_client=self.client)
        socket.emit('join', {'room': 'attempt_1'})
        before = self.state().value
        response = self.login(1, 'teacher').post('/api/tests/1/deactivate')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['finished_attempts'], 1)
        self.assertIsNotNone(self.state().finished_at)
        self.assertEqual(self.state().value, before)
        self.enqueue_attempt.assert_called_once_with(1)
        self.assertEqual(socket.get_received()[0]['name'], 'attempt_finished')
        self.assertEqual(self.client.put('/api/answers/1', json={'value': {'text': 'late'}}).status_code, 422)
        self.assertEqual(self.login(3).post('/api/join', json={'code': 'TEST'}).status_code, 404)
        stopped_at = self.state().finished_at
        self.assertEqual(self.login(1, 'teacher').post('/api/tests/1/deactivate').json['finished_attempts'], 0)
        self.assertEqual(self.state().finished_at, stopped_at)
        socket.disconnect()

    def test_invalid_imports_are_rejected_and_valid_test_can_be_activated(self):
        teacher = self.login(1, 'teacher')
        valid = {'title': 'New', 'variants': [{'questions': [
            {'title': 'Q', 'type': 'text_input', 'check_type': 'exact', 'max_points': 1,
             'check_config': {'answer': 'yes'}},
        ]}]}
        invalid = [[], {'title': 'Empty', 'variants': []},
                   {'title': 'Empty', 'variants': [{'questions': []}]}]
        for path, value in [('time_limit', 0), ('time_limit', True), ('title', '')]:
            invalid.append({**valid, path: value})
        for key, value in [('max_points', -1), ('max_points', '1'), ('check_config', []), ('type', [])]:
            payload = copy.deepcopy(valid)
            payload['variants'][0]['questions'][0][key] = value
            invalid.append(payload)
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertEqual(teacher.post('/api/tests', json=payload).status_code, 422)
                self.assertEqual(teacher.put('/api/tests/1', json=payload).status_code, 422)
        response = teacher.post('/api/tests', json=valid)
        self.assertEqual(response.status_code, 201)
        test_id = response.json['id']
        teacher.put(f'/api/tests/{test_id}/code', json={'code': 'NEW'})
        with self.app.app_context():
            db.session.add(User(id=4, name='Class teacher', role='teacher'))
            db.session.commit()
        leader = self.login(4, 'teacher')
        self.assertEqual(leader.post(f'/api/tests/{test_id}/activate').status_code, 200)
        self.assertEqual(teacher.post(f'/api/tests/{test_id}/activate').status_code, 200)
        with self.app.app_context():
            self.assertEqual(db.session.get(Test, test_id).activated_by, 4)

    def test_legacy_empty_test_cannot_be_activated_or_joined(self):
        with self.app.app_context():
            test = Test(title='Empty', code='EMPTY', created_by=1, is_active=True)
            db.session.add(test)
            db.session.commit()
            test_id = test.id
        self.assertEqual(self.login(1, 'teacher').post(f'/api/tests/{test_id}/activate').status_code, 422)
        self.assertEqual(self.client.post('/api/join', json={'code': 'EMPTY'}).status_code, 422)

    @unittest.skipUnless(TEST_DATABASE_URL.startswith('postgresql'), 'Requires PostgreSQL row locks')
    def test_stop_waits_for_admitted_student_and_finishes_the_new_attempt(self):
        locked, release, stopped = Event(), Event(), Event()
        joining = self.login(3)
        teacher = self.login(1, 'teacher')

        def choose(variants):
            locked.set()
            if not release.wait(5):
                raise AssertionError('Timed out waiting to admit student')
            return variants[0]

        def stop():
            response = teacher.post('/api/tests/1/deactivate')
            stopped.set()
            return response

        with patch('routes.attempts.random.choice', side_effect=choose), ThreadPoolExecutor(2) as pool:
            join_future = pool.submit(joining.post, '/api/join', json={'code': 'TEST'})
            try:
                self.assertTrue(locked.wait(5))
                stop_future = pool.submit(stop)
                self.assertFalse(stopped.wait(0.15))
            finally:
                release.set()
            self.assertEqual(join_future.result(timeout=5).status_code, 201)
            self.assertEqual(stop_future.result(timeout=5).json['finished_attempts'], 2)
        with self.app.app_context():
            self.assertEqual(Attempt.query.filter_by(finished_at=None).count(), 0)

    @unittest.skipUnless(TEST_DATABASE_URL.startswith('postgresql'), 'Requires PostgreSQL row locks')
    def test_finish_waits_for_answer_save_to_commit(self):
        locked, release, finish_done = Event(), Event(), Event()
        save_client, finish_client = self.login(), self.login()
        def validate_while_locked(*args):
            locked.set()
            if not release.wait(5):
                raise AssertionError('Timed out waiting to release the save')
            return validate_answer(*args)
        def finish():
            response = finish_client.post('/api/attempts/1/finish')
            finish_done.set()
            return response
        with patch('routes.answers.validate_answer', side_effect=validate_while_locked), ThreadPoolExecutor(2) as pool:
            save = pool.submit(save_client.put, '/api/answers/1', json={'value': {'text': 'last edit'}})
            try:
                self.assertTrue(locked.wait(5))
                finish_request = pool.submit(finish)
                self.assertFalse(finish_done.wait(0.15))
            finally:
                release.set()
            self.assertEqual(save.result(timeout=5).status_code, 200)
            self.assertEqual(finish_request.result(timeout=5).status_code, 200)
        self.assertEqual(self.state().value, {'text': 'last edit'})
        self.assertIsNotNone(self.state().finished_at)

    @unittest.skipUnless(TEST_DATABASE_URL.startswith('postgresql'), 'Requires PostgreSQL row locks')
    def test_save_waiting_for_finish_cannot_write_after_submission(self):
        locked, release, save_done = Event(), Event(), Event()
        save_client, finish_client = self.login(), self.login()
        def finish_while_locked(attempt):
            locked.set()
            if not release.wait(5):
                raise AssertionError('Timed out waiting to release the finish')
            return finish_locked_attempt(attempt)
        def save():
            response = save_client.put('/api/answers/1', json={'value': {'text': 'too late'}})
            save_done.set()
            return response
        with patch('routes.attempts.finish_locked_attempt', side_effect=finish_while_locked), ThreadPoolExecutor(2) as pool:
            finish_request = pool.submit(finish_client.post, '/api/attempts/1/finish')
            try:
                self.assertTrue(locked.wait(5))
                save_request = pool.submit(save)
                self.assertFalse(save_done.wait(0.15))
            finally:
                release.set()
            self.assertEqual(finish_request.result(timeout=5).status_code, 200)
            self.assertEqual(save_request.result(timeout=5).status_code, 422)
        self.assertEqual(self.state().value, {'text': 'reference'})


if __name__ == '__main__':
    unittest.main()
