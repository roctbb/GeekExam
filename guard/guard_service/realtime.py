"""Advisory notifications; database snapshots remain authoritative after reconnect."""
import json
import secrets
import time

from flask import Response, current_app, request, stream_with_context
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from .models import db, Router, User, Room, Device, NetworkSession, Segment, LocalProofEndpoint, TeacherRoom, StudentRoom, ExamRestriction, BattleRestriction
from .security import ApiError, authenticated

GENERATION = 'guard:admission:generation:v1'


def broker(stream=False):
    url = current_app.config.get('REALTIME_REDIS_URL')
    if not url:
        return None
    import redis
    clients = current_app.extensions.setdefault('guard_redis', {})
    key = (url, stream)
    if key not in clients:
        clients[key] = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=.3, socket_timeout=3 if stream else .3)
    return clients[key]


def generation():
    try:
        client = broker()
        if client:
            client.set(GENERATION, secrets.token_hex(16), nx=True)
            return client.get(GENERATION)
    except Exception:
        pass  # A broker failure disables admission caching, never authorizes.
    return None


@event.listens_for(Session, 'before_flush')
def collect_changes(session, *_):
    if not any(isinstance(x, (Router, User, Room, Device, NetworkSession, Segment, LocalProofEndpoint,
                              TeacherRoom, StudentRoom, ExamRestriction, BattleRestriction))
               for x in session.new.union(session.dirty).union(session.deleted)):
        return
    changed = session.info.setdefault('guard_events', {'invalidate': False, 'routers': set(), 'status': False})
    for row in session.new.union(session.dirty).union(session.deleted):
        if isinstance(row, Router):
            fields = {a.key for a in inspect(row).attrs if a.history.has_changes()}
            if fields - {'last_seen', 'observation_at', 'last_sequence', 'last_observation_digest', 'version', 'applied_at'}:
                changed['status'] = True
            if fields.intersection({'desired_revision', 'boot_id', 'source_error', 'token_digest', 'room_id', 'mode', 'capabilities', 'apply_error', 'applied_revision'}):
                changed['invalidate'] = True
            if 'desired_revision' in fields and row.id:
                changed['routers'].add(row.id)
        elif isinstance(row, Device):
            fields = {a.key for a in inspect(row).attrs if a.history.has_changes()}
            changed['status'] |= bool(fields - {'observed_at', 'name'})
            changed['invalidate'] |= bool(fields - {'observed_at', 'name', 'portal_profile'})
        elif isinstance(row, (User, Room, NetworkSession, Segment, LocalProofEndpoint, TeacherRoom,
                              StudentRoom, ExamRestriction, BattleRestriction)):
            changed['invalidate'] = True
            changed['status'] = True


@event.listens_for(Session, 'after_commit')
def publish_changes(session):
    changes = session.info.pop('guard_events', None)
    if not changes:
        return
    try:
        client = broker()
        if client:
            with client.pipeline() as pipe:
                if changes['invalidate']:
                    pipe.set(GENERATION, secrets.token_hex(16))
                if changes['status']:
                    pipe.publish('guard:status', 'changed')
                for router_id in changes['routers']:
                    pipe.publish('guard:policy:' + router_id, 'changed')
                pipe.execute()
    except Exception:
        pass  # Periodic reconciliation recovers every missed advisory event.


@event.listens_for(Session, 'after_rollback')
def discard_changes(session):
    session.info.pop('guard_events', None)


def notification(subscription):
    message = subscription.get_message(timeout=1)
    if message:
        # A classroom burst needs the latest snapshot once, rather than one
        # SQL snapshot per queued notification and per waiting browser.
        for _ in range(127):
            if not subscription.get_message(timeout=0):
                break
    return message


def register(app):
    from flask_sock import Sock
    from .agents import authenticate_agent
    from .network_login import status_data

    @app.get('/api/v1/network-login/<login_id>/events')
    @authenticated()
    def login_events(login_id):
        status_data(login_id)
        client = broker(stream=True)
        if not client:
            raise ApiError('events_unavailable', 503)
        # A pupil cannot occupy all HTTP worker threads with idle streams.
        from flask import g
        owner = secrets.token_hex(16)
        slot = next((f'guard:sse:{g.user.id}:{i}' for i in range(2)
                     if client.set(f'guard:sse:{g.user.id}:{i}', owner, nx=True, ex=60)), None)
        if not slot:
            raise ApiError('too_many_streams', 429)
        # Subscribe before the first snapshot to close the subscribe/read race.
        subscription = client.pubsub(ignore_subscribe_messages=True)
        subscription.subscribe('guard:status')
        db.session.remove()

        @stream_with_context
        def events():
            deadline, previous = time.monotonic() + 55, None
            try:
                while time.monotonic() < deadline:
                    data = status_data(login_id)
                    db.session.remove()  # Never pin a DB connection while waiting.
                    raw = json.dumps(data, separators=(',', ':'))
                    if raw != previous:
                        yield 'event: status\ndata: ' + raw + '\n\n'
                        previous = raw
                    else:
                        yield ': heartbeat\n\n'
                    if data.get('access_confirmed') or data['state'] == 'expired':
                        break
                    notification(subscription)
            finally:
                subscription.close()
                db.session.remove()
                try:
                    client.eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) end return 0", 1, slot, owner)
                except Exception:
                    pass
        return Response(events(), mimetype='text/event-stream', headers={
            'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})

    sock = Sock(app)

    @sock.route('/api/v1/agent/events')
    def agent_events(ws):
        # This endpoint uses the same scoped machine credential as HTTP sync.
        router = authenticate_agent()
        router_id, token_digest = router.id, router.token_digest
        db.session.rollback()
        client = broker(stream=True)
        if not client:
            ws.close(reason='events_unavailable')
            return
        subscription = client.pubsub(ignore_subscribe_messages=True)
        subscription.subscribe('guard:policy:' + router_id)
        db.session.remove()
        try:
            ws.send(json.dumps({'type': 'ready'}))
            while True:
                message = notification(subscription)
                # Revalidate revoked credentials, without keeping row locks.
                router = db.session.get(Router, router_id)
                valid = router and router.token_digest == token_digest
                db.session.remove()
                if not valid:
                    break
                ws.send(json.dumps({'type': 'policy_changed' if message else 'heartbeat'}))
        except Exception:
            pass
        finally:
            subscription.close()
            db.session.remove()
