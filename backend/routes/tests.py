from time_utils import utc_iso
import json
from datetime import datetime
from uuid import uuid4
from execution_models import ExecutionTaskFile
from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, joinedload, selectinload, load_only, undefer
from models import db, Test, TestGroup, Variant, Question, Attempt, SUBMISSION_KEYS, User
from auth import teacher_required, current_user_id
from validation import validate_test_payload, validate_test_instructions, validate_practice_mode
from attempt_lifecycle import release_restrictions, restriction_ids, mark_locked_attempt_finished, publish_attempt_finished
from question_results import common_wrong_answers, question_results, question_review_details

tests_bp = Blueprint('tests', __name__)


def _group_id(value):
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ValueError('Выберите группу из списка')
    if db.session.get(TestGroup, value) is None:
        raise ValueError('Группа не найдена. Обновите список групп.')
    return value


def _save_group(group):
    data = request.get_json()
    name = data.get('name') if isinstance(data, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        return jsonify({'error': 'Название группы должно содержать от 1 до 120 символов'}), 422
    is_new = group.id is None
    group.name = name.strip()
    db.session.add(group)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({'error': 'Группа с таким названием уже существует'}), 409
    return jsonify({'id': group.id, 'name': group.name}), 201 if is_new else 200


@tests_bp.route('/api/test-groups', methods=['GET'])
@teacher_required
def list_test_groups():
    groups = TestGroup.query.order_by(TestGroup.name, TestGroup.id).all()
    return jsonify([{'id': group.id, 'name': group.name} for group in groups])


@tests_bp.route('/api/test-groups', methods=['POST'])
@teacher_required
def create_test_group():
    return _save_group(TestGroup())


@tests_bp.route('/api/test-groups/<int:group_id>', methods=['PUT'])
@teacher_required
def rename_test_group(group_id):
    return _save_group(TestGroup.query.get_or_404(group_id))


@tests_bp.route('/api/test-groups/<int:group_id>', methods=['DELETE'])
@teacher_required
def delete_test_group(group_id):
    group = TestGroup.query.filter_by(id=group_id).with_for_update().first_or_404()
    # Also detach explicitly on databases where foreign keys are not enforced.
    Test.query.filter_by(group_id=group.id).update({'group_id': None})
    db.session.delete(group)
    db.session.commit()
    return '', 204


@tests_bp.route('/api/tests/<int:test_id>/group', methods=['PUT'])
@teacher_required
def move_test_to_group(test_id):
    test = Test.query.filter_by(id=test_id).with_for_update().first_or_404()
    data = request.get_json()
    if not isinstance(data, dict) or 'group_id' not in data:
        return jsonify({'error': 'Укажите группу или выберите «Без группы»'}), 422
    try:
        test.group_id = _group_id(data['group_id'])
    except ValueError as error:
        return jsonify({'error': str(error)}), 422
    db.session.commit()
    return jsonify(_test_to_dict(test))


def _time_limit_conflict(test, data):
    if 'expected_time_limit' in data and data['expected_time_limit'] != test.time_limit:
        return jsonify({'error': 'Лимит времени уже изменён. Обновите страницу перед сохранением.',
                        'time_limit': test.time_limit}), 409
    return None


def _sync_source_params(test):
    try:
        payload = json.loads(test.source_json) if test.source_json else None
    except (ValueError, TypeError):
        payload = None
    if not isinstance(payload, dict) or not payload:
        payload = _current_test_payload(test)
    payload.update(title=test.title, description=test.description, instructions=test.instructions,
                   practice_mode=test.practice_mode, time_limit=test.time_limit)
    test.source_json = json.dumps(payload, ensure_ascii=False)


def _parse_and_create_test(data, test=None):
    """Parse JSON dict and populate Test/Variant/Question objects."""
    validate_test_payload(data)

    if test is None:
        test = Test(created_by=current_user_id())
    old_variants = list(test.current_variants)
    used_variants = set()

    test.title = data['title']
    test.description = data.get('description')
    test.instructions = validate_test_instructions(data.get('instructions'))
    test.practice_mode = data.get('practice_mode', False)
    test.time_limit = data.get('time_limit')
    test.source_json = json.dumps(data, ensure_ascii=False)

    for i, vdata in enumerate(data.get('variants', [])):
        variant = next((v for v in old_variants if v.id == vdata.get('id')), None) if vdata.get('id') else (old_variants[i] if i < len(old_variants) else None)
        if variant in used_variants: raise ValueError('Вариант указан повторно')
        if variant is None:
            variant = Variant()
            test.variants.append(variant)
        used_variants.add(variant)
        variant.title, variant.order = vdata.get('title', f'Вариант {i+1}'), i
        old_questions = list(variant.questions)
        used_questions = set()
        for j, qdata in enumerate(vdata.get('questions', [])):
            question = next((q for q in old_questions if q.id == qdata.get('id')), None) if qdata.get('id') else (old_questions[j] if j < len(old_questions) else None)
            if question in used_questions: raise ValueError('Вопрос указан повторно')
            if question is None:
                question = Question()
                variant.questions.append(question)
            used_questions.add(question)
            question.order, question.type, question.title = j, qdata['type'], qdata['title']
            question.body, question.max_points = qdata.get('body'), qdata['max_points']
            question.check_type, question.check_config = qdata['check_type'], qdata.get('check_config')
            question.ui_config = qdata.get('ui_config')
            question.allow_intermediate_check = qdata.get('allow_intermediate_check', False)
        for question in old_questions:
            if question not in used_questions: db.session.delete(question)
    for variant in old_variants:
        if variant not in used_variants: db.session.delete(variant)

    return test


def _update_existing_test_payload(data, test):
    validate_test_payload(data)
    variants_data = data.get('variants', [])
    variants = list(test.current_variants)
    if len(variants_data) != len(variants):
        raise ValueError('После начала прохождения нельзя добавлять или удалять варианты')

    for variant, vdata in zip(variants, variants_data):
        questions_data = vdata.get('questions', [])
        questions = list(variant.questions)
        if len(questions_data) != len(questions):
            raise ValueError('После начала прохождения нельзя добавлять или удалять вопросы')

        if vdata.get('id', variant.id) != variant.id:
            raise ValueError('Вариант изменился. Обновите редактор.')
        fields = []
        for question, qdata in zip(questions, questions_data):
            if qdata.get('id', question.id) != question.id:
                raise ValueError('Вопрос изменился. Обновите редактор.')
            fields.append(dict(type=qdata['type'], title=qdata['title'], body=qdata.get('body'),
                               max_points=qdata['max_points'], check_type=qdata['check_type'],
                               check_config=qdata.get('check_config'), ui_config=qdata.get('ui_config'),
                               allow_intermediate_check=qdata.get('allow_intermediate_check', False)))
        title = vdata.get('title', variant.title)
        changed = title != variant.title or any(getattr(q, key) != value for q, values in zip(questions, fields)
                                                for key, value in values.items())
        if not changed:
            continue
        if db.session.scalar(db.select(db.exists().where(Attempt.variant_id == variant.id))):
            variant.archived = True
            successor = Variant(test=test, order=variant.order, title=title, revision=variant.revision + 1)
            db.session.add(successor)
            for issued, values in zip(questions, fields):
                question = Question(variant=successor, order=issued.order, **values)
                db.session.add(question)
                db.session.flush()
                for file in ExecutionTaskFile.query.filter_by(question_id=issued.id, deleted_at=None):
                    db.session.add(ExecutionTaskFile(id=str(uuid4()), question_id=question.id, name=file.name,
                        kind=file.kind, is_public=file.is_public, read_only=file.read_only,
                        include_in_check=file.include_in_check, artifact=file.artifact))
        else:
            variant.title = title
            for question, values in zip(questions, fields):
                for key, value in values.items():
                    setattr(question, key, value)

    test.title = data['title']
    test.description = data.get('description')
    test.instructions = validate_test_instructions(data.get('instructions'))
    test.practice_mode = data.get('practice_mode', False)
    test.time_limit = data.get('time_limit')
    test.source_json = json.dumps(data, ensure_ascii=False)

    return test


def _current_test_payload(test):
    return {
        'title': test.title,
        'description': test.description,
        'instructions': test.instructions,
        'practice_mode': test.practice_mode,
        'time_limit': test.time_limit,
        'variants': [
            {
                'title': v.title,
                'questions': [
                    {
                        'type': q.type,
                        'title': q.title,
                        'body': q.body,
                        'max_points': q.max_points,
                        'check_type': q.check_type,
                        'check_config': q.check_config,
                        'ui_config': q.ui_config,
                        'allow_intermediate_check': q.allow_intermediate_check,
                    }
                    for q in v.questions
                ],
            }
            for v in test.current_variants
        ],
    }


def _test_to_dict(test, include_variants=False, counts=None):
    d = {
        'id': test.id,
        'title': test.title,
        'description': test.description,
        'instructions': test.instructions,
        'practice_mode': test.practice_mode,
        'code': test.code,
        'time_limit': test.time_limit,
        'is_active': test.is_active,
        'created_by': test.created_by,
        'group_id': test.group_id,
        'created_at': utc_iso(test.created_at),
        'variant_count': counts[0] if counts is not None else len(test.current_variants),
        'attempt_count': counts[1] if counts is not None else len(test.attempts),
    }
    if include_variants:
        source_json = None
        if test.source_json:
            try:
                source_json = json.loads(test.source_json)
            except json.JSONDecodeError:
                source_json = None

        # Stable identities keep uploaded materials attached across authoring saves.
        if source_json:
            for variant, payload in zip(test.current_variants, source_json.get('variants', [])):
                payload['id'] = variant.id
                for question, qdata in zip(variant.questions, payload.get('questions', [])): qdata['id'] = question.id
        d['source_json'] = source_json
        d['variants'] = [
            {
                'id': v.id,
                'title': v.title,
                'questions': [
                    {
                        'id': q.id,
                        'order': q.order,
                        'type': q.type,
                        'title': q.title,
                        'body': q.body,
                        'max_points': q.max_points,
                        'check_type': q.check_type,
                        'check_config': q.check_config,
                        'ui_config': q.ui_config,
                        'allow_intermediate_check': q.allow_intermediate_check,
                    }
                    for q in v.questions
                ],
            }
            for v in test.current_variants
        ]
    return d


@tests_bp.route('/api/tests', methods=['GET'])
@teacher_required
def list_tests():
    variants = (db.select(Variant.test_id, db.func.count().label('total'))
                .where(Variant.archived.is_(False)).group_by(Variant.test_id).subquery())
    attempts = (db.select(Attempt.test_id, db.func.count().label('total'))
                .group_by(Attempt.test_id).subquery())
    rows = (db.session.query(Test, db.func.coalesce(variants.c.total, 0),
                             db.func.coalesce(attempts.c.total, 0))
            .options(defer(Test.source_json))
            .outerjoin(variants, variants.c.test_id == Test.id)
            .outerjoin(attempts, attempts.c.test_id == Test.id)
            .order_by(Test.created_at.desc()).all())
    return jsonify([_test_to_dict(test, counts=(variant_count, attempt_count))
                    for test, variant_count, attempt_count in rows])


@tests_bp.route('/api/tests', methods=['POST'])
@teacher_required
def create_test():
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'JSON required'}), 400
    try:
        if not isinstance(data, dict):
            raise ValueError('JSON должен содержать объект теста')
        payload = dict(data)
        group_id = _group_id(payload.pop('group_id', None))
        test = _parse_and_create_test(payload)
        test.group_id = group_id
        db.session.add(test)
        db.session.commit()
        return jsonify(_test_to_dict(test)), 201
    except (ValueError, KeyError) as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 422


