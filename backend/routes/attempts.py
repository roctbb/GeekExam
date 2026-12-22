from time_utils import utc_iso
import hashlib
import json
import random
import re
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, undefer
from math import isclose
from execution_models import ExecutionTaskFile

from auth import api_login_required, teacher_required, current_user_id, current_role
from models import db, Test, Attempt, Answer, Variant, GradeAction, User, Question, SUBMISSION_KEYS
from checkers.check_types.exact import normalize_text
from attempt_lifecycle import release_restrictions, finish_locked_attempt, restriction_ids
from presence_models import PresenceConfig
from precheck_results import allows_intermediate_check, credited_value
import guard_admission as guard
import screen_recording as screen
from recording_models import ScreenSession
from dataclasses import asdict
from attempt_pauses import timing

attempts_bp = Blueprint('attempts', __name__)
attempts_bp.before_app_request(guard.verify_request_proof)


@attempts_bp.after_app_request
def report_dependency_times(response):
    if getattr(g, 'guard_cache_hit', False):
        response.headers.add('Server-Timing', 'guard_cache;desc="hit";dur=0')
    for name in ('guard_start', 'guard_consume', 'course_confirm_ms'):
        duration = getattr(g, name, None)
        if duration is not None:
            response.headers.add('Server-Timing', f'{name};dur={duration}')
    if request.method == 'GET' and response.status_code == 200 and response.is_json and len(response.get_data()) > 2048:
        import hashlib
        etag = hashlib.sha256(response.get_data()).hexdigest()
        response.set_etag(etag)
        if request.if_none_match.contains(etag):
            response.status_code = 304
            response.set_data(b'')
    return response


def _topic_from_question(question):
    ui_config = question.ui_config or {}
    return ui_config.get('topic') or question.title or 'Без темы'


def _topic_from_field(question, field):
    ui_config = question.ui_config or {}
    field_topics = ui_config.get('field_topics') or {}
    name = field.get('name')
    return field.get('topic') or field_topics.get(name) or _topic_from_question(question)


def _topic_from_index(question, key, index):
    ui_config = question.ui_config or {}
    topics = ui_config.get(key) or []
    if isinstance(topics, list) and index < len(topics):
        return topics[index] or _topic_from_question(question)
    if isinstance(topics, dict):
        return topics.get(str(index)) or topics.get(index) or _topic_from_question(question)
    return _topic_from_question(question)


def _topic_from_choice_item(question, index):
    ui_config = question.ui_config or {}
    items = ui_config.get('items') or []
    if index < len(items) and isinstance(items[index], dict):
        return items[index].get('topic') or _topic_from_index(question, 'item_topics', index)
    return _topic_from_index(question, 'item_topics', index)


def _add_topic_stat(stats, topic, points, max_points, correct=None):
    topic = topic or 'Без темы'
    row = stats.setdefault(topic, {'topic': topic, 'points': 0, 'max_points': 0, 'correct': 0, 'total': 0})
    row['points'] += points
    row['max_points'] += max_points
    if correct is not None:
        row['correct'] += 1 if correct else 0
        row['total'] += 1


