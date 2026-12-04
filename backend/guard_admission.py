"""Require a current LAN proof before admitting a browser to a Guard-protected test."""
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from flask import abort, current_app, g, jsonify, request, session
from itsdangerous import BadData, URLSafeTimedSerializer

import course_access
import guard_client
import guard_cache
import presence_service as presence
from models import db
from presence_models import AttemptPresence, PresenceConfig, PresenceEvent


PROOF_LIFETIME = 45
AUTHORIZATION_MESSAGE = 'Авторизуйте это устройство в сети кабинета через Guard и попробуйте снова.'


def admission_error(message=AUTHORIZATION_MESSAGE, status=403):
    response = jsonify(error=message, error_code='guard_authorization_required')
    response.status_code = status
    response.headers['Cache-Control'] = 'no-store'
    return response


def requires_guard(config):
    return bool(config and config.require_guard)


def attempt_access_allowed(attempt, *, presence_only=False, socket_proof=None, control_only=False):
    if attempt.finished_at:
        return True
    if not presence_only and not control_only:
        from screen_recording import enforce
        enforce(attempt)
    config = db.session.get(PresenceConfig, attempt.test_id)
    if not requires_guard(config):
        return True
    state = db.session.get(AttemptPresence, attempt.id)
    if not state or not state.guard_session_id:
        return False
    binding = state.restriction_id if config.strict_mode else state.guard_session_id
    if [attempt.id, attempt.user_id, config.version, binding] not in session.get('guard_attempts', []):
        return False
    if not config.strict_mode or presence_only:
        return True
    if not state.restriction_id:
        return False
    admission = Admission.for_test(attempt.test_id, config, attempt.user_id, attempt)
    if socket_proof is None:
        if _cacheable() and guard_cache.get(_cache_context(admission)):
            return True
        operation = [request.method, request.path, attempt.id]
        if getattr(g, 'guard_request', None) == (admission, operation):
            return True
    else:
        operation = ['socket', attempt.id]
        if socket_proof:
            consume_proof(admission, socket_proof.get('ticket'), socket_proof.get('proof_ids'), operation=operation)
            return True
    abort(start_proof(admission, operation=operation, status=428))


@dataclass(frozen=True)
class Admission:
    test_id: int
    user_id: int
    version: int
    room_id: str
    actor_id: int

    strict: bool = False
    restriction_id: str | None = None
    device_id: str | None = None
    router_id: str | None = None

    @classmethod
    def for_test(cls, test_id, config, user_id, attempt=None):
        if not config.guard_room_id or not config.configured_by:
            abort(admission_error('Для теста с Guard преподаватель должен выбрать кабинет.', 409))
        state = db.session.get(AttemptPresence, attempt.id) if attempt and config.strict_mode else None
        return cls(test_id, user_id, config.version, config.guard_room_id, config.configured_by, bool(config.strict_mode),
                   state.restriction_id if state else None, state.guard_device_id if state else None,
                   state.guard_router_id if state else None)

    def proof_payload(self, client_id):
        return dict(test_id=self.test_id, user_id=self.user_id, room_id=self.room_id, client_id=client_id)

    def ticket_context(self):
        return [self.test_id, self.user_id, self.version, session.get('guard_join_nonce')]


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='geekexam-guard-admission')


def start_proof(admission, *, operation=None, status=202, prepare_screen=False, test_title=None, resuming=False):
    client_id = str(uuid4())
    db.session.rollback()
    try:
        payload = admission.proof_payload(client_id)
        if admission.router_id:
            payload['router_id'] = admission.router_id
        data = guard_client.call('proofs/start', admission.actor_id, **payload)
    except guard_client.GuardUnavailable as failure:
        return _guard_error(failure)
    if data.get('state') == 'wait':
        return admission_error('Выполняется проверка Guard. Попробуйте войти ещё раз через несколько секунд.', 429)
    items = data.get('items')
    if data.get('state') != 'ready' or not isinstance(items, list) or not 1 <= len(items) <= 4:
        return admission_error('Не удалось начать проверку Guard. Проверьте подключение к сети кабинета.', 503)
    if any(not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key]
                                            for key in ('id', 'url', 'token')) for item in items):
        return admission_error('Guard вернул неверные данные проверки.', 503)
    session.setdefault('guard_join_nonce', str(uuid4()))
    ticket = _serializer().dumps({
        'context': admission.ticket_context(), 'operation': operation, 'client_id': client_id, 'proof_ids': [item['id'] for item in items],
    })
    response = jsonify(guard_proof={'ticket': ticket, 'items': items},
        **({'record_screen_required': True} if prepare_screen else {}),
        **({'test_title': test_title, 'resuming': resuming} if test_title else {}))
    response.headers['Cache-Control'] = 'no-store'
    response.status_code = status
    return response


