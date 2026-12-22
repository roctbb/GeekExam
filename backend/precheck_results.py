"""Bounded, durable precheck results. Call while holding the answer/attempt lock."""
from copy import deepcopy
from checkers.check_identity import answer_fingerprint


def local_identity(question):
    return answer_fingerprint(dict(type=question.type, check_type=question.check_type,
        body=question.body, config=question.check_config, maximum=question.max_points))


def allows_intermediate_check(attempt, question):
    return question.check_type != 'manual' and (attempt.practice_mode or question.allow_intermediate_check)


def best_enabled(answer):
    from models import GradeAction
    return bool(allows_intermediate_check(answer.attempt, answer.question) and
                not (answer.attempt.finished_at and GradeAction.query.filter_by(answer_id=answer.id).first()))


def snapshot_identity(snapshot):
    task = dict(snapshot['task'])
    task.pop('language', None)  # Allowed solution languages share one grading policy.
    grading = {k: snapshot['grading'][k] for k in ('max_points', 'score_step', 'check_type')}
    return answer_fingerprint(dict(task=task, grading=grading))


def input_identity(snapshot):
    return answer_fingerprint({k: snapshot.get(k) for k in ('language', 'files', 'answer', 'repository')})


def remember(answer, identity, points, comment, *, state='checked', execution_id=None, snapshot=None):
    if not allows_intermediate_check(answer.attempt, answer.question):
        return
    result = dict(identity=identity, fingerprint=answer_fingerprint(answer.value),
        policy=(snapshot or {}).get('grading', {}).get('policy', identity),
        value=deepcopy(answer.value), points=points, comment=comment, state=state,
        execution_id=execution_id, input_identity=input_identity(snapshot) if snapshot else None)
    answer.precheck_last = result
    best = answer.precheck_best
    # Prefer the latest equally good result, including its matching diagnostics.
    if not best or best['identity'] != identity or points >= best['points']:
        answer.precheck_best = deepcopy(result)


def credit_best(answer, identity):
    best = answer.precheck_best
    if not allows_intermediate_check(answer.attempt, answer.question) or not best or best['identity'] != identity:
        return False
    answer.points, answer.check_comment, answer.check_state = best['points'], best['comment'], best['state']
    answer.credited_check = deepcopy(best)
    answer.check_request_id = None
    return True


def reuse_on_finish(answer, identity, snapshot=None):
    """Only reuse a completed current submission; in-flight work keeps its token."""
    last = answer.precheck_last
    if (not best_enabled(answer) or answer.check_state == 'checking' or not last or last['identity'] != identity
            or last['fingerprint'] != answer_fingerprint(answer.value)):
        return False
    if snapshot and (snapshot.get('repository') or last.get('input_identity') != input_identity(snapshot)):
        return False
    return credit_best(answer, identity)


def credit_empty(answer):
    best = answer.precheck_best
    if (answer.value is None and best and best_enabled(answer)
            and best.get('policy') == local_identity(answer.question)):
        return credit_best(answer, best['identity'])
    return False


def credited_value(answer):
    credited = getattr(answer, 'credited_check', None)
    return credited['value'] if credited else answer.value


def execution_id(answer):
    credited = answer.credited_check if answer.check_state != 'checking' else None
    return credited.get('execution_id') if credited and credited.get('execution_id') else answer.latest_execution_id


def restore_native_history(answer, snapshot):
    """Adopt already persisted pre-upgrade reports without re-executing solutions."""
    if answer.precheck_last or not best_enabled(answer):
        return
    from execution_models import ExecutionRun
    from executor_service import public_comment
    from checkers.scoring import round_points
    identity = snapshot_identity(snapshot)
    for run in ExecutionRun.query.filter_by(answer_id=answer.id, applied=True).filter(
            ExecutionRun.finished_at.is_not(None)).order_by(ExecutionRun.created_at, ExecutionRun.id):
        result = run.result or {}
        if (result.get('state') not in ('done', 'partially done') or 'points' not in result
                or snapshot_identity(run.snapshot) != identity):
            continue
        grading, maximum = run.snapshot['grading'], run.snapshot['task']['points']
        compilation = run.snapshot['task']['check_type'] == 'tests' and any(
            t.get('verdict') == 'compilation_error' for t in result.get('report', {}).get('tests', []))
        points = 0 if compilation else round_points(grading['max_points'] * result['points'] / maximum if maximum else 0, grading)
        record = dict(identity=identity, policy=local_identity(answer.question), fingerprint=run.fingerprint,
            value=deepcopy(answer.value) if run.fingerprint == answer_fingerprint(answer.value) else None,
            points=points, comment=public_comment(result, run.snapshot), state='error' if compilation else 'checked',
            execution_id=run.id, input_identity=input_identity(run.snapshot))
        answer.precheck_last = record
        if not answer.precheck_best or points >= answer.precheck_best['points']:
            answer.precheck_best = deepcopy(record)
