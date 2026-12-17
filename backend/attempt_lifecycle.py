from time_utils import utc_iso
from datetime import datetime, timedelta

from sqlalchemy.orm import joinedload, undefer
from models import db, Answer, Attempt
from presence_service import finish_monitoring


def restriction_ids(attempt_ids):
    from presence_models import AttemptPresence
    return db.session.scalars(db.select(AttemptPresence.restriction_id).where(
        AttemptPresence.attempt_id.in_(attempt_ids), AttemptPresence.restriction_id.is_not(None))).all()


def release_restrictions(handles):
    import course_access
    from guard_client import sync_restrictions
    sync_restrictions(release=handles)
    course_access.release(handles)


def attempt_deadline(attempt):
    if attempt.paused_at:
        return None
    if attempt.test.time_limit is not None and attempt.started_at is not None:
        return attempt.started_at + timedelta(minutes=attempt.test.time_limit, seconds=attempt.paused_seconds or 0)
    return None


def lock_answer(answer_id):
    """Lock the parent before the answer, consistently with finishing/grading."""
    answer = db.session.get(Answer, answer_id)
    if answer is None:
        return None, None
    attempt = Attempt.query.filter_by(id=answer.attempt_id).populate_existing().with_for_update().first()
    answer = Answer.query.filter_by(id=answer_id).populate_existing().with_for_update().first()
    return answer, attempt


def mark_locked_attempt_finished(attempt, now=None):
    """Caller holds the attempt lock and commits the change."""
    if attempt.finished_at is not None:
        return False
    now = now or datetime.utcnow()
    deadline = attempt_deadline(attempt)
    attempt.finished_at = min(now, deadline) if deadline else now
    attempt.is_checked = False
    attempt.total_points = None
    finish_monitoring(attempt)
    from executor_service import submit
    from uuid import uuid4
    # The submission, its immutable task and the grading intent commit together.
    pending = db.select(Answer).options(
        joinedload(Answer.question), undefer(Answer.precheck_best), undefer(Answer.precheck_last)
    ).where(Answer.attempt_id == attempt.id, Answer.check_state.in_(('pending', 'checking'))).order_by(Answer.id)
    for answer in db.session.scalars(pending).all():
        q = answer.question
        from precheck_results import credit_empty
        if credit_empty(answer):
            continue
        if q.check_type in ('docker', 'ai', 'tests_then_ai') and answer.value is not None:
            try:
                with db.session.begin_nested():
                    submit(answer.id, answer.value, q.check_config, q.body, q.check_type, q.max_points,
                           commit=False, reuse_completed=True)
            except (ValueError, KeyError, TypeError):
                # The worker records a diagnostic for malformed legacy submissions.
                continue
        elif q.check_type != 'manual' and not answer.check_request_id:
            from precheck_results import local_identity, reuse_on_finish
            if answer.precheck_last and reuse_on_finish(answer, local_identity(q)):
                continue
            answer.check_request_id = str(uuid4())
    return True


def publish_attempt_finished(attempt_id, finished_at):
    from socket_events import publish_attempt_change
    publish_attempt_change(db.session.get(Attempt, attempt_id))
    from realtime import socketio
    try:
        socketio.emit('attempt_finished', {'attempt_id': attempt_id, 'finished_at': utc_iso(finished_at)},
                      room=f'attempt_{attempt_id}')
    except Exception:
        from flask import current_app
        current_app.logger.warning('Attempt finish notification deferred for %s', attempt_id)
    from executor_service import publish_created
    for run_id in db.session.scalars(db.select(Answer.latest_execution_id).where(
            Answer.attempt_id == attempt_id, Answer.latest_execution_id.is_not(None), Answer.check_state == 'checking')):
        publish_created(run_id)
    from celery_tasks.check_answer import check_attempt_answers, enqueue
    enqueue(check_attempt_answers, attempt_id)


def finish_locked_attempt(attempt, now=None):
    """Caller holds the attempt lock. Commit before publishing the Celery task."""
    if not mark_locked_attempt_finished(attempt, now):
        return False
    attempt_id, finished_at = attempt.id, attempt.finished_at
    handles = restriction_ids([attempt_id])
    db.session.commit()
    release_restrictions(handles)
    publish_attempt_finished(attempt_id, finished_at)
    return True


def finish_if_expired(attempt, now=None):
    now = now or datetime.utcnow()
    deadline = attempt_deadline(attempt)
    if attempt.finished_at is None and deadline is not None and now >= deadline:
        return finish_locked_attempt(attempt, now)
    return False