def _topic_summary(attempt, answers=None):
    if answers is None:
        answers = attempt.answers
    answers_by_question = {answer.question_id: answer for answer in answers}
    stats = {}

    for question in attempt.variant.questions:
        answer = answers_by_question.get(question.id)
        if not answer or answer.check_state != 'checked' or answer.points is None:
            continue

        value = credited_value(answer)
        value = value if isinstance(value, dict) else {}
        check_config = (question.check_config or {}) if question.check_type == 'exact' else {}

        items = []
        if question.check_type == 'exact' and question.type == 'multi_input' and isinstance(check_config.get('answers'), dict):
            correct = check_config['answers']
            fields = (question.ui_config or {}).get('fields') or []
            fields_by_name = {field.get('name'): field for field in fields if isinstance(field, dict)}
            for key, expected in correct.items():
                field = fields_by_name.get(key, {'name': key})
                got = normalize_text(value.get(key, ''), check_config)
                exp = normalize_text(expected, check_config)
                is_correct = got == exp
                items.append((_topic_from_field(question, field), is_correct))

        if question.check_type == 'exact' and question.type == 'true_false_table' and isinstance(check_config.get('correct'), list):
            correct = check_config['correct']
            given = value.get('answers') or []
            for index, expected in enumerate(correct):
                is_correct = index < len(given) and given[index] == expected
                items.append((_topic_from_index(question, 'statement_topics', index), is_correct))

        if question.check_type == 'exact' and question.type == 'choice_table' and isinstance(check_config.get('correct'), list):
            correct = check_config['correct']
            given = value.get('answers') or []
            for index, expected in enumerate(correct):
                is_correct = index < len(given) and given[index] == expected
                items.append((_topic_from_choice_item(question, index), is_correct))

        # Only split a recorded grade when the field-level allocation is exact.
        # All-or-nothing grading, rounding and teacher overrides cannot be
        # reliably attributed to individual fields; report those at question level.
        if items and check_config.get('partial_scoring', True):
            item_max = question.max_points / len(items)
            if isclose(item_max * sum(correct for _, correct in items), answer.points, abs_tol=1e-9):
                for topic, correct in items:
                    _add_topic_stat(stats, topic, item_max if correct else 0, item_max, correct)
                continue

        # Use the recorded grade for single answers, including teacher overrides.
        # Re-comparing with the reference here would undo manual grading in the summary.
        points = answer.points or 0
        _add_topic_stat(stats, _topic_from_question(question), points, question.max_points, points >= question.max_points)

    summary = []
    for row in stats.values():
        percent = (row['points'] / row['max_points'] * 100) if row['max_points'] else 0
        summary.append({
            'topic': row['topic'],
            'points': round(row['points'], 2),
            'max_points': round(row['max_points'], 2),
            'percent': round(percent),
            'correct': row['correct'],
            'total': row['total'],
        })
    # Compare numbers within topic names numerically: «Тема 2» before «Тема 10».
    summary.sort(key=lambda item: [
        int(part) if index % 2 else part.casefold()
        for index, part in enumerate(re.split(r'(\d+)', str(item['topic'])))
    ])
    return summary


def _attempt_timing(attempt, time_limit):
    return timing(attempt, time_limit)


def _answer_feedback(attempt, answer):
    state = answer.check_state
    if not attempt.finished_at and state == 'pending':
        if answer.check_comment:
            state = 'error'
        elif attempt.practice_mode and answer.precheck_last:
            # Recover a missed socket event without grading the open attempt.
            from checkers.check_identity import answer_fingerprint
            last = answer.precheck_last
            if (last['fingerprint'] == answer_fingerprint(answer.value)
                    and last['execution_id'] == answer.latest_execution_id):
                return dict(points=last['points'], check_comment=last['comment'],
                            check_state='error' if last['state'] == 'error' else 'intermediate')
    return dict(points=answer.points, check_state=state, check_comment=answer.check_comment)


