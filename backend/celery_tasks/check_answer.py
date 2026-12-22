import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta
from uuid import uuid4
import logging
from copy import deepcopy
from celery_app import celery
from checkers.scoring import valid_points


logger = logging.getLogger(__name__)


def request_local_check(answer):
    answer.check_request_id = str(uuid4())
    answer.check_state = 'checking'
    return answer.check_request_id


def enqueue(task, *args, **kwargs):
    # Both intermediate requests and finished attempts are committed first.
    try:
        task.delay(*args, **kwargs)
    except Exception:
        logger.exception('Grading dispatch deferred for %s', task.name)


def _get_app():
    from application import app
    return app


def _strip_nul_chars(value):
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_strip_nul_chars(item) for item in value]
    if isinstance(value, dict):
        return {
            _strip_nul_chars(key) if isinstance(key, str) else key: _strip_nul_chars(item)
            for key, item in value.items()
        }
    return value


def _finalize_attempt_if_done_inner(attempt_id, force_recalculate=False):
    """Core finalization logic. Must be called within an active Flask app context.

    Uses an atomic UPDATE ... WHERE is_checked = FALSE to prevent double-finalization
    when multiple Celery workers call this simultaneously.
    """
    from models import db, Attempt, Answer
    attempt = Attempt.query.filter_by(id=attempt_id).populate_existing().with_for_update().first()
    if not attempt or not attempt.finished_at:
        return
    if attempt.is_checked and not force_recalculate:
        return
    answers = Answer.query.filter_by(attempt_id=attempt_id).all()
    # manual answers with pending state are not auto-checked — skip finalization until teacher grades them
    pending = [a for a in answers if a.check_state in ('pending', 'checking')]
    if pending:
        return
    total_points = sum(a.points or 0 for a in answers)

    if force_recalculate:
        # Forced recalculation (teacher grading): always update.
        updated = db.session.execute(
            db.update(Attempt)
            .where(Attempt.id == attempt_id)
            .values(is_checked=True, total_points=total_points)
        ).rowcount
    else:
        # Normal path: only finalize once — atomic guard prevents double WS emit.
        updated = db.session.execute(
            db.update(Attempt)
            .where(Attempt.id == attempt_id, Attempt.is_checked == False)
            .values(is_checked=True, total_points=total_points)
        ).rowcount
    db.session.commit()

    if updated == 0:
        return  # Another worker already finalized this attempt.

    from socket_events import publish_attempt_change
    publish_attempt_change(attempt)
    from realtime import socketio
    socketio.emit('attempt_checked', {
        'attempt_id': attempt_id,
        'total_points': total_points,
        'max_points': attempt.max_points,
    }, room=f'attempt_{attempt_id}')


def _finalize_attempt_if_done(attempt_id, force_recalculate=False):
    """Wrapper that creates its own app context for use from Celery tasks.

    When calling from within a Flask route (which already has an app context),
    use _finalize_attempt_if_done_inner() directly to avoid nested contexts.
    """
    with _get_app().app_context():
        _finalize_attempt_if_done_inner(attempt_id, force_recalculate)


