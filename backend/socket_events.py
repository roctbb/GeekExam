import re

from flask import session
from flask_socketio import join_room

from models import db, Attempt, Test
from guard_admission import attempt_access_allowed


def publish_attempt_change(attempt):
    publish_list_change(attempt.id, attempt.user_id, attempt.test_id)


def publish_list_change(attempt_id, user_id, test_id):
    from realtime import socketio
    try:
        socketio.emit('attempt_list_updated', {'attempt_id': attempt_id}, room=f'user_{user_id}')
        if test_id is not None:
            socketio.emit('attempt_list_updated', {'attempt_id': attempt_id}, room=f'test_{test_id}')
    except Exception:
        from flask import current_app
        current_app.logger.warning('attempt_list_event_delivery_failed attempt_id=%s', attempt_id)


def register_socket_handlers(socketio):
    @socketio.on('connect')
    def on_connect(auth=None):
        return session.get('user_id') is not None

    @socketio.on('join')
    def on_join(data):
        user_id = session.get('user_id')
        room = data.get('room') if isinstance(data, dict) else None
        if user_id is None or not isinstance(room, str):
            return {'error': 'Forbidden'}
        if room == f'user_{user_id}':
            join_room(room)
            return {'status': 'joined'}
        test_match = re.fullmatch(r'test_([1-9][0-9]*)', room)
        if test_match and session.get('role') in ('teacher','admin') and db.session.get(Test, int(test_match.group(1))):
            join_room(room)
            return {'status': 'joined'}
        match = re.fullmatch(r'attempt_([1-9][0-9]*)', room)
        if not match:
            return {'error': 'Forbidden'}
        attempt = db.session.get(Attempt, int(match.group(1)))
        if not attempt or (attempt.user_id != user_id and session.get('role') not in ('teacher', 'admin')):
            return {'error': 'Forbidden'}
        if session.get('role') not in ('teacher', 'admin'):
            from werkzeug.exceptions import HTTPException
            proof = data.get('guard', {})
            if not isinstance(proof, dict):
                return {'error': 'Forbidden'}
            try:
                access = attempt_access_allowed(attempt, socket_proof=proof, control_only=True)
            except HTTPException as error:
                response = error.get_response()
                if response.status_code == 428:
                    return response.get_json()
                return {'error': 'Forbidden'}
            if not access:
                return {'error': 'Forbidden'}
        join_room(room)
        return {'status': 'joined'}