def _attempt_detail(attempt, include_check_config=False):
    from executor_service import execution_links
    questions = []
    variant_questions = attempt.variant.questions
    references = {}
    # Keep one identity per answer. Load the credited submission in the same
    # query, including on active attempts where it can identify a previous run.
    if db.inspect(attempt, raiseerr=False) is not None:
        files = ExecutionTaskFile.at_start(attempt).filter(
            ExecutionTaskFile.question_id.in_([q.id for q in variant_questions]))
        if current_role() not in ('teacher', 'admin'):
            files = files.filter_by(is_public=True)
        materials = {row[0] for row in files.with_entities(ExecutionTaskFile.question_id).distinct()}
        columns = [undefer(Answer.credited_check)]
        if attempt.practice_mode and not attempt.finished_at:
            columns.append(undefer(Answer.precheck_last))
        answers = db.session.scalars(db.select(Answer).options(*columns)
                                     .where(Answer.attempt_id == attempt.id).order_by(Answer.id)).all()
        if include_check_config or any(a.check_state == 'checked' for a in answers):
            db.session.scalars(db.select(Question).options(undefer(Question.check_config)).where(
                Question.variant_id == attempt.variant_id, Question.check_type == 'exact')).all()
        # The teacher's expected-answer panel can also show a manual or AI
        # reference. Keep private prompts and execution fixtures out of this read.
        reference_ids = [q.id for q in variant_questions if q.check_type in ('manual', 'ai', 'checker')]
        if include_check_config and reference_ids and current_role() in ('teacher', 'admin'):
            references = dict(db.session.execute(db.select(Question.id, Question.check_config['answer'])
                              .where(Question.id.in_(reference_ids))).all())
    else:
        answers = attempt.answers
        materials = set()
    for q in variant_questions:
        question = {
            'id': q.id,
            'order': q.order,
            'type': q.type,
            'title': q.title,
            'body': q.body,
            'max_points': q.max_points,
            'check_type': q.check_type,
            'ui_config': q.ui_config,
            'allow_intermediate_check': allows_intermediate_check(attempt, q),
        }
        if q.id in materials:
            question['files_url'] = f'/api/attempts/{attempt.id}/questions/{q.id}/files'
        cfg = q.delivery_config if hasattr(q, 'delivery_config') else q.check_config
        cfg = cfg or {}
        if q.check_type in ('ai', 'docker', 'tests_then_ai', 'manual'):
            question['submission_config'] = {key: cfg[key] for key in SUBMISSION_KEYS if key in cfg}
            public = question['submission_config']
            from executor_validation import default_language
            public.setdefault('lang', default_language(q.check_type, cfg, q.ui_config))
            public.setdefault('allowed_languages', [public['lang']])
            public.setdefault('submission_modes', ['files','code','project','repository'] if q.type in ('code_input','interactive') else ['text','files'])
        if include_check_config:
            # References are available to staff and to the owner after finishing.
            # Execution reports and public examples have dedicated endpoints.
            question['check_config'] = (q.check_config if q.check_type == 'exact'
                                        else {key: cfg[key] for key in ('score_step', 'lang') if key in cfg})
            if references.get(q.id) is not None:
                question['check_config']['answer'] = references[q.id]
        questions.append(question)

    config = db.session.get(PresenceConfig, attempt.test_id)
    audit = {}
    if attempt.finished_at and current_role() in ('teacher', 'admin'):
        actions = db.session.execute(db.select(GradeAction, User.name).join(User).join(Answer)
            .where(Answer.attempt_id == attempt.id).order_by(GradeAction.id.desc()))
        for action, teacher in actions:
            audit.setdefault(action.answer_id, []).append(dict(at=utc_iso(action.created_at), teacher=teacher,
                action=action.action, previous_points=action.previous_points, points=action.points))
    return {
        'id': attempt.id,
        'test_id': attempt.test_id,
        'test_title': attempt.test.title,
        'instructions': attempt.test.instructions,
        'practice_mode': attempt.practice_mode,
        'user_name': attempt.user.name,
        'variant_id': attempt.variant_id,
        'strict_mode': bool(config and config.strict_mode),
        'guard_required': guard.requires_guard(config),
        'recording_required': attempt.recording_required,
        'started_at': utc_iso(attempt.started_at),
        'finished_at': utc_iso(attempt.finished_at),
        'is_checked': attempt.is_checked,
        'total_points': attempt.total_points,
        'max_points': attempt.max_points,
        **_attempt_timing(attempt, attempt.test.time_limit),
        'questions': questions,
        'answers': [
            {
                'id': a.id,
                'question_id': a.question_id,
                **({'grade_history': audit[a.id]} if a.id in audit else {}),
                'value': credited_value(a) if attempt.finished_at else a.value,
                'best_attempt_credited': bool(a.credited_check) if attempt.finished_at else False,
                'value_revision': a.value_revision,
                **_answer_feedback(attempt, a),
            }
            for a in answers
        ],
        'topic_summary': _topic_summary(attempt, answers),
        'executions': execution_links(attempt.id, current_user_id(), answers),
    }


@attempts_bp.route('/api/join', methods=['POST'])
@api_login_required
def join_test():
    data = request.get_json(silent=True)
    code = data.get('code') if isinstance(data, dict) else None
    code = code.strip().upper() if isinstance(code, str) else ''
    if not code:
        return jsonify({'error': 'Введите код теста'}), 422

    # Serialize admission with teacher stop: no attempt may start after the
    # stop transaction has finished all existing attempts.
    test = Test.query.filter_by(code=code, is_active=True).with_for_update().first()
    if not test:
        return jsonify({'error': 'Тест не найден или не активен'}), 404

    user_id = current_user_id()
    # One attempt per test per student
    existing = Attempt.query.filter_by(test_id=test.id, user_id=user_id).first()
    config = db.session.get(PresenceConfig, test.id)
    if existing and (existing.finished_at or not guard.requires_guard(config)):
        return jsonify({'error': 'Вы уже проходили этот тест', 'attempt_id': existing.id}), 422

    admission = None
    recording = None
    if guard.requires_guard(config):
        admission = guard.Admission.for_test(test.id, config, user_id, existing)
        if screen.required(config) and data.get('recording_id'):
            recording = db.session.get(ScreenSession, str(data['recording_id']))
            if (not recording or recording.test_id != test.id or recording.user_id != user_id
                    or recording.config_version != config.version or not screen.authorized(recording)
                    or not screen.fresh(recording) or recording.attempt_id not in (None, existing.id if existing else None)
                    or recording.admission != asdict(admission)):
                return screen.jsonify_error('Повторите подготовку записи экрана.', 'screen_required')
            candidate, proof_id = recording.candidate, recording.proof_id
            if not candidate or not guard.confirmed_evidence(candidate, user_id):
                return guard.admission_error('Подтверждение сети истекло. Повторите вход.')
        else:
            if 'guard_ticket' not in data and 'proof_ids' not in data:
                return guard.start_proof(admission, prepare_screen=screen.required(config), test_title=test.title, resuming=existing is not None)
            candidate, proof_id = guard.consume_proof(admission, data.get('guard_ticket'), data.get('proof_ids'))
            if screen.required(config):
                return jsonify(test_title=test.title, resuming=existing is not None,
                    screen_recording=screen.prepare(test.id, user_id, config.version,
                    admission=admission, candidate=candidate, proof_id=proof_id)), 202
        with guard.confirmed_course_access(admission, candidate):
            test = Test.query.filter_by(id=admission.test_id, code=code, is_active=True).with_for_update().first()
            if not test:
                return jsonify(error='Тест не найден или не активен'), 404
            config = db.session.get(PresenceConfig, test.id)
            existing = Attempt.query.filter_by(test_id=test.id, user_id=user_id).with_for_update().first()
            if not guard.requires_guard(config) or guard.Admission.for_test(test.id, config, user_id, existing) != admission:
                return guard.admission_error('Настройки доступа изменились. Войдите в тест ещё раз.', 409)
            if existing:
                if existing.finished_at:
                    return jsonify(error='Вы уже проходили этот тест', attempt_id=existing.id), 422
                guard.record_binding(existing, admission, candidate, proof_id)
                if recording:
                    screen.attach(existing, recording)
                db.session.commit()
                guard.remember_admission(existing, admission, candidate)
                return jsonify(attempt_id=existing.id)
            return _create_attempt(test, user_id, admission, candidate, proof_id, recording)
    return _create_attempt(test, user_id)