def _guard_error(failure):
    if failure.reason == 'restriction_busy':
        return admission_error('Вход уже начат в другой вкладке. Вернитесь в неё или повторите вход через три минуты.', 409)
    if failure.reason == 'different_device':
        return admission_error('Эта попытка привязана к другому устройству. Откройте тест на исходном устройстве в сети кабинета.')
    if failure.reason == 'enforcement_unavailable':
        return admission_error('Guard не может ограничить интернет в этой сети. Обратитесь к преподавателю.', 409)
    if failure.reason == 'restriction_pending':
        response = jsonify(error='Guard применяет ограничение интернета…', error_code='guard_restriction_pending')
        response.status_code = 409
        response.headers['Cache-Control'] = 'no-store'
        return response
    if failure.reason == 'access_denied':
        return admission_error()
    return admission_error('Не удалось проверить авторизацию в Guard. Повторите попытку.', 503)


def consume_proof(admission, ticket, proof_ids, *, operation=None):
    if (not isinstance(ticket, str) or len(ticket) > 2048 or not isinstance(proof_ids, list)
            or not 1 <= len(proof_ids) <= 4
            or any(not isinstance(proof_id, str) or not 1 <= len(proof_id) <= 36 for proof_id in proof_ids)):
        abort(admission_error())
    try:
        claims = _serializer().loads(ticket, max_age=PROOF_LIFETIME)
    except BadData:
        abort(admission_error('Подтверждение Guard истекло. Войдите в тест ещё раз.'))
    if (claims['context'] != admission.ticket_context() or claims.get('operation') != operation
            or not set(proof_ids) <= set(claims['proof_ids'])):
        abort(admission_error())

    db.session.rollback()
    payload = admission.proof_payload(claims['client_id'])
    if admission.strict:
        payload['restriction'] = ({'id': admission.restriction_id, 'device_id': admission.device_id,
                                   'router_id': admission.router_id} if admission.restriction_id else {})
    unconfirmed = False
    for proof_id in dict.fromkeys(proof_ids):
        try:
            candidate = guard_client.call('proofs/consume', admission.actor_id, proof_id=proof_id,
                                          **payload)
        except guard_client.GuardUnavailable as failure:
            if failure.reason == 'proof_not_ready':
                unconfirmed = True
                continue
            if failure.reason in ('access_denied', 'different_device'):
                _record_lan_observation(admission, operation, False)
            abort(_guard_error(failure))
        if confirmed_evidence(candidate, admission.user_id):
            if admission.strict:
                handle = candidate.get('restriction_id')
                if not isinstance(handle, str) or not 1 <= len(handle) <= 36:
                    abort(admission_error('Guard не подтвердил ограничение интернета.', 503))
                if admission.restriction_id and (handle, candidate['device_id'], candidate['router_id']) != (
                        admission.restriction_id, admission.device_id, admission.router_id):
                    abort(_guard_error(guard_client.GuardUnavailable('different_device')))
            _record_lan_observation(admission, operation, True)
            return candidate, proof_id
    if unconfirmed and operation:
        _record_lan_observation(admission, operation, False)
        # A busy LAN listener or a lost reply does not confirm this operation.
        response = jsonify(error='Пока не удалось подтвердить связь с кабинетом.', error_code='guard_proof_unconfirmed')
        response.status_code = 403
        response.headers['Cache-Control'] = 'no-store'
        abort(response)
    abort(admission_error())


def _record_lan_observation(admission, operation, confirmed):
    if admission.strict and operation and type(operation[-1]) is int:
        from screen_recording import lan_observation
        lan_observation(operation[-1], admission.user_id, confirmed=confirmed)


def confirmed_evidence(candidate, user_id):
    if (candidate.get('user_id') != user_id or candidate.get('method') != 'browser_lan_proof'
            or candidate.get('authorized') is not True):
        return None
    if any(not isinstance(candidate.get(key), str) or not 1 <= len(candidate[key]) <= 36
           for key in ('session_id', 'device_id', 'router_id')):
        return None
    try:
        observed = presence.parse(candidate.get('last_confirmed_at'))
        proved = presence.parse(candidate.get('proved_at'))
    except (ValueError, TypeError, AttributeError):
        return None
    at = presence.now()
    if (observed and proved and 0 <= (at - observed).total_seconds() <= presence.GUARD_TTL
            and 0 <= (at - proved).total_seconds() <= PROOF_LIFETIME):
        return observed, proved
    return None


@contextmanager
def confirmed_course_access(admission, candidate):
    """The consumed Guard proof owns a short lease until Exam commits the binding."""
    if not admission.strict:
        yield
        return
    handle = candidate['restriction_id']
    db.session.rollback()
    start = monotonic()
    try:
        try:
            course_access.confirm(handle, admission.user_id)
        except course_access.CourseAccessUnavailable as error:
            current_app.logger.warning('Course material restriction failed: %s', error)
            abort(admission_error('CodingProjects не подтвердил ограничение доступа к материалам. Попробуйте войти ещё раз.', 503))
        finally:
            g.course_confirm_ms = round((monotonic() - start) * 1000)
        yield
    finally:
        # Stop/config changes and failed inserts can win while the HTTP call
        # runs. Release only an unclaimed lease after dropping database locks.
        db.session.rollback()
        if not course_access.active_bindings([handle]):
            from attempt_lifecycle import release_restrictions
            release_restrictions([handle])