def _preview_test(test_id):
    fields = ('id', 'order', 'type', 'title', 'body', 'max_points', 'check_type', 'ui_config', 'allow_intermediate_check')
    test = Test.query.options(
        load_only(Test.id, Test.title, Test.instructions, Test.time_limit, Test.practice_mode),
        selectinload(Test.variants.and_(Variant.archived.is_(False))).load_only(
            Variant.id, Variant.test_id, Variant.title, Variant.order, Variant.archived,
        ).selectinload(Variant.questions).load_only(Question.delivery_config, *(getattr(Question, field) for field in fields)),
    ).get_or_404(test_id)
    variants = test.current_variants
    from executor_validation import default_language
    result = dict(id=test.id, title=test.title, instructions=test.instructions, time_limit=test.time_limit,
                  practice_mode=test.practice_mode, variants=[])
    for variant in variants:
        questions = []
        for question in variant.questions:
            small = question.delivery_config or {}
            item = {field: getattr(question, field) for field in fields}
            if question.check_type in ('ai', 'docker', 'tests_then_ai', 'manual'):
                config = {k: small[k] for k in SUBMISSION_KEYS if k in small}
                config.setdefault('lang', default_language(question.check_type, config, question.ui_config))
                config.setdefault('allowed_languages', [config['lang']])
                config.setdefault('submission_modes', ['files', 'code', 'project', 'repository'] if question.type in (
                    'code_input', 'interactive') else ['text', 'files'])
                item['submission_config'] = config
                item['files_url'] = f'/api/preview/questions/{question.id}/files'
            elif question.type == 'code_input' and small.get('lang'):
                item['check_config'] = {'lang': small['lang']}
            questions.append(item)
        result['variants'].append(dict(id=variant.id, title=variant.title, questions=questions))
    return result


