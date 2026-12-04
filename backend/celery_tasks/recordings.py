"""A separate queue prevents media upload from delaying grading or presence."""
import redis
from celery_app import celery
from config import CELERY_BROKER


@celery.task(name='celery_tasks.recordings.collect', expires=10, ignore_result=True)
def collect():
    from application import app
    from models import db, Attempt
    import screen_recording as screen
    with app.app_context():
        attempts = db.session.scalars(db.select(Attempt).where(Attempt.recording_required.is_(True),
            Attempt.finished_at.is_(None)).order_by(Attempt.id).with_for_update()).all()
        for attempt in attempts:
            screen.check_lan_alert(attempt)
            if not screen.fresh(screen.active(attempt)):
                screen.interrupted(attempt, 'no_frames')
        db.session.commit()


@celery.task(name='celery_tasks.recordings.upload', expires=10, ignore_result=True)
def upload():
    from application import app
    import screen_recording as screen
    lock = redis.Redis.from_url(CELERY_BROKER).lock('geekexam:screen:upload', timeout=180, blocking=False)
    if not lock.acquire(blocking=False):
        return
    try:
        with app.app_context():
            # Keep each batch below the lease duration even during a storage outage.
            screen.maintain(limit=100, renew=lambda: lock.extend(180, replace_ttl=True))
    finally:
        try:
            lock.release()
        except redis.exceptions.LockError:
            pass


@celery.task(name='celery_tasks.recordings.prune', ignore_result=True)
def prune():
    from application import app
    import screen_recording as screen
    lock = redis.Redis.from_url(CELERY_BROKER).lock('geekexam:screen:upload', timeout=900, blocking=False)
    if not lock.acquire(blocking=False):
        return
    try:
        with app.app_context():
            screen.prune(renew=lambda: lock.extend(900, replace_ttl=True))
    finally:
        try:
            lock.release()
        except redis.exceptions.LockError:
            pass
