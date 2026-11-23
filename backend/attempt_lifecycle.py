from time_utils import utc_iso
from datetime import datetime, timedelta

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
    if attempt.test.time_limit is not None and attempt.started_at is not None:
        return attempt.started_at + timedelta(minutes=attempt.test.time_limit)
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
    return True


def publish_attempt_finished(attempt_id, finished_at):
    from socket_events import publish_attempt_change
    publish_attempt_change(db.session.get(Attempt, attempt_id))
    from manage import socketio
    socketio.emit('attempt_finished', {'attempt_id': attempt_id, 'finished_at': utc_iso(finished_at)},
                  room=f'attempt_{attempt_id}')
    # Freeze async questions before returning from Finish. No network execution happens here.
    from executor_service import submit
    for answer in Answer.query.filter_by(attempt_id=attempt_id).all():
        if answer.question.check_type not in ('docker', 'ai') or answer.value is None or answer.check_state not in ('pending', 'checking'): continue
        try:
            submit(answer.id, answer.value, answer.question.check_config, answer.question.body, answer.question.check_type, answer.question.max_points)
        except (ValueError, KeyError, TypeError):
            db.session.rollback()  # The ordinary checker task records the diagnostic.
    from celery_tasks.check_answer import check_attempt_answers
    check_attempt_answers.delay(attempt_id)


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
