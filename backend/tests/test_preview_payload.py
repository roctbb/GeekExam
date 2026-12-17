import json

import pytest
from flask import Flask
from sqlalchemy import event

from models import db, User, Test as ExamTest, Variant, Question
from routes.tests import tests_bp


@pytest.fixture
def platform():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='preview-payload', SQLALCHEMY_DATABASE_URI='sqlite://')
    db.init_app(app); app.register_blueprint(tests_bp)
    with app.app_context():
        db.create_all()
        db.session.add(User(id=1, name='Teacher', role='teacher'))
        test = ExamTest(title='Preview', instructions='Правила $x^2$', time_limit=45, created_by=1,
                        source_json=json.dumps({'huge': 'PRIVATE SOURCE' * 100000}))
        variant = Variant(test=test, title='Current')
        db.session.add_all([
            Question(variant=variant, order=0, title='Code', body='Condition', type='code_input', max_points=5,
                check_type='docker', allow_intermediate_check=False,
                ui_config={'starter_code': 'int main() {}', 'layout': 'split'},
                check_config={'lang': 'cpp', 'submission_modes': ['code'], 'allowed_languages': ['cpp'],
                    'entrypoint': 'main.cpp', 'max_files': 3, 'max_file_bytes': 12345, 'max_total_bytes': 23456,
                    'allowed_extensions': ['cpp'], 'tests': [{'input': 'HIDDEN FIXTURE' * 100000, 'expected': '42'}]}),
            Question(variant=variant, order=1, title='Fields', body='Fields body', type='multi_input', max_points=5,
                check_type='checker', check_config={'checker_code': 'PRIVATE CHECKER'},
                ui_config={'fields': [{'name': 'x', 'label': '$x$'}]}),
            Question(variant=variant, order=2, title='Defaults', type='interactive', max_points=5,
                check_type='manual', check_config=None, ui_config={'lang': 'python'}),
            Question(variant=variant, order=3, title='Legacy code', type='code_input', max_points=5,
                check_type='checker', check_config={'lang': 'javascript', 'checker_code': 'PRIVATE CHECKER'}),
        ])
        archived = Variant(test=test, title='Archived', order=1, archived=True)
        db.session.add(Question(variant=archived, title='Old private task', type='text_input', max_points=5,
                                check_type='exact', check_config={'answer': 'PRIVATE ANSWER'}))
        db.session.commit()
    client=app.test_client()
    with client.session_transaction() as session: session.update(user_id=1, role='teacher')
    yield app, client
    with app.app_context(): db.session.remove(); db.drop_all(); db.engine.dispose()


def test_preview_is_small_and_preserves_every_submission_control(platform):
    app, client = platform
    with app.app_context(): engine = db.engine
    statements=[]
    def capture(conn, cursor, statement, parameters, context, executemany): statements.append(statement)
    event.listen(engine, 'before_cursor_execute', capture)
    try: response=client.get('/api/tests/1?view=preview')
    finally: event.remove(engine, 'before_cursor_execute', capture)
    assert response.status_code==200
    assert len(response.data)<5000
    assert not any(word in response.text for word in ('PRIVATE SOURCE', 'PRIVATE CHECKER', 'HIDDEN FIXTURE', 'PRIVATE ANSWER'))
    assert not any('source_json' in sql or 'questions.check_config AS questions_check_config' in sql or 'attempts' in sql for sql in statements)
    assert len(statements)<=4
    data=response.json
    assert data['instructions']=='Правила $x^2$' and data['time_limit']==45
    assert 'source_json' not in data and len(data['variants'])==1
    code, fields, defaults, legacy=data['variants'][0]['questions']
    assert code['ui_config']=={'starter_code':'int main() {}','layout':'split'}
    assert code['submission_config']==dict(lang='cpp', submission_modes=['code'], allowed_languages=['cpp'],
        entrypoint='main.cpp', max_files=3, max_file_bytes=12345, max_total_bytes=23456, allowed_extensions=['cpp'])
    assert code['files_url']==f"/api/preview/questions/{code['id']}/files"
    assert fields['ui_config']=={'fields':[{'name':'x','label':'$x$'}]}
    assert 'check_config' not in fields and 'check_config' not in code
    assert defaults['submission_config']==dict(lang='python',allowed_languages=['python'],submission_modes=['files','code','project','repository'])
    assert legacy['check_config']=={'lang':'javascript'}


