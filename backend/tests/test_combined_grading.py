"""Signed combined-grading contract with the paid model result stubbed."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

from tests import test_executor_integration as integration
from models import db, Answer, Attempt, Question
from execution_models import ExecutionRun
from executor_validation import validate_executor_config
import executor_transport as transport


class CombinedGradingTests(unittest.TestCase):
    patch = integration.ExecutorIntegrationTests.patch
    tearDown = integration.ExecutorIntegrationTests.tearDown
    client = integration.ExecutorIntegrationTests.client
    run_check = integration.ExecutorIntegrationTests.run_check
    signed = integration.ExecutorIntegrationTests.signed

    def setUp(self):
        integration.ExecutorIntegrationTests.setUp(self)
        with self.app.app_context():
            q = db.session.get(Question, 1)
            q.check_type = 'tests_then_ai'
            cfg = copy.deepcopy(q.check_config)
            cfg.update(private_instructions='PRIVATE INSTRUCTIONS', groups=[dict(id='basic', name='Основные')],
                rubric_criteria=[dict(title='Результат', maximum=1.5, description='PRIVATE RESULT'),
                                 dict(title='Алгоритм', maximum=1.5, description='PRIVATE ALGORITHM')])
            for test in cfg['tests']: test['group'] = 'basic'
            q.check_config = cfg
            db.session.commit()

    def diagnostic(self, run_id, compilation=False):
        snapshot = self.signed('GET', f'/api/executor/executions/{run_id}/input').json
        rows = []
        for i, t in enumerate(snapshot['task']['test_config']['tests']):
            rows.append(dict(number=i+1, test_id=hashlib.sha256(str(i).encode()).hexdigest(),
                is_public=t['is_public'], input=t['input'], expected=t['output'],
                actual=transport.inline('SECRET ACTUAL' if i else '2'), error=None,
                verdict=('compilation_error' if i == 0 else 'skipped') if compilation else ('passed' if i == 0 else 'wrong_answer')))
        if compilation: rows[0]['error'] = transport.inline("main.cpp: expected ';'")
        return dict(schema_version=1, run_id=run_id, code_id=snapshot['submission_id'],
            **{k:snapshot[k] for k in ('user_id', 'task_id', 'course_id')},
            test_mode='io', started_at=100, finished_at=200, tests=rows, total=2,
            passed=0 if compilation else 1,
            test_set_version=hashlib.sha256(transport.json_bytes([t['test_id'] for t in rows])).hexdigest())

    def save_report(self, run_id, report=None):
        return self.signed('POST', f'/api/executor/executions/{run_id}/test-report',
                           report or self.diagnostic(run_id), purpose='execution-test-report')

    def grade(self, run_id, scores=(3,2)):
        return dict(execution_id=run_id, state='done' if sum(scores)==6 else 'partially done',
                    points=sum(scores), comment='Обратная связь', criteria=[
                        dict(title=title, maximum=3, points=score, comment='Пояснение')
                        for title,score in zip(('Результат','Алгоритм'),scores)])

    def test_combined_snapshot_and_full_and_partial_grade(self):
        for scores in ((3,3),(3,2)):
            with self.subTest(scores=scores):
                run_id = (self.run_check() if scores == (3,3) else
                          self.client(1,'teacher').post('/api/answers/1/recheck').json['executions'][0]['execution_id'])
                snapshot = self.signed('GET', f'/api/executor/executions/{run_id}/input').json
                self.assertEqual(snapshot['task']['check_type'], 'tests_then_ai')
                self.assertEqual(snapshot['task']['test_config']['scoring'], 'diagnostic')
                self.assertEqual(snapshot['task']['grading_format'], 'criteria-v1')
                self.assertEqual([r['maximum'] for r in snapshot['task']['rubric_criteria']], [3,3])
                self.assertEqual(self.save_report(run_id).status_code, 200)
                self.assertEqual(self.signed('POST', f'/api/executor/executions/{run_id}/result', self.grade(run_id,scores)).status_code,200)
                with self.app.app_context():
                    self.assertEqual(db.session.get(Answer,1).points,sum(scores)*.5)
                    self.assertEqual(db.session.get(Attempt,1).total_points,sum(scores)*.5)
                view=self.client().get(f'/api/executions/{run_id}').json
                self.assertEqual(view['criteria'][1]['points'],scores[1]*.5)
                self.assertEqual(view['report']['passed'],1)
                self.assertNotIn('SECRET',str(view));self.assertNotIn('PRIVATE',str(view))

    def test_saved_evidence_recovery_and_immutable_report(self):
        run_id=self.run_check(); report=self.diagnostic(run_id)
        response=self.save_report(run_id,report)
        self.assertEqual(response.status_code,200)
        evidence=response.json['test_evidence']
        self.assertEqual(evidence['groups'][0],dict(id='basic',name='Основные',total=2,executed=2,passed=1))
        self.assertNotIn('SECRET',str(evidence))
        self.assertEqual(self.save_report(run_id,report).json,response.json)
        snapshot=self.signed('GET',f'/api/executor/executions/{run_id}/input').json
        self.assertEqual(snapshot['test_evidence'],evidence)
        report['finished_at']=201
        self.assertEqual(self.save_report(run_id,report).status_code,409)
        with self.app.app_context(): self.assertIsNone(db.session.get(Answer,1).points)
        value=self.grade(run_id)
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',value).status_code,200)
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',value).status_code,200)
        self.assertEqual(self.save_report(run_id,self.diagnostic(run_id)).status_code,200)
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',self.grade(run_id,(0,0))).status_code,409)

    def test_compilation_failure_can_still_earn_independent_credit(self):
        run_id=self.run_check()
        response=self.save_report(run_id,self.diagnostic(run_id,True))
        self.assertEqual(response.status_code,200)
        evidence=response.json['test_evidence']
        self.assertTrue(evidence['compilation_failed']);self.assertEqual(evidence['tests'],[])
        self.assertIn("expected ';'",str(evidence));self.assertNotIn('SECRET',str(evidence))
        self.assertEqual(evidence['groups'][0]['executed'],0)
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',self.grade(run_id,(0,2))).status_code,200)
        with self.app.app_context():
            self.assertEqual(db.session.get(Answer,1).points,1)
            self.assertEqual(db.session.get(Answer,1).check_state,'checked')
        self.assertIn("expected ';'",str(self.client().get(f'/api/executions/{run_id}').json))

    def test_invalid_rubric_results_and_missing_report_are_rejected(self):
        run_id=self.run_check();path=f'/api/executor/executions/{run_id}/result'
        self.assertEqual(self.signed('POST',path,self.grade(run_id)).status_code,409)
        self.save_report(run_id)
        mutations=[lambda v:v.update(points=4),lambda v:v['criteria'][0].update(maximum=4),
            lambda v:v['criteria'][0].update(title='Другой'),lambda v:v['criteria'][0].update(points=True),
            lambda v:v['criteria'].pop(),lambda v:v.update(report={}),lambda v:v.update(state='done')]
        for mutate in mutations:
            value=self.grade(run_id);mutate(value)
            self.assertEqual(self.signed('POST',path,value).status_code,422,value)
        with self.app.app_context():self.assertIsNone(db.session.get(ExecutionRun,run_id).result_hash)

    def test_report_identity_visibility_fixtures_counts_and_signature(self):
        run_id=self.run_check()
        mutations=[lambda r:r.update(code_id='wrong'), lambda r:r.update(passed=2),
            lambda r:r['tests'][1].update(is_public=True),lambda r:r['tests'][1].update(input=transport.inline('different')),
            lambda r:r.update(test_set_version='0'*64)]
        for mutate in mutations:
            report=self.diagnostic(run_id);mutate(report)
            self.assertEqual(self.save_report(run_id,report).status_code,422)
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/test-report',self.diagnostic(run_id)).status_code,401)

    def test_config_validation_and_json_roundtrip(self):
        with self.app.app_context():
            q=db.session.get(Question,1)
            question=dict(type=q.type,check_type=q.check_type,max_points=q.max_points,check_config=copy.deepcopy(q.check_config))
        validate_executor_config(question)
        for mutate in (lambda c:c['rubric_criteria'][0].update(maximum=1),lambda c:c['tests'][0].update(group='missing'),
                       lambda c:c['groups'].append(dict(id='empty',name='Empty')),lambda c:c['rubric_criteria'][0].update(maximum=.25)):
            value=copy.deepcopy(question);mutate(value['check_config'])
            with self.assertRaises(ValueError):validate_executor_config(value)
        export=self.client(1,'teacher').get('/api/tests/1').json
        self.assertEqual(export['variants'][0]['questions'][0]['check_type'],'tests_then_ai')
        response=self.client(1,'teacher').post('/api/tests',json=dict(title='Copy',variants=export['variants']))
        self.assertEqual(response.status_code,201,response.text)
        self.assertNotIn('PRIVATE',self.client().get('/api/my-attempts/1/results').text)
        attempt=self.client().get('/api/attempts/1').json
        self.assertNotIn('PRIVATE',str(attempt));self.assertNotIn('SECRET',str(attempt))


    def test_stale_result_and_recheck_outage_preserve_current_answer_and_grade(self):
        with self.app.app_context():
            db.session.get(Attempt,1).finished_at=None;db.session.commit()
        old=self.run_check(True)
        self.save_report(old)
        self.client().put('/api/answers/1',json={'value':{'code':'print(3)','lang':'python'}})
        current=self.run_check(True)
        self.signed('POST',f'/api/executor/executions/{old}/result',self.grade(old))
        with self.app.app_context():
            self.assertFalse(db.session.get(ExecutionRun,old).applied)
            self.assertEqual(db.session.get(Answer,1).latest_execution_id,current)
            db.session.get(Attempt,1).finished_at=integration.datetime.utcnow();db.session.commit()
        self.save_report(current)
        self.signed('POST',f'/api/executor/executions/{current}/result',self.grade(current))
        recheck=self.client(1,'teacher').post('/api/answers/1/recheck').json['executions'][0]['execution_id']
        self.signed('POST',f'/api/executor/executions/{recheck}/result',dict(
            execution_id=recheck,state='execution error',points=0,comment='Временно недоступно'))
        with self.app.app_context():
            self.assertEqual(db.session.get(Answer,1).points,2.5)
            self.assertEqual(db.session.get(Attempt,1).total_points,2.5)

    def test_snapshot_and_report_survive_teacher_configuration_changes(self):
        run_id=self.run_check()
        with self.app.app_context():
            q=db.session.get(Question,1)
            q.max_points=100;q.check_config={'lang':'cpp'};db.session.commit()
        self.assertEqual(self.save_report(run_id).status_code,200)
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',self.grade(run_id)).status_code,200)
        with self.app.app_context():self.assertEqual(db.session.get(Answer,1).points,2.5)

    def test_hidden_artifact_downloads_and_public_failure_excerpts(self):
        run_id=self.run_check();report=self.diagnostic(run_id)
        report['tests'][0].update(verdict='wrong_answer',actual=transport.inline('A'*1000))
        report['passed']=0
        with self.app.app_context(): hidden=transport.store(b'SECRET'*20000)
        report['tests'][1]['actual']=hidden
        response=self.save_report(run_id,report)
        self.assertEqual(response.status_code,200)
        field=response.json['test_evidence']['tests'][0]['actual']
        self.assertEqual(len(field['text']),800);self.assertTrue(field['truncated'])
        self.assertNotIn('SECRET',str(response.json))
        url=f"/api/executions/{run_id}/artifacts/{hidden['blob_id']}"
        self.assertEqual(self.client().get(url).status_code,403)
        self.assertEqual(self.client(1,'teacher').get(url).data,b'SECRET'*20000)

    def test_cpp17_example_is_importable(self):
        example=Path(__file__).resolve().parents[2]/'docs/cpp17-tests-then-ai.json'
        payload=json.loads(example.read_text())
        response=self.client(1,'teacher').post('/api/tests',json=payload)
        self.assertEqual(response.status_code,201,response.text)

    def test_actual_executor_resumes_saved_evidence_without_running_tests(self):
        backend=Path(__file__).resolve().parents[1]
        executor=backend.parent.parent/'GeekExecutor'
        if not (executor/'execution_worker.py').is_file(): self.skipTest('Sibling GeekExecutor is unavailable')
        run_id=self.run_check();self.save_report(run_id)
        snapshot=self.signed('GET',f'/api/executor/executions/{run_id}/input').json
        # A separate process avoids collisions between the two applications' models/config modules.
        script='''
import json, sys
from unittest.mock import patch
from execution_worker import perform_execution
value, grade = json.load(sys.stdin)
with patch('io_tests.IOTestExecutor', side_effect=AssertionError('Tests must not rerun')), patch('bundle_grading.generate_text', return_value=json.dumps(grade)):
    print(json.dumps(perform_execution(value, lambda *args, **kwargs: None)))
'''
        completed=subprocess.run([sys.executable,'-c',script],cwd=executor,
            input=json.dumps([snapshot,self.grade(run_id)]),text=True,capture_output=True,timeout=30)
        self.assertEqual(completed.returncode,0,completed.stderr)
        value=json.loads(completed.stdout)
        self.assertEqual(value['criteria'],self.grade(run_id)['criteria'])
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',value).status_code,200)

    def test_actual_worker_public_failure_reaches_intermediate_report_with_skipped_tests(self):
        backend=Path(__file__).resolve().parents[1]
        executor=backend.parent.parent/'GeekExecutor'
        if not (executor/'execution_worker.py').is_file(): self.skipTest('Sibling GeekExecutor is unavailable')
        with self.app.app_context():
            db.session.get(Attempt,1).finished_at=None;db.session.commit()
        run_id=self.run_check(True)
        snapshot=self.signed('GET',f'/api/executor/executions/{run_id}/input').json
        script='''
import json,sys
from unittest.mock import patch
from execution_worker import perform_execution
value,grade=json.load(sys.stdin)
reports=[]
def callback(path,purpose,report):
    reports.append(report)
    return {'test_evidence':{}}
with patch('io_tests.ExecutionContainer') as factory, patch('execution_worker.send_json',side_effect=callback), patch('execution_worker.upload_report_artifacts'), patch('bundle_grading.generate_text',return_value=json.dumps(grade)):
    factory.return_value.__enter__.return_value.run.return_value='WRONG'
    result=perform_execution(value,lambda *args,**kwargs:None)
print(json.dumps(dict(report=reports[0],result=result,calls=factory.call_count)))
'''
        completed=subprocess.run([sys.executable,'-c',script],cwd=executor,
            input=json.dumps([snapshot,self.grade(run_id,(0,0))]),text=True,capture_output=True,timeout=30)
        self.assertEqual(completed.returncode,0,completed.stderr)
        output=json.loads(completed.stdout)
        self.assertEqual(output['calls'],1)
        self.assertEqual(self.save_report(run_id,output['report']).status_code,200)
        # Already visible during the AI stage, before its final callback.
        view=self.client().get(f'/api/executions/{run_id}').json
        self.assertEqual([test['verdict'] for test in view['report']['tests']],['wrong_answer','skipped'])
        self.assertNotIn('SECRET',str(view))
        self.assertEqual(self.signed('POST',f'/api/executor/executions/{run_id}/result',output['result']).status_code,200)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Answer,1).points)
            self.assertEqual(db.session.get(Answer,1).check_state,'pending')