def _complete_check(answer_id, checked_value, points, comment, error=False, request_id=None, identity=None):
    """Apply a result to its saved answer version and current attempt state."""
    from models import db
    from attempt_lifecycle import lock_answer
    from checkers.check_identity import answer_fingerprint
    from realtime import socketio

    answer, attempt = lock_answer(answer_id)
    if (not answer or not attempt or answer.check_state != 'checking'
            or answer.check_request_id != request_id
            or answer_fingerprint(answer.value) != answer_fingerprint(checked_value)):
        db.session.rollback()
        return
    answer.check_request_id = None
    finished = attempt.finished_at is not None
    comment = _strip_nul_chars(comment)
    from precheck_results import remember, credit_best, local_identity, best_enabled
    identity = identity or local_identity(answer.question)
    if not error:
        remember(answer, identity, points, comment)
    if finished:
        answer.points = 0 if error else points
        answer.check_state = 'error' if error else 'checked'
        answer.check_comment = comment
        if best_enabled(answer):
            credit_best(answer, identity)
        elif not error:
            answer.credited_check = None
    else:
        answer.points = None
        answer.check_state = 'pending'
        answer.check_comment = comment if error else None
    attempt_id = attempt.id
    payload = {
        'answer_id': answer.id,
        'question_id': answer.question_id,
        'points': answer.points if finished else None if error else points,
        'check_state': answer.check_state if finished else 'error' if error else 'intermediate',
        'check_comment': answer.check_comment if finished else comment,
        'checked_value': checked_value,
    }
    db.session.commit()
    try:
        socketio.emit('answer_checked', payload, room=f'attempt_{attempt_id}')
    finally:
        if finished:
            _finalize_attempt_if_done_inner(attempt_id)


@celery.task
def check_single_answer(answer_id, intermediate=False, request_id=None):
    with _get_app().app_context():
        from models import db
        from attempt_lifecycle import lock_answer
        from checkers.registry import get_checker, is_async_check
        from validation import validate_answer

        answer, attempt = lock_answer(answer_id)
        if not answer or not attempt:
            return
        if answer.check_state not in ('pending', 'checking'):
            return
        if request_id is not None and request_id != answer.check_request_id:
            return
        question = answer.question
        check_type = question.check_type
        if check_type == 'manual' or (not intermediate and not attempt.finished_at):
            return

        practice_check = attempt.practice_mode and not attempt.finished_at
        checked_value = deepcopy(answer.value)
        check_config = deepcopy(question.check_config or {})
        body, max_points = question.body, question.max_points
        from precheck_results import local_identity, reuse_on_finish
        identity = local_identity(question)
        if attempt.finished_at and not is_async_check(check_type) and reuse_on_finish(answer, identity):
            db.session.commit()
            _finalize_attempt_if_done_inner(attempt.id)
            return
        # Native async snapshots own their state and preserve an earlier grade.
        # A redelivered legacy queue message must not erase that grade.
        if is_async_check(check_type) and checked_value is not None:
            try:
                validate_answer(checked_value, question)
                db.session.rollback()
                from executor_service import submit
                submit(answer_id, checked_value, check_config, body, check_type, max_points,
                       reuse_completed=bool(attempt.finished_at))
                return
            except Exception as error:
                db.session.rollback()
                answer, attempt = lock_answer(answer_id)
                if not answer or not attempt or answer.value != checked_value:
                    db.session.rollback();return
                if answer.latest_execution_id:
                    db.session.rollback();return  # Durable native outbox/results remain authoritative.
                answer.check_state = 'checking'
                db.session.commit()
                _complete_check(answer_id, checked_value, None, str(error), error=True, request_id=answer.check_request_id)
                return
        request_id = answer.check_request_id or request_local_check(answer)
        answer.check_state = 'checking'
        answer.updated_at = datetime.utcnow()
        answer.points = None
        answer.check_comment = None
        db.session.commit()

        try:
            validate_answer(checked_value, question)
            if checked_value is None:
                points, comment = 0, 'Ответ не предоставлен'
            else:
                options = {'show_expected': False} if practice_check and check_type == 'exact' else {}
                points, comment = get_checker(check_type).check(checked_value, check_config, max_points, **options)
                if not valid_points(points, max_points, check_config):
                    raise ValueError('Проверяющая программа вернула недопустимый балл')
                if comment is not None and not isinstance(comment, str):
                    raise ValueError('Проверяющая программа вернула недопустимый комментарий')
        except Exception as e:
            db.session.rollback()
            _complete_check(answer_id, checked_value, None, str(e), error=True, request_id=request_id, identity=identity)
            return
        _complete_check(answer_id, checked_value, points, comment, request_id=request_id, identity=identity)