@tests_bp.route('/api/tests/<int:test_id>', methods=['GET'])
@teacher_required
def get_test(test_id):
    if request.args.get('view') == 'preview':
        return jsonify(_preview_test(test_id))
    if request.args.get('view') == 'editor':
        test = Test.query.options(selectinload(Test.variants.and_(Variant.archived.is_(False)))
                                  .selectinload(Variant.questions)).get_or_404(test_id)
        count = db.session.scalar(db.select(db.func.count(Attempt.id)).where(Attempt.test_id == test_id))
        result = _test_to_dict(test, counts=(len(test.current_variants), count))
        result['editor_revision'] = utc_iso(test.updated_at)
        result['variants'] = [dict(id=v.id, title=v.title, questions=[
            dict(id=q.id, type=q.type, title=q.title, max_points=q.max_points, body=q.body,
                 check_type=q.check_type, ui_config=q.ui_config, allow_intermediate_check=q.allow_intermediate_check)
            for q in v.questions]) for v in test.current_variants]
        return jsonify(result)
    if request.args.get('view') == 'overview':
        test = Test.query.options(
            defer(Test.source_json),
            selectinload(Test.variants).selectinload(Variant.questions).load_only(
                Question.id, Question.variant_id, Question.order, Question.type,
                Question.title, Question.body, Question.max_points, Question.check_type,
            ),
        ).get_or_404(test_id)
        variants = test.current_variants
        attempt_count = db.session.scalar(
            db.select(db.func.count(Attempt.id)).where(Attempt.test_id == test_id)
        )
        result = _test_to_dict(test, counts=(len(variants), attempt_count))
        result['variants'] = [
            {
                'id': variant.id,
                'title': variant.title,
                'questions': [
                    {key: getattr(question, key) for key in (
                        'id', 'order', 'type', 'title', 'body', 'max_points', 'check_type',
                    )}
                    for question in variant.questions
                ],
            }
            for variant in variants
        ]
        return jsonify(result)
    test = Test.query.options(undefer(Test.source_json), selectinload(Test.variants)
                              .selectinload(Variant.questions).undefer(Question.check_config)).get_or_404(test_id)
    return jsonify(_test_to_dict(test, include_variants=True))