def _create_attempt(test, user_id, admission=None, candidate=None, proof_id=None, recording=None):
    available = test.current_variants
    if not available or db.session.scalar(db.select(db.exists().where(
            Variant.test_id == test.id, Variant.archived.is_(False), ~Variant.questions.any()))):
        return jsonify({'error': 'Тест не содержит вариантов с вопросами'}), 422

    variant = random.choice(available)
    issued = db.session.execute(db.select(Question.id, Question.max_points)
                                .where(Question.variant_id == variant.id).order_by(Question.order)).all()
    max_points = sum(q.max_points for q in issued)

    attempt = Attempt(
        test_id=test.id,
        variant_id=variant.id,
        practice_mode=test.practice_mode,
        user_id=user_id,
        max_points=max_points,
    )
    db.session.add(attempt)
    db.session.flush()

    for q in issued:
        db.session.add(Answer(attempt_id=attempt.id, question_id=q.id))

    try:
        if admission:
            guard.record_binding(attempt, admission, candidate, proof_id)
            if admission.strict:
                attempt.started_at = datetime.utcnow()
        if test.attempts_paused:
            attempt.paused_at = attempt.started_at
            from presence_service import event
            event(test.id, f'pause-inherited:{attempt.id}', 'attempt_paused', attempt.started_at,
                  attempt_id=attempt.id, details={'inherited': True})
        if recording:
            from screen_recording import attach
            attach(attempt, recording)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({'error': 'Вы уже проходите этот вариант'}), 422

    if admission:
        guard.remember_admission(attempt, admission, candidate)
    from socket_events import publish_attempt_change
    publish_attempt_change(attempt)
    return jsonify({'attempt_id': attempt.id}), 201


@attempts_bp.route('/api/attempts/<int:attempt_id>', methods=['DELETE'])
@teacher_required
def delete_attempt(attempt_id):
    attempt = Attempt.query.filter_by(id=attempt_id).with_for_update().first_or_404()
    handles = restriction_ids([attempt.id])
    db.session.delete(attempt)
    db.session.commit()
    release_restrictions(handles)
    from socket_events import publish_attempt_change
    publish_attempt_change(attempt)
    return '', 204


