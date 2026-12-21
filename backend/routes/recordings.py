from datetime import datetime, timedelta
from flask import Blueprint, abort, jsonify, request, send_file, redirect
from auth import api_login_required, teacher_required, current_user_id
from models import db, Test, Attempt
from presence_models import PresenceConfig, PresenceEvent
from recording_models import ScreenSession, ScreenFrame, PauseAction
from attempt_pauses import timing, apply_pause, close_pause_intervals
from time_utils import utc_iso
import guard_admission as guard
import screen_recording as screen
import screen_video

recordings_bp = Blueprint('recordings', __name__)


def owned(attempt_id):
    attempt = db.get_or_404(Attempt, attempt_id)
    if attempt.user_id != current_user_id():
        abort(403)
    return attempt


@recordings_bp.get('/api/attempts/<int:attempt_id>/control')
@api_login_required
def control(attempt_id):
    attempt = owned(attempt_id)
    if not guard.attempt_access_allowed(attempt, control_only=True):
        screen.lan_observation(attempt.id, attempt.user_id, confirmed=False)
        return guard.admission_error()
    config = db.session.get(PresenceConfig, attempt.test_id)
    return jsonify(id=attempt.id, test_title=attempt.test.title, finished_at=utc_iso(attempt.finished_at), strict_mode=bool(config and config.strict_mode),
        recording_required=attempt.recording_required, recording_ready=screen.allowed(attempt),
        **timing(attempt))


@recordings_bp.post('/api/attempts/<int:attempt_id>/screen/start')
@api_login_required
def start(attempt_id):
    attempt = owned(attempt_id)
    if not guard.attempt_access_allowed(attempt, control_only=True):
        return guard.admission_error()
    if attempt.finished_at or not attempt.recording_required:
        abort(409)
    config = db.session.get(PresenceConfig, attempt.test_id)
    return jsonify(screen_recording=screen.prepare(attempt.test_id, attempt.user_id, config.version, attempt=attempt))


@recordings_bp.post('/api/screen-sessions/<uuid:session_id>/frames')
@api_login_required
def frame(session_id):
    if request.mimetype == 'video/webm':
        body = request.stream.read(screen_video.MAX_BYTES + 1)
        if not body or len(body) > screen_video.MAX_BYTES:
            abort(413)
        # Authorize first. Do not hold attempt or answer locks while decoding.
        row = db.session.get(ScreenSession, str(session_id))
        if not row or row.user_id != current_user_id() or not screen.authorized(row):
            abort(403)
        if row.stopped_at:
            abort(410)
        screen.check_video_rate(row, datetime.utcnow())
        db.session.rollback()
        try:
            body, duration = screen_video.validate_clip(body)
        except ValueError:
            abort(422)
        row = screen.lock_session(session_id, current_user_id())
        return jsonify(screen.save_frame(row, body, video_ms=duration))
    if request.content_type != 'image/webp':
        abort(415)
    body = request.stream.read(screen.MAX_BYTES+1)
    row = screen.lock_session(session_id, current_user_id())
    return jsonify(screen.save_frame(row, body))


@recordings_bp.post('/api/screen-sessions/<uuid:session_id>/stop')
@api_login_required
def stop(session_id):
    data = request.get_json(silent=True)
    row = screen.lock_session(session_id, current_user_id())
    reason = data.get('reason') if isinstance(data, dict) else None
    if reason not in ('capture_stopped', 'local_network_unconfirmed'):
        reason = 'capture_stopped'
    row.stopped_at = row.stopped_at or datetime.utcnow()
    if row.attempt_id:
        attempt = db.session.scalar(db.select(Attempt).where(Attempt.id == row.attempt_id).with_for_update())
        if attempt and attempt.screen_session_id == row.id:
            screen.interrupted(attempt, reason)
    db.session.commit()
    return jsonify(ok=True)


def pause(test_id, attempt_id=None):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get('paused')) is not bool:
        abort(422)
    test = db.session.scalar(db.select(Test).where(Test.id == test_id).with_for_update())
    if not test:
        abort(404)
    rows = db.select(Attempt).where(Attempt.test_id == test_id, Attempt.finished_at.is_(None))
    if attempt_id is not None:
        rows = rows.where(Attempt.id == attempt_id)
    attempts = db.session.scalars(rows.order_by(Attempt.id).with_for_update()).all()
    at = datetime.utcnow()
    # Expired work must not gain time by being paused after its deadline.
    from attempt_lifecycle import attempt_deadline, mark_locked_attempt_finished, publish_attempt_finished, release_restrictions, restriction_ids
    expired = [a for a in attempts if attempt_deadline(a) and at >= attempt_deadline(a)]
    handles = restriction_ids([a.id for a in expired])
    for a in expired:
        mark_locked_attempt_finished(a, at)
    if attempt_id is None:
        test.attempts_paused = data['paused']
    closing = []
    for attempt in attempts:
        apply_pause(attempt, current_user_id(), 'student' if attempt_id else 'classroom', data['paused'], at, closing)
    close_pause_intervals(closing, at)
    # Capture identifiers before commit expires ORM objects.
    classroom_paused = test.attempts_paused
    finished = [(a.id, a.finished_at) for a in expired]
    changes = [(a.id, a.user_id) for a in attempts if not a.finished_at]
    db.session.commit()
    release_restrictions(handles)
    for aid, finished_at in finished:
        publish_attempt_finished(aid, finished_at)
    from socket_events import publish_list_change
    for index, (aid, user_id) in enumerate(changes):
        publish_list_change(aid, user_id, test_id if index == 0 else None)
    return jsonify(ok=True, classroom_paused=classroom_paused)


