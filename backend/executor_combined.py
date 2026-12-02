"""Diagnostic IO evidence and strictly weighted, snapshot-bound AI grades."""
from copy import deepcopy
import hashlib
import re

from flask import abort
from models import db
from execution_models import ExecutionRun
import executor_transport as transport

VERDICTS = {'passed', 'wrong_answer', 'skipped', 'compilation_error', 'runtime_error',
            'time_limit_exceeded', 'output_limit_exceeded', 'error'}


def accept_test_report(run_id, report, digest):
    from executor_service import validate_fields
    run = ExecutionRun.query.filter_by(id=run_id).with_for_update().first_or_404()
    if run.test_report_hash:
        if run.test_report_hash != digest: abort(409, 'Report is immutable')
        saved = run.test_report
        db.session.rollback()
        return saved
    if run.finished_at: abort(409, 'Execution has finished')
    snapshot = run.snapshot
    if snapshot['task']['check_type'] != 'tests_then_ai': abort(422)
    identities = dict(run_id=run.id, code_id=run.submission_id,
                      **{k: snapshot[k] for k in ('user_id', 'task_id', 'course_id')})
    if any(type(report.get(k)) is not type(v) or report[k] != v for k, v in identities.items()):
        abort(422, 'Report belongs to another execution')
    tests = report.get('tests')
    configured = snapshot['task']['test_config']['tests']
    if (type(report.get('schema_version')) is not int or report['schema_version'] != 1 or report.get('test_mode') != 'io'
            or not isinstance(tests, list) or len(tests) != len(configured)
            or type(report.get('total')) is not int or report['total'] != len(tests)
            or type(report.get('passed')) is not int
            or any(type(report.get(k)) is not int or report[k] <= 0 for k in ('started_at', 'finished_at'))
            or report['finished_at'] < report['started_at']):
        abort(422, 'Invalid diagnostic report')
    validate_fields(report)
    groups = {g['id']: dict(id=g['id'], name=g['name'], total=0, executed=0, passed=0)
              for g in snapshot['task']['test_config']['groups']}
    compilation = bool(tests and isinstance(tests[0], dict) and tests[0].get('verdict') == 'compilation_error')
    rows = []
    for index, (test, fixture) in enumerate(zip(tests, configured)):
        if (not isinstance(test, dict) or type(test.get('number')) is not int or test['number'] != index + 1
                or not isinstance(test.get('verdict'), str) or test['verdict'] not in VERDICTS
                or type(test.get('is_public')) is not bool or test['is_public'] != fixture['is_public']
                or not isinstance(test.get('test_id'), str) or not re.fullmatch('[a-f0-9]{64}', test['test_id'])):
            abort(422, 'Invalid diagnostic test')
        if (compilation and test['verdict'] != ('compilation_error' if index == 0 else 'skipped')
                or not compilation and test['verdict'] == 'compilation_error'):
            abort(422, 'Invalid compilation report')
        for field, source in (('input', 'input'), ('expected', 'output')):
            artifact = test.get(field)
            if (not isinstance(artifact, dict) or artifact.get('type') not in ('inline', 'blob')
                    or artifact.get('sha256') != fixture[source]['sha256']
                    or artifact.get('bytes') != fixture[source]['bytes'] or artifact.get('truncated') is not False):
                abort(422, 'Report fixtures differ from snapshot')
        for field in ('actual', 'error'):
            if test.get(field) is not None and (not isinstance(test[field], dict) or test[field].get('type') not in ('inline', 'blob')):
                abort(422, 'Invalid diagnostic artifact')
        group = groups[fixture['group']]
        group['total'] += 1
        group['executed'] += int(not compilation and test['verdict'] != 'skipped')
        group['passed'] += int(test['verdict'] == 'passed')
        rows.append(dict({k: test[k] for k in ('number', 'test_id', 'is_public', 'verdict', 'input', 'expected')},
                         **{k: test[k] for k in ('actual', 'error') if k in test}, group=fixture['group']))
    version = hashlib.sha256(transport.json_bytes([t['test_id'] for t in tests])).hexdigest()
    if report.get('test_set_version') != version or report['passed'] != sum(t['verdict'] == 'passed' for t in tests):
        abort(422, 'Invalid diagnostic counts or version')
    saved = {k: report[k] for k in ('schema_version', 'run_id', 'code_id', 'user_id', 'task_id', 'course_id',
             'started_at', 'finished_at', 'test_mode', 'test_set_version', 'total', 'passed')}
    saved.update(tests=rows, groups=list(groups.values()))
    run.test_report = saved
    run.test_report_hash = digest
    db.session.commit()
    return saved


def test_evidence(report):
    compilation = report['tests'][0]['verdict'] == 'compilation_error'
    def excerpt(field):
        if not isinstance(field, dict) or field.get('type') != 'inline': return None
        return dict(text=field['text'][:800], truncated=field['truncated'] or len(field['text']) > 800)
    rows, examples = [], 0
    if not compilation:
        for test in report['tests']:
            row = {k: test[k] for k in ('number', 'verdict', 'group')}
            if test['is_public'] and test['verdict'] not in ('passed', 'skipped') and examples < 10:
                examples += 1
                for field in ('input', 'expected', 'actual', 'error'):
                    value = excerpt(test.get(field))
                    if value is not None: row[field] = value
            rows.append(row)
    result = dict(groups=deepcopy(report['groups']), tests=rows, compilation_failed=compilation)
    if compilation: result['compilation_diagnostic'] = excerpt(report['tests'][0].get('error'))
    return result


def validate_criteria(run, value):
    if 'report' in value: abort(422, 'Diagnostic report must precede grading')
    if value['state'] == 'execution error':
        if 'criteria' in value: abort(422)
        return
    if not run.test_report: abort(409, 'Diagnostic report has not been saved')
    rows = value.get('criteria')
    rubric = run.snapshot['task']['rubric_criteria']
    if not isinstance(rows, list) or len(rows) != len(rubric): abort(422, 'Incomplete rubric')
    for row, expected in zip(rows, rubric):
        if (not isinstance(row, dict) or set(row) != {'title', 'maximum', 'points', 'comment'}
                or row.get('title') != expected['title'] or type(row.get('maximum')) is not int
                or row['maximum'] != expected['maximum'] or type(row.get('points')) is not int
                or not 0 <= row['points'] <= row['maximum'] or not isinstance(row.get('comment'), str)
                or not 1 <= len(row['comment'].strip()) <= 4000):
            abort(422, 'Rubric differs from snapshot')
    if sum(r['points'] for r in rows) != value['points']:
        abort(422, 'Invalid rubric total')
    if (value['state'] == 'done') != (value['points'] == run.snapshot['task']['points']):
        abort(422, 'Invalid grading state')