@tests_bp.get('/api/tests/<int:test_id>/questions/<int:question_id>/config')
@teacher_required
def get_question_config(test_id, question_id):
    row = db.session.execute(db.select(Question.check_config, Test.updated_at).select_from(Question)
                         .join(Variant, Variant.id == Question.variant_id).join(Test, Test.id == Variant.test_id)
                         .where(Question.id == question_id, Test.id == test_id, Variant.archived.is_(False))).one_or_none()
    if row is None:
        return jsonify(error='Вопрос недоступен. Обновите редактор.'), 404
    return jsonify(check_config=row.check_config, editor_revision=utc_iso(row.updated_at))


def validate_editor_shape(data):
    variants = data.get('variants')
    if not isinstance(variants, list) or not all(isinstance(v, dict) and isinstance(v.get('questions'), list)
            and all(isinstance(q, dict) for q in v['questions']) for v in variants):
        raise ValueError('Некорректная структура вариантов.')


def restore_editor_configs(test, data):
    # The editor only sends configs it actually changed. Resolve references
    # inside the same locked test revision, never across tests or archives.
    if 'editor_revision' not in data:
        return
    if data.pop('editor_revision') != utc_iso(test.updated_at):
        raise ValueError('Тест изменился. Обновите редактор перед сохранением.')
    configs = {q.id: q.check_config for v in test.current_variants for q in v.questions}
    for variant in data.get('variants', []):
        for question in variant.get('questions', []):
            if 'check_config' in question:
                continue
            if type(question.get('id')) is not int or question['id'] not in configs:
                raise ValueError('Вопрос изменился. Обновите редактор.')
            question['check_config'] = configs[question['id']]


