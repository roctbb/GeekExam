"""Submission uses the best eligible check and never repeats unchanged work."""
import copy
from datetime import datetime
import unittest
from unittest.mock import patch

from models import db, Answer, Attempt, Question
from execution_models import ExecutionRun
from celery_tasks.check_answer import check_single_answer, check_attempt_answers, recover_pending_answers
from tests import test_executor_integration as integration
from tests import test_combined_grading as combined
import executor_transport as transport


class PrecheckResultsTests(unittest.TestCase):
    setUp = integration.ExecutorIntegrationTests.setUp
    tearDown = integration.ExecutorIntegrationTests.tearDown
    patch = integration.ExecutorIntegrationTests.patch
    client = integration.ExecutorIntegrationTests.client
    run_check = integration.ExecutorIntegrationTests.run_check
    signed = integration.ExecutorIntegrationTests.signed
    result = integration.ExecutorIntegrationTests.result

    def setUp(self):
        integration.ExecutorIntegrationTests.setUp(self)
        with self.app.app_context():
            db.session.get(Attempt, 1).finished_at = None
            db.session.commit()

    def save(self, code):
        self.assertEqual(self.client().put('/api/answers/1', json={'value': {'code': code, 'lang': 'python'}}).status_code, 200)

    def complete(self, run_id, points):
        response = self.signed('POST', f'/api/executor/executions/{run_id}/result', self.result(run_id, points))
        self.assertEqual(response.status_code, 200, response.text)

    def finish(self):
        self.assertEqual(self.client().post('/api/attempts/1/finish').status_code, 200)
        check_attempt_answers.run(1)

    def assert_grade(self, points, run_id=None, code=None):
        data = self.client().get('/api/my-attempts/1/results').json
        self.assertTrue(data['is_checked'])
        self.assertEqual(data['total_points'], points)
        self.assertEqual(data['answers'][0]['points'], points)
        if run_id:
            self.assertEqual(data['executions'][0]['execution_id'], run_id)
            self.assertEqual(self.client().get('/api/answers/1/execution').json['execution_id'], run_id)
        if code:
            self.assertEqual(data['answers'][0]['value']['code'], code)
        self.assertNotIn('SECRET', str(data))

    def test_best_attempt_is_credited_and_unchanged_last_attempt_is_not_repeated(self):
        first = self.run_check(True); self.complete(first, 2)
        self.save('print(3)')
        last = self.run_check(True); self.complete(last, 1)
        self.queued.reset_mock()
        self.finish()
        self.queued.assert_not_called()
        self.assert_grade(3, first, 'print(2)')
        with self.app.app_context():
            self.assertEqual(ExecutionRun.query.count(), 2)
            self.assertEqual(db.session.get(Answer, 1).value['code'], 'print(3)')

    def test_practice_execution_preserves_best_without_question_permission(self):
        with self.app.app_context():
            db.session.get(Question, 1).allow_intermediate_check = False
            db.session.get(Attempt, 1).practice_mode = True
            db.session.commit()
        first = self.client().post('/api/answers/1/check').json['executions'][0]['execution_id']
        self.complete(first, 2)
        self.save('print(0)')
        last = self.client().post('/api/answers/1/check').json['executions'][0]['execution_id']
        self.complete(last, 0)
        data = self.client().get('/api/attempts/1').json
        self.assertEqual(data['answers'][0]['points'], 0)
        self.assertNotIn('SECRET', str(data))
        self.queued.reset_mock()
        self.finish()
        self.queued.assert_not_called()
        self.assert_grade(3, first, 'print(2)')

    def test_changed_code_is_checked_and_can_improve_the_best(self):
        first = self.run_check(True); self.complete(first, 1)
        self.save('print(4)'); self.finish()
        with self.app.app_context(): last = db.session.get(Answer, 1).latest_execution_id
        self.assertNotEqual(first, last)
        self.complete(last, 2)
        self.assert_grade(3, last, 'print(4)')

    def test_changed_code_with_lower_result_keeps_previous_fractional_grade(self):
        first = self.run_check(True); self.complete(first, 1)
        self.save('print(0)'); self.finish()
        with self.app.app_context(): last = db.session.get(Answer, 1).latest_execution_id
        self.complete(last, 0)
        self.assert_grade(1.5, first, 'print(2)')
        self.complete(last, 0)  # Identical redelivery cannot change the credited result.
        recover_pending_answers.run()
        self.assert_grade(1.5, first)

    def test_finish_while_precheck_runs_waits_for_the_same_execution(self):
        first = self.run_check(True); self.complete(first, 1)
        self.save('print(0)'); last = self.run_check(True)
        self.queued.reset_mock(); self.finish()
        self.queued.assert_called_once_with(last)  # Outbox replay, not a new execution.
        with self.app.app_context(): self.assertEqual(ExecutionRun.query.count(), 2)
        self.complete(last, 0)
        self.assert_grade(1.5, first)

    def test_checker_outage_does_not_replace_best_grade_or_become_a_reusable_zero(self):
        first = self.run_check(True); self.complete(first, 1)
        self.save('print(0)'); last = self.run_check(True)
        outage = dict(execution_id=last, state='execution error', points=0, comment='Temporary outage')
        self.assertEqual(self.signed('POST', f'/api/executor/executions/{last}/result', outage).status_code, 200)
        self.finish()
        with self.app.app_context(): final = db.session.get(Answer, 1).latest_execution_id
        self.assertNotEqual(last, final)
        outage['execution_id'] = final
        self.assertEqual(self.signed('POST', f'/api/executor/executions/{final}/result', outage).status_code, 200)
        self.assert_grade(1.5, first)

    def test_successful_teacher_recheck_and_manual_grade_override_best(self):
        first = self.run_check(True); self.complete(first, 2); self.finish()
        response = self.client(1, 'teacher').post('/api/answers/1/recheck')
        self.assertEqual(response.status_code, 200)
        last = response.json['executions'][0]['execution_id']
        self.complete(last, 1)
        self.assert_grade(1.5, last)
        self.assertEqual(self.client(1, 'teacher').put('/api/answers/1/grade', json={'points': 0.5}).status_code, 200)
        self.complete(last, 1)
        self.assert_grade(0.5, last)

    def test_changed_grading_policy_invalidates_cached_results(self):
        first = self.run_check(True); self.complete(first, 2)
        with self.app.app_context():
            question = db.session.get(Question, 1)
            config = copy.deepcopy(question.check_config); config['tests'][0]['expected'] = 'updated'
            question.check_config = config; db.session.commit()
        self.finish()
        with self.app.app_context(): last = db.session.get(Answer, 1).latest_execution_id
        self.assertNotEqual(first, last)
        self.complete(last, 0)
        self.assert_grade(0, last)

    def test_pre_upgrade_native_results_can_be_reused_from_saved_reports(self):
        first = self.run_check(True); self.complete(first, 2)
        self.save('print(0)'); last = self.run_check(True); self.complete(last, 0)
        with self.app.app_context():
            answer = db.session.get(Answer, 1)
            answer.precheck_best = answer.precheck_last = None
            db.session.commit()
        self.queued.reset_mock(); self.finish()
        self.queued.assert_not_called()
        self.assert_grade(3, first)

    def test_stale_result_is_never_promoted_to_best(self):
        stale = self.run_check(True)
        self.save('print(0)'); current = self.run_check(True)
        self.complete(stale, 2); self.complete(current, 0); self.finish()
        self.assert_grade(0, current)

    def test_clearing_draft_keeps_the_earlier_best_checked_solution(self):
        first = self.run_check(True); self.complete(first, 1)
        self.assertEqual(self.client().put('/api/answers/1', json={'value': None}).status_code, 200)
        self.finish()
        self.assert_grade(1.5, first, 'print(2)')

    def test_compilation_failure_is_reused_and_preserves_a_better_solution(self):
        first = self.run_check(True); self.complete(first, 1)
        self.save('broken')
        last = self.run_check(True); value = self.result(last, 0)
        value['report']['tests'][0].update(verdict='compilation_error', error=transport.inline('Syntax error'))
        value['report']['tests'][1].update(verdict='skipped', actual=None)
        self.assertEqual(self.signed('POST', f'/api/executor/executions/{last}/result', value).status_code, 200)
        self.queued.reset_mock(); self.finish(); self.queued.assert_not_called()
        self.assert_grade(1.5, first)

    def local_question(self):
        with self.app.app_context():
            q = db.session.get(Question, 1); q.type = 'text_input'; q.check_type = 'exact'
            q.check_config = {'answer': 'yes', 'score_step': 0.5}
            db.session.get(Answer, 1).value = {'text': 'yes'}
            db.session.commit()

    def test_local_prechecks_persist_across_reload_and_are_not_repeated(self):
        self.local_question()
        check_single_answer.run(1, intermediate=True)
        self.assertEqual(self.client().put('/api/answers/1', json={'value': {'text': 'no'}}).status_code, 200)
        check_single_answer.run(1, intermediate=True)
        with patch('checkers.check_types.exact.ExactChecker.check') as checker:
            self.finish(); check_single_answer.run(1)
            checker.assert_not_called()
        self.assert_grade(3)
        self.assertEqual(self.client().get('/api/my-attempts/1/results').json['answers'][0]['value'], {'text': 'yes'})

    def test_local_changed_answer_is_checked_and_best_fractional_score_wins(self):
        self.local_question()
        with patch('checkers.check_types.exact.ExactChecker.check', return_value=(2.5, 'Partial')):
            check_single_answer.run(1, intermediate=True)
        self.assertEqual(self.client().put('/api/answers/1', json={'value': {'text': 'no'}}).status_code, 200)
        self.finish(); check_single_answer.run(1)
        self.assert_grade(2.5)

    def test_without_prechecks_the_final_check_is_still_required(self):
        self.local_question()
        with patch('checkers.check_types.exact.ExactChecker.check', return_value=(3, 'Correct')) as checker:
            self.finish(); check_single_answer.run(1)
            checker.assert_called_once()
        self.assert_grade(3)

    def test_questions_without_precheck_permission_keep_latest_answer_policy(self):
        self.local_question()
        with self.app.app_context():
            db.session.get(Question, 1).allow_intermediate_check = False; db.session.commit()
        check_single_answer.run(1, intermediate=True)
        self.assertEqual(self.client().put('/api/answers/1', json={'value': {'text': 'no'}}).status_code, 200)
        self.finish(); check_single_answer.run(1)
        self.assert_grade(0)

    def test_ai_and_combined_grades_reuse_best_fractional_score_and_its_criteria(self):
        for check_type in ('ai', 'tests_then_ai'):
            with self.subTest(check_type=check_type):
                with self.app.app_context():
                    q = db.session.get(Question, 1); q.check_type = check_type
                    cfg = copy.deepcopy(q.check_config)
                    cfg.update(prompt='PRIVATE RUBRIC', groups=[{'id': 'basic', 'name': 'Основные'}],
                        rubric_criteria=[{'title': 'Результат', 'maximum': 1.5, 'description': 'PRIVATE RESULT'},
                            {'title': 'Алгоритм', 'maximum': 1.5, 'description': 'PRIVATE ALGORITHM'}])
                    for row in cfg['tests']: row['group'] = 'basic'
                    q.check_config = cfg
                    a = db.session.get(Answer, 1); a.check_state = 'pending'
                    a.precheck_last = a.precheck_best = a.credited_check = None
                    attempt = db.session.get(Attempt, 1); attempt.finished_at = None; attempt.is_checked = False
                    db.session.commit()
                self.save('print(2)')
                first = self.run_check(True)
                self.save_ai_grade(first, check_type, (3, 2))
                self.save('print(0)'); last = self.run_check(True)
                self.save_ai_grade(last, check_type, (0, 0))
                self.queued.reset_mock(); self.finish(); self.queued.assert_not_called()
                self.assert_grade(2.5, first, 'print(2)')
                report = self.client().get('/api/answers/1/execution').json
                self.assertNotIn('PRIVATE', str(report))
                if check_type == 'tests_then_ai':
                    self.assertEqual([r['points'] for r in report['criteria']], [1.5, 1])

    def save_ai_grade(self, run_id, check_type, scores):
        if check_type == 'tests_then_ai':
            report = combined.CombinedGradingTests.diagnostic(self, run_id)
            self.assertEqual(self.signed('POST', f'/api/executor/executions/{run_id}/test-report', report,
                purpose='execution-test-report').status_code, 200)
            grade = combined.CombinedGradingTests.grade(self, run_id, scores)
        else:
            grade = dict(execution_id=run_id, state='partially done', points=sum(scores), comment='Обратная связь')
        self.assertEqual(self.signed('POST', f'/api/executor/executions/{run_id}/result', grade).status_code, 200)

    def test_teacher_batch_recheck_of_local_answer_does_not_restore_an_old_best(self):
        self.local_question(); check_single_answer.run(1, intermediate=True)
        self.assertEqual(self.client().put('/api/answers/1', json={'value': {'text': 'no'}}).status_code, 200)
        check_single_answer.run(1, intermediate=True); self.finish(); self.assert_grade(3)
        self.assertEqual(self.client(1, 'teacher').post('/api/attempts/1/recheck').status_code, 200)
        with patch('checkers.check_types.exact.ExactChecker.check', return_value=(0.5, 'Teacher recheck')) as checker:
            check_single_answer.run(1); checker.assert_called_once()
        self.assert_grade(0.5)
