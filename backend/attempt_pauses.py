"""Manual and classroom pauses overlap; overlapping time is credited once."""
from datetime import datetime, timedelta
from models import db
from recording_models import PauseAction
from time_utils import utc_iso


def timing(attempt, time_limit=None, at=None):
    at = at or datetime.utcnow()
    limit = attempt.test.time_limit if time_limit is None else time_limit
    deadline = (attempt.started_at + timedelta(minutes=limit, seconds=attempt.paused_seconds or 0)
                if limit and attempt.started_at else None)
    reference = attempt.paused_at or at
    remaining = max(0, int((deadline-reference).total_seconds())) if deadline and not attempt.finished_at else None
    return dict(time_left=remaining, server_time=utc_iso(at),
                time_deadline_at=utc_iso(deadline) if not attempt.paused_at else None,
                paused=bool(attempt.paused_at), manual_paused=bool(attempt.manual_paused),
                classroom_paused=bool(attempt.test.attempts_paused))


def apply_pause(attempt, teacher_id, scope, paused, at):
    if attempt.finished_at:
        return
    if scope == 'student':
        attempt.manual_paused = paused
    effective = attempt.manual_paused or attempt.test.attempts_paused
    if effective and not attempt.paused_at:
        attempt.paused_at = at
        from presence_service import event
        from uuid import uuid4
        event(attempt.test_id, f'pause:{attempt.id}:{uuid4()}', 'attempt_paused', at,
              attempt_id=attempt.id, details={'teacher_id': teacher_id, 'scope': scope})
    elif not effective and attempt.paused_at:
        attempt.paused_seconds = (attempt.paused_seconds or 0) + max(0, (at-attempt.paused_at).total_seconds())
        attempt.paused_at = None
        from presence_models import PresenceEvent
        for row in db.session.scalars(db.select(PresenceEvent).where(PresenceEvent.attempt_id == attempt.id,
                PresenceEvent.kind == 'attempt_paused', PresenceEvent.ended_at.is_(None))):
            row.ended_at = at
    db.session.add(PauseAction(attempt_id=attempt.id, teacher_id=teacher_id, scope=scope, paused=paused, created_at=at))
