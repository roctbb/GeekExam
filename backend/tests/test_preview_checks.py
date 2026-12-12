import io
import json
import tempfile
from unittest.mock import patch

import pytest
from flask import Flask

from models import db, User, Test as ExamTest, Variant, Question, Attempt, Answer
from execution_models import ExecutionRun, ExecutionUpload
from routes.executor import executor_bp
from routes.tests import tests_bp
from celery_tasks.execution import dispatch_execution
from preview_checks import check_local_run
import executor_service as service
import executor_transport as transport


@pytest.fixture
def platform():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='preview-checks', SQLALCHEMY_DATABASE_URI='sqlite://')
    db.init_app(app)
    app.register_blueprint(executor_bp)
    app.register_blueprint(tests_bp)
    with tempfile.TemporaryDirectory() as directory, patch('config.EXECUTOR_STORAGE_DIR', directory), \
            patch('config.GEEKEXECUTOR_SECRET', 'preview-test-secret-' * 3), patch.object(dispatch_execution, 'delay') as queue:
        with app.app_context():
            db.create_all()
            db.session.add_all([User(id=1, name='Teacher', role='teacher'), User(id=2, name='Student', role='student'),
                                User(id=3, name='Another teacher', role='teacher')])
            test = ExamTest(title='Preview', created_by=1, time_limit=1, is_active=False)
            variant = Variant(test=test, title='Variant')
            db.session.add(Question(variant=variant, title='Question', type='text_input', check_type='exact',
                max_points=5, allow_intermediate_check=False, check_config={'answer': '42'}))
            db.session.commit()
        clients = []
        for user, role in [(1, 'teacher'), (2, 'student'), (3, 'teacher')]:
            client = app.test_client()
            with client.session_transaction() as session: session.update(user_id=user, role=role)
            clients.append(client)
        yield app, *clients, queue
        with app.app_context():
            db.session.remove(); db.drop_all(); db.engine.dispose()


def start(client, value=None, status=202):
    response = client.post('/api/questions/1/preview-check', json={'value': value})
    assert response.status_code == status, response.json
    return response.json


def test_local_checks_work_without_attempts_or_executor_credentials(platform):
    app, teacher, _, _, queue = platform
    with patch('config.GEEKEXECUTOR_SECRET', ''):
        run_id = start(teacher, {'text': '42'})['execution_id']
        queue.assert_called_once_with(run_id)
        with app.app_context():
            check_local_run(run_id)
            assert db.session.query(Attempt).count() == db.session.query(Answer).count() == 0
            run = db.session.get(ExecutionRun, run_id)
            assert run.answer_id is None and run.preview_user_id == 1 and not run.applied
        response = teacher.get('/api/executions/' + run_id)
        assert response.status_code == 200
        assert response.json['check_result']['points'] == 5
        assert response.json['subscription'] is None
        assert teacher.get('/api/tests/1').json['attempt_count'] == 0
        second = start(teacher, {'text': 'wrong'})['execution_id']
        with app.app_context(): check_local_run(second)
        assert teacher.get('/api/executions/' + second).json['check_result']['points'] == 0


def test_preview_run_and_upload_access_is_private_to_the_staff_owner(platform):
    app, teacher, student, another, _ = platform
    start(student, {'text': '42'}, 403)
    run_id = start(teacher, {'text': '42'})['execution_id']
    for client in (student, another):
        assert client.get('/api/executions/' + run_id).status_code == 403
        assert client.get('/api/executions/' + run_id + '/artifacts/' + 'a' * 64).status_code == 403
    response = teacher.post('/api/preview/files', data={'file': (io.BytesIO(b'print(42)'), 'solution.py')})
    assert response.status_code == 201
    file_id = response.json['id']
    assert teacher.get('/api/preview/files/' + file_id).data == b'print(42)'
    assert another.get('/api/preview/files/' + file_id).status_code == 404
    assert student.get('/api/preview/files').status_code == 403
    assert another.get('/api/preview/files').json['items'] == []