@recordings_bp.post('/api/tests/<int:test_id>/pause')
@teacher_required
def pause_all(test_id):
    return pause(test_id)


@recordings_bp.post('/api/attempts/<int:attempt_id>/pause')
@teacher_required
def pause_one(attempt_id):
    attempt = db.get_or_404(Attempt, attempt_id)
    if attempt.finished_at:
        abort(409)
    return pause(attempt.test_id, attempt.id)


def media_items(frames):
    """Keep contiguous clips together despite variable acknowledgement latency.

    The storage and access clocks always use actual server receipt times.
    Never bridge a missing five-second clip or a switch of recording sessions.
    """
    media = []
    previous_start = previous_end = previous_session = None
    for frame in frames:
        duration = timedelta(milliseconds=frame.video_ms or 0)
        start = frame.received_at - duration
        if frame.video_ms and previous_session == frame.session_id and previous_end is not None:
            if abs((start-previous_end).total_seconds()) < 4:
                start = previous_end
        if previous_start is not None:
            start = max(start, previous_start)
        media.append(dict(at=utc_iso(start), url=f'/api/recording-frames/{frame.id}',
                          **({'video_ms': frame.video_ms} if frame.video_ms else {})))
        previous_start, previous_end, previous_session = start, start + duration, frame.session_id
    return media


@recordings_bp.get('/api/attempts/<int:attempt_id>/recording')
@teacher_required
def recording(attempt_id):
    attempt = db.get_or_404(Attempt, attempt_id)
    frames = db.session.execute(db.select(ScreenFrame).join(ScreenSession).where(ScreenSession.attempt_id == attempt_id)
                               .order_by(ScreenFrame.received_at)).scalars().all()
    events = db.session.scalars(db.select(PresenceEvent).where(PresenceEvent.attempt_id == attempt_id,
        PresenceEvent.kind.in_(['screen_interrupted', 'attempt_paused'])).order_by(PresenceEvent.started_at)).all()
    pauses = db.session.scalars(db.select(PauseAction).where(PauseAction.attempt_id == attempt_id).order_by(PauseAction.id)).all()
    response = jsonify(required=attempt.recording_required, test_id=attempt.test_id, test_title=attempt.test.title,
        user_name=attempt.user.name, started_at=utc_iso(attempt.started_at),
        finished_at=utc_iso(attempt.finished_at),
        ended_at=utc_iso(attempt.finished_at or datetime.utcnow()), pending_uploads=sum(not f.uploaded for f in frames),
        interval_ms=screen.INTERVAL_MS, frames=media_items(frames),
        interruptions=[dict(start=utc_iso(e.started_at), end=utc_iso(e.ended_at), reason=e.details.get('reason')) for e in events if e.kind == 'screen_interrupted'],
        pause_intervals=[dict(start=utc_iso(e.started_at), end=utc_iso(e.ended_at)) for e in events if e.kind == 'attempt_paused'],
        pauses=[dict(at=utc_iso(p.created_at), scope=p.scope, paused=p.paused, teacher_id=p.teacher_id) for p in pauses])
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@recordings_bp.get('/api/recording-frames/<uuid:frame_id>')
@teacher_required
def recording_frame(frame_id):
    frame = db.get_or_404(ScreenFrame, str(frame_id))
    response = None
    if not frame.uploaded:
        try:
            response = send_file(screen.local_path(frame), mimetype=screen.content_type(frame), conditional=True)
        except FileNotFoundError:
            # The uploader may commit and unlink between the DB read and open().
            db.session.refresh(frame)
    if response is None:
        if not frame.uploaded:
            abort(503)
        url = screen.s3().generate_presigned_url('get_object', Params=dict(Bucket=screen.config.S3_BUCKET,
            Key=screen.object_key(frame), ResponseCacheControl='private, no-store'), ExpiresIn=60)
        response = redirect(url)
    response.headers['Cache-Control'] = 'private, no-store'
    return response
