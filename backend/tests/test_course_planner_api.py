import time
import unittest

import jwt
from flask import Flask

from models import db, User, Test, Variant, Question
from routes.course_planner import planner_bp


class CoursePlannerApiTests(unittest.TestCase):
    secret = 'planner-test-secret-at-least-32-characters'

    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='test', SQLALCHEMY_DATABASE_URI='sqlite://', COURSE_PLANNER_SECRET=self.secret)
        db.init_app(self.app)
        self.app.register_blueprint(planner_bp)
        with self.app.app_context():
            db.create_all()
            db.session.add_all([User(id=1, name='Teacher', role='teacher'), User(id=2, name='Student', role='student')])
            for i in range(1, 62):
                db.session.add(Test(id=i, title=f'Test {i:03d}', created_by=1, source_json='PRIVATE_REFERENCE', time_limit=30))
            db.session.flush()
            variant = Variant(test_id=1, title='Variant', order=0)
            db.session.add(variant)
            db.session.flush()
            db.session.add(Question(variant_id=variant.id, title='Question', type='code_input', check_type='docker', max_points=10,
                                    check_config={'secret': 'PRIVATE_TEST_INPUT'}))
            db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def headers(self, subject='1', **extra):
        now = int(time.time())
        claims = {'iss': 'codingprojects', 'aud': 'geekexam', 'sub': subject, 'purpose': 'course-planner',
                  'scope': 'catalog:read content:read', 'iat': now, 'exp': now + 60, **extra}
        return {'Authorization': 'Bearer ' + jwt.encode(claims, self.secret, algorithm='HS256')}

    def test_identity_scope_and_lifetime_are_required(self):
        path = '/integrations/course-planner/v1/manifest'
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.headers('2')).status_code, 403)
        self.assertEqual(self.client.get(path, headers=self.headers(aud='other')).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.headers(exp=int(time.time()) + 600)).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.headers()).status_code, 200)

    def test_catalog_is_paginated_and_never_exposes_grading_payload(self):
        path = '/integrations/course-planner/v1/resources'
        first = self.client.get(path, headers=self.headers()).get_json()
        self.assertEqual(len(first['items']), 25)
        self.assertTrue(first['page']['has_more'])
        second = self.client.get(path, query_string={'cursor': first['page']['next_cursor']}, headers=self.headers()).get_json()
        self.assertEqual(second['items'][0]['external_id'], '26')
        detail = self.client.get(path + '/detail', query_string={'type': 'test', 'external_id': '1'}, headers=self.headers())
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json['public_metadata']['points']['value'], 10)
        self.assertNotIn(b'PRIVATE', detail.data)
        self.assertNotIn(b'PRIVATE', self.client.get(path, headers=self.headers()).data)

    def test_search_limit_and_changed_cursor_context(self):
        path = '/integrations/course-planner/v1/resources'
        result = self.client.get(path, query_string={'query': '061'}, headers=self.headers())
        self.assertEqual([x['external_id'] for x in result.json['items']], ['61'])
        self.assertEqual(self.client.get(path, query_string={'limit': 500}, headers=self.headers()).status_code, 422)
        cursor = self.client.get(path, headers=self.headers()).json['page']['next_cursor']
        self.assertEqual(self.client.get(path, query_string={'query': '061', 'cursor': cursor}, headers=self.headers()).status_code, 409)