@celery.task
def check_attempt_answers(attempt_id):
    """Queue pending answers; in-flight checks finalize against finished_at."""
    with _get_app().app_context():
        from models import db, Answer, Attempt
        attempt = Attempt.query.filter_by(id=attempt_id).with_for_update().first()
        if not attempt or not attempt.finished_at:
            return
        answers = Answer.query.filter_by(attempt_id=attempt_id).with_for_update().all()
        to_check = []
        for answer in answers:
            if answer.question.check_type == 'manual' or answer.check_state != 'pending':
                continue
            answer.points = None
            answer.check_comment = None
            to_check.append((answer.id, answer.check_request_id))
        db.session.commit()
        for answer_id, token in to_check:
            enqueue(check_single_answer, answer_id, request_id=token)
        _finalize_attempt_if_done_inner(attempt_id)


@celery.task
def recover_pending_answers():
    """Replay outstanding work, including legacy rows written before request IDs."""
    from models import db, Answer, Attempt, Question
    from attempt_lifecycle import lock_answer
    with _get_app().app_context():
        native = ('manual', 'docker', 'ai', 'tests_then_ai')
        # A recent checking row may still have a worker. Completion checks the
        # token under the answer lock, so a delayed delivery cannot undo a grade.
        cutoff = datetime.utcnow() - timedelta(minutes=2)
        ids = db.session.scalars(db.select(Answer.id).join(Attempt).join(Question, Answer.question_id == Question.id)
            .where(Question.check_type != 'manual', db.or_(
                db.and_(Attempt.finished_at.is_not(None), Answer.check_state == 'pending'),
                db.and_(Answer.check_state == 'checking', Answer.updated_at < cutoff,
                        db.or_(Question.check_type.not_in(native), Answer.latest_execution_id.is_(None)))))).all()
        db.session.rollback()
        for answer_id in ids:
            answer, attempt = lock_answer(answer_id)
            if not answer or answer.check_state not in ('checking', 'pending'):
                db.session.rollback()
                continue
            if answer.check_state == 'checking' and answer.updated_at and answer.updated_at >= cutoff:
                db.session.rollback()
                continue
            intermediate = attempt.finished_at is None
            if intermediate and answer.check_state != 'checking':
                db.session.rollback()
                continue
            token = None
            if answer.question.check_type not in native:
                token = answer.check_request_id or request_local_check(answer)
            elif answer.latest_execution_id and answer.check_state == 'checking':
                db.session.rollback()
                continue
            answer.updated_at = datetime.utcnow()
            db.session.commit()
            enqueue(check_single_answer, answer_id, intermediate=intermediate, request_id=token)
        # Also repair the commit window between a final grade and its total.
        ready = db.session.scalars(db.select(Attempt.id).where(Attempt.finished_at.is_not(None),
            Attempt.is_checked.is_(False), ~Attempt.answers.any(Answer.check_state.in_(('pending', 'checking'))))).all()
        for attempt_id in ready:
            _finalize_attempt_if_done_inner(attempt_id)


@celery.task
def finish_expired_attempts():
    """Celery-beat task: auto-finish attempts where time_limit has expired."""
    with _get_app().app_context():
        from models import db, Attempt, Test
        from attempt_lifecycle import finish_if_expired
        now = datetime.utcnow()
        active_ids = (
            db.session.query(Attempt.id).join(Test)
            .filter(Attempt.finished_at.is_(None), Test.time_limit.isnot(None)).all()
        )
        for (attempt_id,) in active_ids:
            try:
                attempt = Attempt.query.filter_by(id=attempt_id).populate_existing().with_for_update().first()
                if not attempt or not finish_if_expired(attempt, now):
                    db.session.rollback()
            except Exception as e:
                db.session.rollback()
                print(f'[finish_expired] Failed to finish attempt {attempt_id}: {e}')
