import json
from flask import Blueprint, jsonify, request, abort
from models import db, Answer, GradeAction
from auth import api_login_required, teacher_required, current_user_id
from attempt_lifecycle import lock_answer, finish_if_expired
from validation import validate_answer
from answer_limits import REQUEST_LIMIT, validate_answer_size
from checkers.scoring import score_step, valid_points
from guard_admission import admission_error, attempt_access_allowed

answers_bp = Blueprint('answers', __name__)


def _locked_answer(answer_id):
    answer, attempt = lock_answer(answer_id)
    if answer is None or attempt is None:
        abort(404)
    return answer, attempt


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


@answers_bp.route('/api/answers/<int:answer_id>', methods=['PUT'])
@api_login_required
def save_answer(answer_id):
    if not request.is_json:
        return jsonify({'error': 'Требуется JSON с полем value'}), 422
    raw = request.stream.read(REQUEST_LIMIT + 1)
    if len(raw) > REQUEST_LIMIT:
        return jsonify({'error': 'Ответ слишком большой', 'error_code': 'answer_too_large'}), 413
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return jsonify({'error': 'Некорректный JSON ответа'}), 422
    answer, attempt = _locked_answer(answer_id)
    if attempt.user_id != current_user_id():
        return jsonify({'error': 'Forbidden'}), 403
    if not attempt_access_allowed(attempt):
        return admission_error()
    if attempt.finished_at or finish_if_expired(attempt):
        return jsonify({'error': 'Тест уже завершён', 'error_code': 'attempt_finished'}), 422

    if not isinstance(data, dict) or 'value' not in data:
        return jsonify({'error': 'Требуется объект с полем value'}), 422
    try:
        validate_answer_size(data['value'], answer.question)
        new_value = _strip_nul_chars(data['value'])
        validate_answer(new_value, answer.question)
    except ValueError as e:
        return jsonify({'error': str(e)}), 422
    # If value changed after an intermediate check, reset check state so the
    # answer is re-evaluated on final submission.
    expected = data.get('value_revision')
    if 'value_revision' in data and (type(expected) is not int or expected < 0):
        return jsonify(error='Некорректная версия ответа'), 422
    revision = answer.value_revision
    if answer.value != new_value:
        update = db.update(Answer).where(Answer.id == answer.id, Answer.value_revision == revision)
        if expected is None:
            update = update.where(Answer.versioned_writes.is_(False))
        else:
            update = update.where(Answer.value_revision == expected)
        updated = db.session.execute(update.values(value=new_value, value_revision=revision + 1,
            versioned_writes=expected is not None, check_request_id=None, check_state='pending',
            points=None, check_comment=None)).rowcount
        if not updated:
            db.session.refresh(answer)
            if answer.value != new_value:
                return jsonify(error='Ответ изменён в другой вкладке.', error_code='answer_conflict',
                               value_revision=answer.value_revision, value=answer.value), 409
            revision = answer.value_revision
        else:
            revision += 1
    if expected is not None:
        answer.versioned_writes = True
    db.session.commit()
    return jsonify(status='saved', value_revision=revision)


@answers_bp.route('/api/answers/<int:answer_id>/check', methods=['POST'])
@api_login_required
def intermediate_check(answer_id):
    answer, attempt = _locked_answer(answer_id)
    if attempt.user_id != current_user_id():
        return jsonify({'error': 'Forbidden'}), 403
    if not attempt_access_allowed(attempt):
        return admission_error()
    if attempt.finished_at or finish_if_expired(attempt):
        return jsonify({'error': 'Тест уже завершён', 'error_code': 'attempt_finished'}), 422
    if not answer.question.allow_intermediate_check:
        return jsonify({'error': 'Промежуточная проверка недоступна'}), 422
    if answer.question.check_type == 'manual':
        return jsonify({'error': 'Промежуточная проверка недоступна для ручной проверки'}), 422

    if answer.check_state != 'pending':
        return jsonify({'error': 'Проверка уже выполняется'}), 422
    if answer.question.check_type in ('docker', 'ai', 'tests_then_ai'):
        from executor_service import submit, execution_links
        try:
            submit(answer.id, answer.value, answer.question.check_config, answer.question.body, answer.question.check_type, answer.question.max_points)
        except ValueError as error:
            db.session.rollback()
            return jsonify(error=str(error)), 422
        return jsonify(status='checking', executions=execution_links(attempt.id, attempt.user_id))
    from celery_tasks.check_answer import request_local_check, enqueue, check_single_answer
    token = request_local_check(answer)
    db.session.commit()
    enqueue(check_single_answer, answer_id, intermediate=True, request_id=token)

    return jsonify({'status': 'checking'})


@answers_bp.route('/api/answers/<int:answer_id>/recheck', methods=['POST'])
@teacher_required
def recheck_answer(answer_id):
    """Teacher-triggered re-check for asynchronous execution modes."""
    answer, attempt = _locked_answer(answer_id)
    if not attempt.finished_at:
        return jsonify({'error': 'Перепроверка доступна только для завершённых работ'}), 422
    question = answer.question
    from checkers.registry import is_async_check
    if not is_async_check(question.check_type):
        return jsonify({'error': 'Перепроверка доступна только для ai/docker/tests_then_ai вопросов'}), 422

    if answer.check_state == 'checking':
        return jsonify({'error': 'Проверка уже выполняется'}), 422
    from executor_service import submit, execution_links
    try:
        GradeAction.record(answer, current_user_id(), 'recheck')
        submit(answer.id, answer.value, question.check_config, question.body, question.check_type, question.max_points)
    except ValueError as error:
        db.session.rollback()
        return jsonify(error=str(error)), 422
    return jsonify(status='checking', executions=execution_links(attempt.id, attempt.user_id))


@answers_bp.route('/api/answers/<int:answer_id>/grade', methods=['PUT'])
@teacher_required
def grade_answer(answer_id):
    answer, attempt = _locked_answer(answer_id)
    if not attempt.finished_at:
        return jsonify({'error': 'Оценивание доступно только для завершённых работ'}), 422
    if answer.check_state == 'checking':
        return jsonify({'error': 'Дождитесь завершения автоматической проверки'}), 422
    data = request.get_json()
    points = data.get('points') if isinstance(data, dict) else None
    if not valid_points(points, answer.question.max_points, answer.question.check_config):
        step = score_step(answer.question.check_config)
        return jsonify({'error': f'Укажите число баллов от 0 до {answer.question.max_points} с шагом {step}'}), 422
    comment = data.get('comment')
    if comment is not None and not isinstance(comment, str):
        return jsonify({'error': 'Комментарий должен быть строкой'}), 422
    GradeAction.record(answer, current_user_id(), 'grade', points)
    attempt.is_checked = False
    answer.points = points
    answer.credited_check = None
    answer.check_comment = _strip_nul_chars(comment)
    answer.check_state = 'checked'
    db.session.commit()

    # Check if all answers in attempt are now checked.
    # Use _inner variant — we're already inside a Flask request context.
    from celery_tasks.check_answer import _finalize_attempt_if_done_inner
    _finalize_attempt_if_done_inner(answer.attempt_id, force_recalculate=True)

    return jsonify({'status': 'graded'})
