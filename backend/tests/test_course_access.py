import hashlib
import hmac
import json
from unittest import TestCase
from unittest.mock import patch

from course_access import confirm, CourseAccessUnavailable, PATH


class CourseAccessTransportTest(TestCase):
    def test_only_a_signed_positive_acknowledgement_admits_the_learner(self):
        key = 'test-credential-' * 3
        with (patch('config.GEEKEXAM_COURSE_ACCESS_SECRET', key), patch('config.GEEKCLASS_HOST', 'https://cp.example/'),
              patch('course_access.time.time', return_value=1787654321), patch('course_access.requests.post') as post):
            post.return_value.status_code = 200
            post.return_value.json.return_value = {'confirmed': ['handle'], 'stale': []}
            confirm('handle', 7)
            args, kwargs = post.call_args
            self.assertEqual(args, ('https://cp.example' + PATH,))
            self.assertEqual(json.loads(kwargs['data'])['active'], [{'id': 'handle', 'user_id': 7}])
            self.assertFalse(kwargs['allow_redirects'])
            signed = f'POST\n{PATH}\n1787654321\n'.encode() + kwargs['data']
            self.assertEqual(kwargs['headers']['X-Exam-Signature'], hmac.new(key.encode(), signed, hashlib.sha256).hexdigest())
            for status, data in [(503, {}), (302, {}), (200, []), (200, {'confirmed': [], 'stale': []})]:
                post.return_value.status_code = status
                post.return_value.json.return_value = data
                with self.assertRaises(CourseAccessUnavailable):
                    confirm('handle', 7)

    def test_missing_credential_does_not_send_any_request(self):
        with patch('config.GEEKEXAM_COURSE_ACCESS_SECRET', ''), patch('course_access.requests.post') as post:
            with self.assertRaises(CourseAccessUnavailable):
                confirm('handle', 7)
            post.assert_not_called()