@attempts_bp.route('/api/attempts/<int:attempt_id>', methods=['GET'])
@api_login_required
def get_attempt(attempt_id):
    attempt = Attempt.query.get_or_404(attempt_id)
    user_id = current_user_id()
    role = current_role()
    if role not in ('teacher', 'admin') and attempt.user_id != user_id:
        return jsonify({'error': 'Forbidden'}), 403
    if role not in ('teacher', 'admin') and not guard.attempt_access_allowed(attempt):
        return guard.admission_error()
    revision = None
    if role not in ('teacher', 'admin') and attempt.started_at and not attempt.finished_at:
        config = db.session.get(PresenceConfig, attempt.test_id)
        # The open editor owns its draft. Only changes to displayed test data,
        # check results or execution links invalidate its background snapshot.
        changed, time_limit = db.session.execute(db.select(Test.updated_at, Test.time_limit).where(Test.id == attempt.test_id)).one()
        feedback_time = Answer.updated_at if attempt.practice_mode else db.case((Answer.check_comment.is_not(None), Answer.updated_at))
        answers = db.session.execute(db.select(Answer.id, Answer.check_state, Answer.points, Answer.latest_execution_id,
            Answer.value_revision, feedback_time).where(
                Answer.attempt_id == attempt.id).order_by(Answer.id))
        fields = [attempt.id, attempt.variant_id, utc_iso(changed), config.version if config else None,
                  [(aid, state, points, run, None if config and config.strict_mode else value_revision, utc_iso(comment_time))
                   for aid, state, points, run, value_revision, comment_time in answers]]
        revision = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
    if revision and request.headers.get('X-Attempt-Revision') == revision:
        response = jsonify(unchanged=True, revision=revision, **_attempt_timing(attempt, time_limit))
    else:
        data = _attempt_detail(attempt, include_check_config=role in ('teacher', 'admin'))
        if revision:
            data['revision'] = revision
        response = jsonify(data)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@attempts_bp.route('/api/attempts/<int:attempt_id>/finish', methods=['POST'])
@api_login_required
def finish_attempt(attempt_id):
    attempt = Attempt.query.filter_by(id=attempt_id).with_for_update().first_or_404()
    if attempt.user_id != current_user_id():
        return jsonify({'error': 'Forbidden'}), 403
    if not guard.attempt_access_allowed(attempt, control_only=True):
        return guard.admission_error()

    if not finish_locked_attempt(attempt):
        return jsonify({'error': 'Тест уже завершён'}), 422

    from executor_service import execution_links
    return jsonify(status='finished', executions=execution_links(attempt.id, attempt.user_id))


@attempts_bp.route('/api/attempts/<int:attempt_id>/recheck', methods=['POST'])
@teacher_required
def recheck_attempt(attempt_id):
    attempt = Attempt.query.filter_by(id=attempt_id).with_for_update().first_or_404()
    if not attempt.finished_at:
        return jsonify({'error': 'Перепроверка доступна только для завершённых работ'}), 422

    from executor_service import submit, execution_links, publish_created
    from celery_tasks.check_answer import check_single_answer, request_local_check, enqueue
    queued, local, native = [], [], []
    try:
        for answer in attempt.answers:
            question = answer.question
            if question.check_type == 'manual' or answer.check_state == 'checking': continue
            GradeAction.record(answer, current_user_id(), 'recheck')
            if question.check_type in ('ai', 'docker', 'tests_then_ai'):
                before = answer.latest_execution_id
                submit(answer.id, answer.value, question.check_config, question.body, question.check_type, question.max_points, commit=False)
                if answer.latest_execution_id != before: native.append(answer.latest_execution_id)
            else:
                local.append((answer.id, request_local_check(answer)))
            queued.append(answer.id)
        if not queued: return jsonify(error='Нет ответов для автоматической перепроверки'), 422
        attempt.is_checked = False
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        return jsonify(error=str(error)), 422
    for run_id in native: publish_created(run_id)
    for answer_id, token in local:
        enqueue(check_single_answer, answer_id, request_id=token)
    return jsonify(status='checking', queued=len(queued), executions=execution_links(attempt.id, attempt.user_id))


@attempts_bp.route('/api/my-attempts', methods=['GET'])
@api_login_required
def my_attempts():
    attempts = Attempt.query.options(
        joinedload(Attempt.test).load_only(Test.title), joinedload(Attempt.variant).load_only(Variant.title),
    ).filter_by(user_id=current_user_id()).order_by(Attempt.started_at.desc()).all()
    return jsonify([
        {
            'id': a.id,
            'test_id': a.test_id,
            'test_title': a.test.title,
            'variant_title': a.variant.title,
            'started_at': utc_iso(a.started_at),
            'finished_at': utc_iso(a.finished_at),
            'is_checked': a.is_checked,
            'total_points': a.total_points,
            'max_points': a.max_points,
        }
        for a in attempts
    ])


@attempts_bp.route('/api/my-attempts/<int:attempt_id>/results', methods=['GET'])
@api_login_required
def my_attempt_results(attempt_id):
    attempt = Attempt.query.get_or_404(attempt_id)
    if attempt.user_id != current_user_id():
        return jsonify({'error': 'Forbidden'}), 403
    if not attempt.finished_at:
        return jsonify({'error': 'Результаты доступны после завершения теста'}), 422
    return jsonify(_attempt_detail(attempt, include_check_config=True))