def test_preview_remains_staff_only_and_does_not_change_the_editor_payload(platform):
    app, client=platform
    anonymous=app.test_client()
    assert anonymous.get('/api/tests/1?view=preview').status_code==401
    with anonymous.session_transaction() as session: session.update(user_id=2,role='student')
    assert anonymous.get('/api/tests/1?view=preview').status_code==403
    full=client.get('/api/tests/1').json
    assert full['source_json']['huge'].startswith('PRIVATE SOURCE')
    assert full['variants'][0]['questions'][0]['check_config']['tests'][0]['input'].startswith('HIDDEN FIXTURE')


def test_editor_fetches_only_one_config_on_demand_and_checks_access(platform):
    from request_timing import install
    app, client = platform
    install(app, db)
    with app.app_context():
        engine = db.engine
        archived = Question.query.filter_by(title='Old private task').one().id
    statements = []
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(engine, 'before_cursor_execute', capture)
    try:
        response = client.get('/api/tests/1?view=editor')
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert response.status_code == 200 and len(response.data) < 5000
    assert 'api;dur=' in response.headers['Server-Timing']
    assert f'{len(statements)} queries' in response.headers['Server-Timing']
    assert not any('source_json' in sql or 'questions.check_config' in sql for sql in statements)
    data = response.json
    code = data['variants'][0]['questions'][0]
    assert 'check_config' not in code and 'source_json' not in data and len(data['variants']) == 1
    url = f"/api/tests/1/questions/{code['id']}/config"
    config = client.get(url).json
    assert config['editor_revision'] == data['editor_revision']
    assert config['check_config']['tests'][0]['input'].startswith('HIDDEN FIXTURE')
    assert client.get(url.replace('tests/1/', 'tests/2/')).status_code == 404
    assert client.get(f'/api/tests/1/questions/{archived}/config').status_code == 404
    with client.session_transaction() as session:
        session.update(user_id=2, role='student')
    assert client.get(url).status_code == 403
    assert client.get('/api/tests/1?view=editor').status_code == 403


def test_sparse_editor_save_keeps_config_and_rejects_stale_or_invalid_references(platform):
    app, client = platform
    with app.app_context():
        test = ExamTest(title='Exercise', created_by=1)
        variant = Variant(test=test, title='V')
        question = Question(variant=variant, order=0, title='Text', type='text_input', max_points=2,
                            check_type='exact', check_config={'answer': '42', 'score_step': 1})
        db.session.add(question)
        db.session.commit()
        url = f'/api/tests/{test.id}'
        qid = question.id
    payload = client.get(url + '?view=editor').json
    item = payload['variants'][0]['questions'][0]
    item['id'] = 1
    assert client.put(url, json=payload).status_code == 422
    item.update(id=qid, title='Changed')
    result = client.put(url, json=payload)
    assert result.status_code == 200, result.text
    assert client.put(url, json=payload).status_code in (409, 422)
    assert client.put(url + '/params', json=payload).status_code == 409
    with app.app_context():
        question = db.session.get(Question, qid)
        assert question.title == 'Changed' and question.check_config['answer'] == '42'
        assert question.delivery_config == {'score_step': 1}
    fresh = client.get(url + '?view=editor').json
    fresh['variants'][0]['questions'][0]['check_config'] = {'answer': '43'}
    assert client.put(url, json=fresh).status_code == 200
    with app.app_context():
        question = db.session.get(Question, qid)
        assert question.check_config == {'answer': '43'} and question.delivery_config == {}