@tests_bp.route('/api/tests/<int:test_id>', methods=['PUT'])
@teacher_required
def update_test(test_id):
    test = Test.query.options(selectinload(Test.variants.and_(Variant.archived.is_(False)))
                              .selectinload(Variant.questions).undefer(Question.check_config))\
        .filter_by(id=test_id).with_for_update().first_or_404()
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'JSON required'}), 400

    conflict = _time_limit_conflict(test, data)
    if conflict:
        return conflict

    has_attempts = Attempt.query.filter_by(test_id=test.id).first() is not None
    try:
        if 'editor_revision' in data:
            validate_editor_shape(data)
            restore_editor_configs(test, data)
        if has_attempts:
            _update_existing_test_payload(data, test)
        else:
            _parse_and_create_test(data, test=test)
        test.updated_at = datetime.utcnow()
        db.session.commit()
        return jsonify(_test_to_dict(test))
    except (ValueError, KeyError) as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 422


@tests_bp.route('/api/tests/<int:test_id>/params', methods=['PUT'])
@teacher_required
def update_test_params(test_id):
    test = Test.query.filter_by(id=test_id).with_for_update().first_or_404()
    data = request.get_json()
    if not data:
        return jsonify({'error': 'JSON required'}), 400
    conflict = _time_limit_conflict(test, data)
    if conflict:
        return conflict

    if 'editor_revision' in data and data['editor_revision'] != utc_iso(test.updated_at):
        return jsonify(error='Тест изменился. Обновите редактор перед сохранением.'), 409
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Название теста не может быть пустым'}), 422

    time_limit = data.get('time_limit')
    if time_limit is not None:
        if type(time_limit) is not int or time_limit <= 0:
            return jsonify({'error': 'Лимит времени должен быть положительным целым числом'}), 422

    try:
        instructions = validate_test_instructions(data.get('instructions', test.instructions))
        practice_mode = validate_practice_mode(data.get('practice_mode', test.practice_mode))
    except ValueError as error:
        return jsonify({'error': str(error)}), 422

    test.title = title
    test.instructions = instructions
    test.practice_mode = practice_mode
    test.description = data.get('description')
    test.time_limit = time_limit

    _sync_source_params(test)

    db.session.commit()
    return jsonify(**_test_to_dict(test), editor_revision=utc_iso(test.updated_at))


@tests_bp.route('/api/tests/<int:test_id>/extend-time', methods=['POST'])
@teacher_required
def extend_test_time(test_id):
    test = Test.query.filter_by(id=test_id).with_for_update().first_or_404()
    data = request.get_json()
    if not isinstance(data, dict) or type(data.get('minutes')) is not int or data['minutes'] <= 0:
        return jsonify({'error': 'Укажите положительное целое число дополнительных минут'}), 422
    if 'expected_time_limit' not in data:
        return jsonify({'error': 'Обновите страницу перед продлением времени'}), 422
    conflict = _time_limit_conflict(test, data)
    if conflict:
        return conflict
    if test.time_limit is None:
        return jsonify({'error': 'У теста нет ограничения времени'}), 422
    test.time_limit += data['minutes']
    _sync_source_params(test)
    db.session.commit()
    from realtime import socketio
    for (attempt_id,) in db.session.query(Attempt.id).filter_by(test_id=test_id, finished_at=None).all():
        socketio.emit('time_limit_updated', {'test_id': test_id}, room=f'attempt_{attempt_id}')
    return jsonify(_test_to_dict(test))


@tests_bp.route('/api/tests/<int:test_id>', methods=['DELETE'])
@teacher_required
def delete_test(test_id):
    test = Test.query.filter_by(id=test_id).with_for_update().first_or_404()
    handles = restriction_ids([attempt.id for attempt in test.attempts])
    for attempt in list(test.attempts):
        db.session.delete(attempt)
    db.session.flush()
    db.session.delete(test)
    db.session.commit()
    release_restrictions(handles)
    return '', 204