def test_executor_preview_uses_real_snapshots_and_result_does_not_change_student_grade(platform):
    app, teacher, _, another, queue = platform
    with app.app_context():
        q = db.session.get(Question, 1)
        q.type, q.check_type = 'code_input', 'docker'
        q.check_config = {'lang': 'python', 'tests': [{'input': '', 'expected': '42'}, {'input': 'secret', 'expected': '7', 'hidden': True}]}
        attempt = Attempt(test_id=1, variant_id=1, user_id=2, max_points=5, total_points=3)
        db.session.add(Answer(attempt=attempt, question=q, value={'code': 'student'}, points=3))
        db.session.commit()
    file_id = teacher.post('/api/preview/files', data={'file': (io.BytesIO(b'print(42)'), 'solution.py')}).json['id']
    start(another, {'mode': 'files', 'files': [{'upload_id': file_id}]}, 422)
    run_id = start(teacher, {'mode': 'files', 'files': [{'upload_id': file_id}]})['execution_id']
    with app.app_context():
        run = db.session.get(ExecutionRun, run_id)
        assert run.snapshot['files'][0]['name'] == 'solution.py'
        assert run.snapshot['user_id'] == 1 and len(run.snapshot['task']['test_config']['tests']) == 2
        result = dict(execution_id=run_id, state='done', points=2, comment='All passed',
            report=dict(passed=2, total=2, tests=[dict(number=i, verdict='passed') for i in (1, 2)]))
        digest = __import__('hashlib').sha256(transport.json_bytes(result)).hexdigest()
        service.accept_result(run_id, result, digest)
        service.accept_result(run_id, result, digest)
        assert db.session.get(Answer, 1).value == {'code': 'student'}
        assert db.session.get(Answer, 1).points == db.session.get(Attempt, 1).total_points == 3
        assert not db.session.get(ExecutionRun, run_id).applied
    response = teacher.get('/api/executions/' + run_id)
    assert response.json['check_result']['points'] == 5
    assert len(response.json['report']['tests']) == 2


def test_dispatch_runs_local_checker_in_worker_and_preserves_fractional_score(platform):
    app, teacher, _, _, _ = platform
    from types import SimpleNamespace
    with app.app_context():
        q = db.session.get(Question, 1)
        q.check_type = 'checker'
        q.check_config = {'score_step': .5, 'checker_code': "def check(value, maximum): return (2.5, 'Half')"}
        db.session.commit()
    run_id = start(teacher, {'text': 'test'})['execution_id']
    with patch.dict('sys.modules', {'application': SimpleNamespace(app=app)}): dispatch_execution.run(run_id)
    result = teacher.get('/api/executions/' + run_id).json
    assert result['check_result'] == dict(check_state='checked', points=2.5, check_comment='Half')


def test_manual_invalid_archived_and_running_limits_are_enforced(platform):
    app, teacher, _, _, _ = platform
    start(teacher, {'text': 42}, 422)
    with app.app_context():
        q = db.session.get(Question, 1); q.check_type = 'manual'; db.session.commit()
    start(teacher, {'text': '42'}, 422)
    with app.app_context():
        q = db.session.get(Question, 1); q.check_type = 'exact'; q.variant.archived = True; db.session.commit()
    start(teacher, {'text': '42'}, 409)
    with app.app_context():
        db.session.get(Variant, 1).archived = False; db.session.commit()
    for _ in range(5): start(teacher, {'text': '42'})
    start(teacher, {'text': '42'}, 429)


def test_preview_migration_preserves_existing_runs_and_uploads():
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from test_presence_migration import load_migration
    migration = load_migration('da59a3e04b12_preview_executions.py')
    with sa.create_engine('sqlite://').begin() as connection:
        connection.exec_driver_sql('CREATE TABLE users (id INTEGER PRIMARY KEY)')
        connection.exec_driver_sql('CREATE TABLE answers (id INTEGER PRIMARY KEY)')
        for table in ('execution_runs', 'execution_uploads'):
            connection.exec_driver_sql(f'CREATE TABLE {table} (id TEXT PRIMARY KEY, answer_id INTEGER NOT NULL REFERENCES answers(id))')
            connection.exec_driver_sql(f"INSERT INTO {table} VALUES ('existing', 7)")
        with patch.object(migration, 'op', Operations(MigrationContext.configure(connection))):
            migration.upgrade()
            for table in ('execution_runs', 'execution_uploads'):
                assert connection.exec_driver_sql(f'SELECT id, answer_id, preview_user_id FROM {table}').one() == ('existing', 7, None)
                connection.exec_driver_sql(f"INSERT INTO {table} VALUES ('preview', NULL, 1)")
            migration.downgrade()
        for table in ('execution_runs', 'execution_uploads'):
            assert connection.exec_driver_sql(f'SELECT id, answer_id FROM {table}').all() == [('existing', 7)]