def record_binding(attempt, admission, candidate, proof_id, *, client_code=None):
    evidence = confirmed_evidence(candidate, admission.user_id)
    if not evidence:
        abort(admission_error('Подтверждение Guard истекло. Войдите в тест ещё раз.'))
    observed, _ = evidence
    state = presence.ensure_attempt(attempt)
    if admission.strict:
        if state.guard_device_id and (state.guard_device_id, state.guard_router_id) != (candidate['device_id'], candidate['router_id']):
            abort(_guard_error(guard_client.GuardUnavailable('different_device')))
        state.restriction_id = candidate['restriction_id']
    confirmed_at = presence.now()
    if state.guard_session_id == candidate['session_id']:
        already_recorded = db.session.scalar(db.select(db.exists().where(
            PresenceEvent.attempt_id == attempt.id, presence.guard_admission_event(),
        )))
        if already_recorded:
            return
    else:
        if state.guard_session_id:
            presence.close_guard_gaps(attempt)
        state.guard_session_id, state.guard_device_id, state.guard_router_id = (
            candidate['session_id'], candidate['device_id'], candidate['router_id'],
        )
        state.bound_client_id, state.bound_by = None, admission.actor_id
        state.binding_confirmed_at, state.binding_observed_at = confirmed_at, observed
        state.guard_checked_at, state.guard_last_confirmed_at = confirmed_at, observed
        state.guard_state, state.guard_reason, state.guard_since = 'online', None, None
    details = {'method': 'browser_lan_proof', 'proof_id': proof_id}
    if client_code:
        details['client_code'] = client_code
    presence.event(attempt.test_id, 'admission:' + proof_id, 'binding_confirmed', confirmed_at, attempt_id=attempt.id,
                   details=details)


def remember_admission(attempt, admission, candidate):
    binding = candidate['restriction_id'] if admission.strict else candidate['session_id']
    entry = [attempt.id, attempt.user_id, admission.version, binding]
    entries = [row for row in session.get('guard_attempts', []) if row[0] != attempt.id]
    session['guard_attempts'] = entries[-11:] + [entry]


def verify_request_proof():
    """Consume the LAN proof before the handler takes answer/attempt write locks."""
    ticket = request.headers.get('X-Guard-Ticket')
    if not ticket:
        return
    if len(ticket) > 2048:
        abort(admission_error())
    try:
        operation = _serializer().loads(ticket, max_age=PROOF_LIFETIME)['operation']
    except (BadData, KeyError):
        abort(admission_error())
    if not isinstance(operation, list) or len(operation) != 3 or operation[:2] != [request.method, request.path]:
        abort(admission_error())
    from models import Attempt
    attempt = db.session.get(Attempt, operation[2])
    if not attempt or attempt.user_id != session.get('user_id'):
        abort(admission_error())
    config = db.session.get(PresenceConfig, attempt.test_id)
    if attempt.finished_at or not config or not config.strict_mode:
        return
    admission = Admission.for_test(attempt.test_id, config, attempt.user_id, attempt)
    if not admission.restriction_id:
        abort(admission_error())
    previous_session = db.session.get(AttemptPresence, attempt.id).guard_session_id
    candidate, proof_id = consume_proof(admission, ticket, request.headers.get('X-Guard-Proofs', '').split(','), operation=operation)
    if candidate['session_id'] != previous_session:
        # A fresh Wi-Fi login on the original device may rotate its network session.
        with confirmed_course_access(admission, candidate):
            attempt = db.session.scalar(db.select(Attempt).where(Attempt.id == operation[2]).with_for_update())
            if not attempt or attempt.finished_at:
                abort(admission_error())
            config = db.session.get(PresenceConfig, attempt.test_id)
            if not requires_guard(config) or Admission.for_test(attempt.test_id, config, attempt.user_id, attempt) != admission:
                abort(admission_error())
            state = db.session.get(AttemptPresence, attempt.id)
            if state.guard_session_id == previous_session:
                client_id = state.bound_client_id
                record_binding(attempt, admission, candidate, proof_id)
                state.bound_client_id = client_id
            elif state.guard_session_id != candidate['session_id']:
                abort(admission_error())
            db.session.commit()
    if _cacheable():
        guard_cache.put(_cache_context(admission), candidate)
    g.guard_request = admission, operation


def _cacheable():
    return request.method == 'GET' or (request.method == 'PUT' and request.endpoint == 'answers.save_answer')


def _cache_context(admission):
    return ['exam', admission.ticket_context(), admission.room_id, admission.actor_id, admission.restriction_id,
            admission.device_id, admission.router_id, session.get('role')]
