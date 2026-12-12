import copy
import json

import pytest
from flask import Flask

from models import db, Answer, Attempt, Test as ExamTest, User
from routes.attempts import attempts_bp
from routes.tests import tests_bp


PAYLOAD = {
    'title': 'Контрольная',
    'variants': [{'title': 'Вариант 1', 'questions': [{
        'title': 'Первое задание', 'type': 'text_input', 'max_points': 5,
        'check_type': 'exact', 'check_config': {'answer': '42'},
    }]}],
}
INSTRUCTIONS = '**Время — 150 минут.**\n\n- Координаты: `(x, y)`.\n- Разрешён калькулятор.'


@pytest.fixture
def platform():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='instructions-test', SQLALCHEMY_DATABASE_URI='sqlite://')
    db.init_app(app)
    app.register_blueprint(tests_bp)
    app.register_blueprint(attempts_bp)
    with app.app_context():
        db.create_all()
        db.session.add_all([User(id=1, name='Учитель', role='teacher'), User(id=2, name='Ученик', role='student')])
        db.session.commit()
    teacher, student = app.test_client(), app.test_client()
    for client, user_id, role in ((teacher, 1, 'teacher'), (student, 2, 'student')):
        with client.session_transaction() as session:
            session.update(user_id=user_id, role=role)
    yield app, teacher, student
    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def test_instructions_roundtrip_params_import_and_student_attempt(platform):
    app, teacher, student = platform
    response = teacher.post('/api/tests', json={**copy.deepcopy(PAYLOAD), 'instructions': INSTRUCTIONS})
    assert response.status_code == 201
    test_id = response.json['id']
    detail = teacher.get(f'/api/tests/{test_id}').json
    assert detail['instructions'] == detail['source_json']['instructions'] == INSTRUCTIONS

    with app.app_context():
        test = db.session.get(ExamTest, test_id)
        variant = test.current_variants[0]
        attempt = Attempt(test=test, variant=variant, user_id=2, max_points=5)
        db.session.add(attempt)
        db.session.flush()
        db.session.add(Answer(attempt=attempt, question=variant.questions[0]))
        db.session.commit()
        attempt_id, variant_id = attempt.id, variant.id

    params = {'title': PAYLOAD['title'], 'time_limit': None, 'instructions': INSTRUCTIONS + '\n\nВсе задания независимы.'}
    assert teacher.put(f'/api/tests/{test_id}/params', json=params).status_code == 200
    detail = teacher.get(f'/api/tests/{test_id}').json
    assert detail['source_json']['instructions'] == params['instructions']
    # A full authoring save must also retain the explanation without revising questions.
    assert teacher.put(f'/api/tests/{test_id}', json=detail['source_json']).status_code == 200
    response = student.get(f'/api/attempts/{attempt_id}')
    assert response.status_code == 200
    assert response.json['instructions'] == params['instructions']
    assert response.json['variant_id'] == variant_id
    assert len(response.json['questions']) == len(response.json['answers']) == 1
    assert response.json['max_points'] == 5
    assert 'check_config' not in response.json['questions'][0]
    assert student.put(f'/api/tests/{test_id}/params', json=params).status_code == 403

    params['instructions'] = ' \n '
    assert teacher.put(f'/api/tests/{test_id}/params', json=params).json['instructions'] is None
    assert student.get(f'/api/attempts/{attempt_id}').json['instructions'] is None


def test_old_payload_and_omitted_params_keep_instructions_optional(platform):
    _, teacher, _ = platform
    response = teacher.post('/api/tests', json=copy.deepcopy(PAYLOAD))
    assert response.status_code == 201
    assert response.json['instructions'] is None
    path = f"/api/tests/{response.json['id']}/params"
    params = {'title': PAYLOAD['title'], 'instructions': INSTRUCTIONS}
    assert teacher.put(path, json=params).status_code == 200
    params.pop('instructions')
    assert teacher.put(path, json=params).json['instructions'] == INSTRUCTIONS


@pytest.mark.parametrize('invalid', [42, True, [], {}])
def test_invalid_instructions_rejected_before_save(platform, invalid):
    app, teacher, _ = platform
    assert teacher.post('/api/tests', json={**copy.deepcopy(PAYLOAD), 'instructions': invalid}).status_code == 422
    response = teacher.post('/api/tests', json={**copy.deepcopy(PAYLOAD), 'instructions': INSTRUCTIONS})
    test_id = response.json['id']
    assert teacher.put(f'/api/tests/{test_id}/params', json={'title': 'Изменено', 'instructions': invalid}).status_code == 422
    with app.app_context():
        test = db.session.get(ExamTest, test_id)
        assert test.title == PAYLOAD['title']
        assert test.instructions == json.loads(test.source_json)['instructions'] == INSTRUCTIONS


def test_instructions_migration_preserves_existing_tests():
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from unittest.mock import patch
    from test_presence_migration import load_migration

    migration = load_migration('c7a9140e2b65_test_instructions.py')
    with sa.create_engine('sqlite://').begin() as connection:
        connection.exec_driver_sql('CREATE TABLE tests (id INTEGER PRIMARY KEY, title TEXT NOT NULL)')
        connection.exec_driver_sql("INSERT INTO tests VALUES (1, 'Existing test')")
        with patch.object(migration, 'op', Operations(MigrationContext.configure(connection))):
            migration.upgrade()
            assert connection.exec_driver_sql('SELECT id, title, instructions FROM tests').one() == (1, 'Existing test', None)
            migration.downgrade()
        assert connection.exec_driver_sql('SELECT id, title FROM tests').one() == (1, 'Existing test')
