"""Teacher-owned trial executions. Never creates or grades a student attempt."""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from models import db
from execution_models import ExecutionRun
from checkers.check_identity import answer_fingerprint
from checkers.registry import is_async_check, get_checker
from checkers.scoring import score_step, valid_points
import executor_service as service
import executor_transport as transport


def submit(question, value, user_id):
    run_id, submission_id = str(uuid4()), str(uuid4())
    if is_async_check(question.check_type):
        transport.key()
        snapshot = service.make_snapshot(run_id, submission_id, SimpleNamespace(id=None, value=value), question,
            SimpleNamespace(user_id=user_id, test_id=question.variant.test_id, started_at=datetime.utcnow()),
            preview_user_id=user_id)
    else:
        config = deepcopy(question.check_config or {})
        step = score_step(config)
        source = value.get('code', value.get('text', '')) if isinstance(value, dict) else ''
        snapshot = dict(execution_id=run_id, submission_id=submission_id, task_id=question.id, user_id=user_id,
            course_id=question.variant.test_id, files=[dict(name='answer.txt', artifact=transport.inline(source))] if source else [],
            answer=dict(mode='text', text=source), task=dict(name=question.title, public_text=question.body or '',
                check_type='local', points=int(question.max_points / step)),
            grading=dict(max_points=question.max_points, score_step=step, check_type=question.check_type),
            local_check=dict(type=question.check_type, config=config, value=deepcopy(value)))
    run = ExecutionRun(id=run_id, submission_id=submission_id, preview_user_id=user_id,
        fingerprint=answer_fingerprint(value), snapshot=snapshot, state='queued',
        progress=dict(phase='queued', completed=0, total=0))
    db.session.add(run)
    db.session.commit()
    service.publish_created(run_id)
    return run


def check_local_run(run_id):
    run = db.session.get(ExecutionRun, run_id)
    if not run or run.finished_at or not run.preview_user_id:
        return
    snapshot = run.snapshot
    check = snapshot['local_check']
    try:
        points, comment = get_checker(check['type']).check(check['value'], check['config'], snapshot['grading']['max_points'])
        if not valid_points(points, snapshot['grading']['max_points'], check['config']):
            raise ValueError('Проверяющая программа вернула недопустимый балл')
        if comment is not None and not isinstance(comment, str):
            raise ValueError('Проверяющая программа вернула недопустимый комментарий')
        result = dict(execution_id=run.id, state='done' if points == snapshot['grading']['max_points'] else 'partially done',
            points=round(points / snapshot['grading']['score_step']), comment=(comment or '').replace('\0', ''))
    except Exception as error:
        result = dict(execution_id=run.id, state='execution error', points=0, comment=str(error).replace('\0', '')[:1000])
    import hashlib
    service.accept_result(run.id, result, hashlib.sha256(transport.json_bytes(result)).hexdigest())