@tests_bp.route('/api/tests/<int:test_id>/activate', methods=['POST'])
@teacher_required
def activate_test(test_id):
    test = Test.query.filter_by(id=test_id).with_for_update().first_or_404()
    if not test.code:
        return jsonify({'error': 'Установите код теста перед запуском'}), 422
    try:
        validate_test_payload(_current_test_payload(test))
    except ValueError as e:
        return jsonify({'error': str(e)}), 422
    if not test.is_active:
        test.activated_by = current_user_id()
    test.is_active = True
    db.session.commit()
    return jsonify({'is_active': True})


@tests_bp.route('/api/tests/<int:test_id>/deactivate', methods=['POST'])
@teacher_required
def deactivate_test(test_id):
    test = Test.query.filter_by(id=test_id).with_for_update().first_or_404()
    test.is_active = False
    attempts = Attempt.query.filter_by(test_id=test_id, finished_at=None).order_by(Attempt.id).with_for_update().all()
    now = datetime.utcnow()
    finished = []
    for attempt in attempts:
        if mark_locked_attempt_finished(attempt, now):
            finished.append((attempt.id, attempt.finished_at))
    handles = restriction_ids([attempt_id for attempt_id, _ in finished])
    db.session.commit()
    release_restrictions(handles)
    for attempt_id, finished_at in finished:
        publish_attempt_finished(attempt_id, finished_at)
    return jsonify({'is_active': False, 'finished_attempts': len(finished)})


@tests_bp.route('/api/tests/<int:test_id>/code', methods=['PUT'])
@teacher_required
def set_test_code(test_id):
    test = Test.query.get_or_404(test_id)
    data = request.get_json()
    code = data.get('code', '').strip().upper()
    if not code:
        return jsonify({'error': 'Код не может быть пустым'}), 422
    existing = Test.query.filter(Test.code == code, Test.id != test_id).first()
    if existing:
        return jsonify({'error': 'Этот код уже используется'}), 422
    test.code = code
    db.session.commit()
    return jsonify({'code': test.code})


def _test_attempts(test_id):
    attempts = Attempt.query.filter_by(test_id=test_id).options(
        joinedload(Attempt.user).load_only(User.name), joinedload(Attempt.variant).load_only(Variant.title),
        joinedload(Attempt.test).load_only(Test.attempts_paused),
    ).all()
    return [
        {
            'id': a.id,
            'user_id': a.user_id,
            'user_name': a.user.name,
            'variant_id': a.variant_id,
            'variant_title': a.variant.title,
            'paused': bool(a.paused_at),
            'manual_paused': bool(a.manual_paused),
            'classroom_paused': bool(a.test.attempts_paused),
            'recording_required': a.recording_required,
            'started_at': utc_iso(a.started_at),
            'finished_at': utc_iso(a.finished_at),
            'is_checked': a.is_checked,
            'total_points': a.total_points,
            'max_points': a.max_points,
        }
        for a in attempts
    ]


@tests_bp.route('/api/tests/<int:test_id>/attempts', methods=['GET'])
@teacher_required
def test_attempts(test_id):
    return jsonify(_test_attempts(test_id))


@tests_bp.route('/api/tests/<int:test_id>/results', methods=['GET'])
@teacher_required
def test_results(test_id):
    db.get_or_404(Test, test_id)
    return jsonify(attempts=_test_attempts(test_id), **question_results(test_id))


@tests_bp.route('/api/tests/<int:test_id>/question-review', methods=['GET'])
@teacher_required
def test_question_review_summary(test_id):
    test = db.get_or_404(Test, test_id)
    return jsonify(title=test.title, question_review=question_results(test_id)['question_review'])


@tests_bp.route('/api/tests/<int:test_id>/question-review/<int:order>', methods=['GET'])
@teacher_required
def test_question_review(test_id, order):
    questions = question_review_details(test_id, order)
    if not questions:
        return jsonify(error='Задание не найдено'), 404
    return jsonify(questions=questions)


@tests_bp.route('/api/tests/<int:test_id>/questions/<int:question_id>/wrong-answers', methods=['GET'])
@teacher_required
def test_question_wrong_answers(test_id, question_id):
    question = Question.query.join(Variant).filter(Question.id == question_id, Variant.test_id == test_id).first_or_404()
    return jsonify(common_wrong_answers(test_id, question, include_skipped=request.args.get('include_skipped') != '0'))
