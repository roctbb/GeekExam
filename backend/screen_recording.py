"""Bounded frame capture, private storage and recording health independent of the client."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import io
import os
from pathlib import Path
import secrets
import shutil
from uuid import uuid4

from flask import abort, jsonify, request
from models import db, Attempt
from recording_models import ScreenSession, ScreenFrame
from presence_models import PresenceEvent, ExamWifiAlert
from time_utils import utc_iso
import config
import screen_video

INTERVAL_MS = 3000
MAX_BYTES = 64 * 1024
TTL = timedelta(seconds=20)


def required(settings):
    return bool(settings and settings.strict_mode and settings.record_screen)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authorized(recording, token=None):
    token = token if token is not None else request.headers.get('X-Screen-Token', '')
    return bool(recording and isinstance(token, str) and hmac.compare_digest(recording.token_digest, digest(token)))


def fresh(recording, at=None):
    at = at or datetime.utcnow()
    return bool(recording and not recording.stopped_at and recording.last_frame_at
                and timedelta(0) <= at-recording.last_frame_at < TTL)


def active(attempt):
    return db.session.get(ScreenSession, attempt.screen_session_id) if attempt.screen_session_id else None


def allowed(attempt):
    return not attempt.recording_required or (fresh(active(attempt)) and authorized(active(attempt)))


def lock_session(session_id, user_id):
    """Lock Attempt before any of its sessions, including during a handoff.

    A pending session can be attached by /join between the first read and lock.
    Restart that transaction instead of acquiring an Attempt after a session.
    """
    for _ in range(3):
        row = db.session.get(ScreenSession, str(session_id))
        if not row or row.user_id != user_id or not authorized(row):
            abort(403)
        attempt_id = row.attempt_id
        db.session.rollback()
        if attempt_id is not None:
            db.session.scalar(db.select(Attempt).where(Attempt.id == attempt_id).with_for_update())
        row = db.session.scalar(db.select(ScreenSession).where(ScreenSession.id == str(session_id))
                                .execution_options(populate_existing=True).with_for_update())
        if not row or row.user_id != user_id or not authorized(row):
            abort(403)
        if row.attempt_id == attempt_id:
            return row
        db.session.rollback()
    abort(409)


def enforce(attempt):
    if attempt.paused_at:
        abort(jsonify_error('Преподаватель приостановил работу.', 'attempt_paused'))
    if not allowed(attempt):
        abort(jsonify_error('Разрешите запись полного экрана, чтобы продолжить.', 'screen_required'))


def jsonify_error(message, code):
    response = jsonify(error=message, error_code=code)
    response.status_code = 423
    response.headers['Cache-Control'] = 'no-store'
    return response


def prepare(test_id, user_id, version, *, attempt=None, admission=None, candidate=None, proof_id=None):
    # Pending preparations are bounded and expire, even if a student never grants capture.
    pending = db.session.scalars(db.select(ScreenSession).where(ScreenSession.test_id == test_id,
        ScreenSession.user_id == user_id, ScreenSession.attempt_id.is_(None), ScreenSession.stopped_at.is_(None)))
    for row in pending:
        row.stopped_at = datetime.utcnow()
    token = secrets.token_urlsafe(32)
    row = ScreenSession(id=str(uuid4()), test_id=test_id, user_id=user_id, config_version=version,
                        token_digest=digest(token), attempt_id=attempt.id if attempt else None,
                        admission=asdict(admission) if admission else None, candidate=candidate, proof_id=proof_id)
    db.session.add(row)
    db.session.commit()
    return dict(id=row.id, token=token, interval_ms=INTERVAL_MS, max_bytes=MAX_BYTES, width=1600,
                video=dict(codec='vp9', interval_ms=screen_video.SEGMENT_MS, max_bytes=screen_video.MAX_BYTES))


def attach(attempt, row):
    if attempt.screen_session_id and attempt.screen_session_id != row.id:
        previous = active(attempt)
        if previous:
            previous.stopped_at = datetime.utcnow()
    row.attempt_id = attempt.id
    attempt.screen_session_id = row.id
    attempt.recording_required = True


def local_path(frame):
    return Path(config.SCREEN_SPOOL_DIR) / frame.session_id / filename(frame)


def filename(frame):
    return frame.id + ('.webm' if frame.video_ms else '.webp')


def content_type(frame):
    return 'video/webm' if frame.video_ms else 'image/webp'


def object_key(frame):
    return '/'.join(filter(None, (config.SCREEN_S3_PREFIX, frame.session_id, filename(frame))))


def s3():
    import boto3
    from botocore.config import Config
    if not config.S3_BUCKET:
        raise RuntimeError('S3_BUCKET is required for screen recording')
    return boto3.client('s3', endpoint_url=config.S3_ENDPOINT_URL, region_name=config.S3_REGION,
        aws_access_key_id=config.S3_ACCESS_KEY_ID, aws_secret_access_key=config.S3_SECRET_ACCESS_KEY,
        config=Config(connect_timeout=3, read_timeout=10, retries={'max_attempts': 2}))


def check_webp(body):
    from PIL import Image, UnidentifiedImageError
    if not body or len(body) > MAX_BYTES:
        abort(413)
    try:
        with Image.open(io.BytesIO(body), formats=['WEBP']) as image:
            if image.width > 1600 or image.height > 3200 or image.width < 100 or image.height < 100:
                abort(422)
            image.load()
    except (UnidentifiedImageError, OSError, ValueError):
        abort(422)


def check_video_rate(row, at):
    if not row.last_frame_at:
        abort(409)
    elapsed = (at - row.last_frame_at).total_seconds()
    if elapsed < .4:
        abort(429)
    # Allow a delayed fragment followed by a fast upload or the closing
    # fragment. Do not allow repeated bursts.
    if elapsed < 3:
        recent = db.session.scalar(db.select(db.func.count()).select_from(ScreenFrame).where(
            ScreenFrame.session_id == row.id, ScreenFrame.received_at > at - timedelta(seconds=4.5)))
        if recent >= 2:
            abort(429)


def save_frame(row, body, *, video_ms=None):
    at = datetime.utcnow()
    if row.stopped_at or (not row.attempt_id and at-row.created_at > timedelta(minutes=3)):
        abort(410)
    attempt = None
    if row.attempt_id:
        attempt = db.session.scalar(db.select(Attempt).where(Attempt.id == row.attempt_id).with_for_update())
        if not attempt or attempt.finished_at:
            abort(410)
        if attempt.screen_session_id not in (None, row.id):
            previous = active(attempt)
            if previous and previous.created_at > row.created_at:
                abort(409)
    if video_ms:
        check_video_rate(row, at)
    else:
        if row.last_frame_at and (at-row.last_frame_at).total_seconds() < INTERVAL_MS / 1000:
            abort(429)
        check_webp(body)
    root = Path(config.SCREEN_SPOOL_DIR)
    root.mkdir(parents=True, exist_ok=True)
    backlog = db.session.scalar(db.select(db.func.coalesce(db.func.sum(ScreenFrame.size), 0)).where(ScreenFrame.uploaded.is_(False)))
    if backlog + len(body) > config.SCREEN_SPOOL_MAX_BYTES or shutil.disk_usage(root).free < 256*1024**2:
        abort(jsonify_error('Хранилище записи временно недоступно. Обратитесь к преподавателю.', 'screen_storage_full'))
    frame = ScreenFrame(id=str(uuid4()), session_id=row.id, received_at=at, size=len(body), video_ms=video_ms)
    target = local_path(frame)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.tmp')
    with temporary.open('wb') as file:
        file.write(body)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, target)
    # Persist both the rename and a newly-created session directory before ACK.
    for directory in (target.parent, root):
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    db.session.add(frame)
    row.last_frame_at = at
    if attempt:
        attach(attempt, row)
        for event in db.session.scalars(db.select(PresenceEvent).where(PresenceEvent.attempt_id == attempt.id,
                PresenceEvent.kind == 'screen_interrupted', PresenceEvent.ended_at.is_(None))):
            if event.details.get('reason') != 'local_network_unconfirmed':
                event.ended_at = at
    db.session.commit()
    return dict(ok=True, received_at=utc_iso(at))


def open_interruption(attempt_id, *, lan=False):
    rows = db.session.scalars(db.select(PresenceEvent).where(PresenceEvent.attempt_id == attempt_id,
        PresenceEvent.kind == 'screen_interrupted', PresenceEvent.ended_at.is_(None)))
    return next((row for row in rows if (row.details.get('reason') == 'local_network_unconfirmed') == lan), None)


def queue_alert(attempt, event, at):
    if db.session.get(ExamWifiAlert, event.id):
        return
    event.review_required = True
    db.session.add(ExamWifiAlert(event_id=event.id, available_at=at, payload={
        'event_id': event.id, 'teacher_id': attempt.test.activated_by or attempt.test.created_by,
        'student_name': attempt.user.name, 'test_title': attempt.test.title, 'room_name': 'Запись экрана',
        'disconnected_at': utc_iso(event.started_at), 'kind': 'screen_interrupted', 'reason': event.details['reason'],
    }))


def lan_observation(attempt_id, user_id, *, confirmed, at=None):
    """A LAN failure is independent of frame delivery; only a fresh proof closes it."""
    at = at or datetime.utcnow()
    attempt = db.session.scalar(db.select(Attempt).where(Attempt.id == attempt_id, Attempt.user_id == user_id,
                                Attempt.recording_required.is_(True), Attempt.finished_at.is_(None))
                                .with_for_update())
    if not attempt:
        return
    row = open_interruption(attempt.id, lan=True)
    if confirmed:
        if row:
            row.ended_at = at
    elif row is None:
        from presence_service import event
        event(attempt.test_id, f'screen-lan:{attempt.id}:{uuid4()}', 'screen_interrupted', at,
              attempt_id=attempt.id, details={'reason': 'local_network_unconfirmed'})
    db.session.commit()


def check_lan_alert(attempt, at=None):
    at = at or datetime.utcnow()
    row = open_interruption(attempt.id, lan=True)
    if row and at-row.started_at >= TTL:
        queue_alert(attempt, row, at)


def interrupted(attempt, reason, at=None):
    if attempt.finished_at or not attempt.recording_required:
        return
    at = at or datetime.utcnow()
    previous = open_interruption(attempt.id, lan=reason == 'local_network_unconfirmed')
    if previous:
        return
    recording = active(attempt)
    key = f'screen:{attempt.id}:{recording.id if recording else "none"}:{utc_iso(recording.last_frame_at) if recording else "none"}'
    from presence_service import event
    row = event(attempt.test_id, key, 'screen_interrupted', at, attempt_id=attempt.id,
                last_confirmed=recording.last_frame_at if recording else None, details={'reason': reason})
    queue_alert(attempt, row, at)


def states(attempts, at=None):
    at = at or datetime.utcnow()
    required_attempts = [a for a in attempts if a.recording_required]
    sessions = {row.id: row for row in db.session.scalars(db.select(ScreenSession).where(
        ScreenSession.id.in_([a.screen_session_id for a in required_attempts if a.screen_session_id])))} if required_attempts else {}
    lan = {row.attempt_id: row.started_at for row in db.session.scalars(db.select(PresenceEvent).where(
        PresenceEvent.attempt_id.in_([a.id for a in required_attempts]), PresenceEvent.kind == 'screen_interrupted',
        PresenceEvent.ended_at.is_(None))) if row.details.get('reason') == 'local_network_unconfirmed'} if required_attempts else {}
    result = {}
    for attempt in required_attempts:
        row = sessions.get(attempt.screen_session_id)
        state = ('finished' if attempt.finished_at else 'stopped' if row and row.stopped_at else
                 'recording' if fresh(row, at) else 'stale' if row and row.last_frame_at else 'waiting')
        result[attempt.id] = dict(state=state, last_frame_at=utc_iso(row.last_frame_at) if row else None,
                                  lan_unconfirmed_since=utc_iso(lan.get(attempt.id)))
    return result


def maintain(limit=100, renew=None):
    """One worker drains the persisted outbox. S3 failures never discard the spool."""
    client = None
    rows = db.session.scalars(db.select(ScreenFrame).where(ScreenFrame.uploaded.is_(False))
                              .order_by(ScreenFrame.received_at).limit(limit)).all()
    for frame in rows:
        if renew:
            renew()
        client = client or s3()
        with local_path(frame).open('rb') as body:
            client.put_object(Bucket=config.S3_BUCKET, Key=object_key(frame), Body=body,
                              ContentType=content_type(frame), CacheControl='private, no-store')
        frame.uploaded = True
        db.session.commit()
        local_path(frame).unlink(missing_ok=True)


def prune(at=None, renew=None):
    """Delete objects before metadata; retrying a partially deleted batch is safe."""
    at = at or datetime.utcnow()
    sessions = db.session.scalars(db.select(ScreenSession).outerjoin(Attempt, Attempt.id == ScreenSession.attempt_id).where(
        db.or_(Attempt.finished_at < at-timedelta(days=config.SCREEN_RETENTION_DAYS),
               db.and_(ScreenSession.attempt_id.is_(None), ScreenSession.created_at < at-timedelta(hours=1)))).limit(50)).all()
    client = None
    for row in sessions:
        if renew:
            renew()
        frames = db.session.scalars(db.select(ScreenFrame).where(ScreenFrame.session_id == row.id)).all()
        remote = [dict(Key=object_key(frame)) for frame in frames if frame.uploaded]
        for start in range(0, len(remote), 1000):
            client = client or s3()
            result = client.delete_objects(Bucket=config.S3_BUCKET, Delete={'Objects': remote[start:start+1000]})
            if result.get('Errors'):
                raise RuntimeError('S3 recording deletion failed')
        shutil.rmtree(Path(config.SCREEN_SPOOL_DIR)/row.id, ignore_errors=True)
        db.session.execute(db.delete(ScreenFrame).where(ScreenFrame.session_id == row.id))
        db.session.delete(row)
        db.session.commit()
    # Recover files left between a successful DB commit and unlink, or by an aborted upload.
    for path in Path(config.SCREEN_SPOOL_DIR).glob('*/*'):
        try:
            modified = path.stat().st_mtime
        except FileNotFoundError:
            continue
        if path.suffix not in ('.webp', '.webm', '.tmp') or modified >= at.replace(tzinfo=timezone.utc).timestamp()-3600:
            continue
        frame = db.session.get(ScreenFrame, path.stem)
        if frame is None or frame.uploaded:
            path.unlink(missing_ok=True)
