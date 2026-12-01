"""Synchronize an authenticated learner's course-material access with GeekClass."""
import hashlib
import hmac
import json
import logging
import time
from urllib.parse import urlsplit

import requests
from http_client import post

import config

PATH = '/api/geekexam/course-access'
BATCH_SIZE = 200
logger = logging.getLogger(__name__)


class CourseAccessUnavailable(Exception):
    pass


def sync(*, active=(), release=(), reconcile=False, release_stale=()):
    secret = config.GEEKEXAM_COURSE_ACCESS_SECRET
    host = config.GEEKCLASS_HOST.rstrip('/')
    origin = urlsplit(host)
    local_http = origin.scheme == 'http' and origin.hostname in ('localhost', '127.0.0.1', '::1')
    if (len(secret.encode()) < 32 or not origin.hostname or origin.username or origin.password
            or origin.query or origin.fragment or origin.path or not (origin.scheme == 'https' or local_http)):
        raise CourseAccessUnavailable('invalid configuration')
    payload = dict(active=list(active), release=list(release), reconcile=reconcile, release_stale=list(release_stale))
    body = json.dumps(payload, separators=(',', ':')).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), f'POST\n{PATH}\n{stamp}\n'.encode() + body, hashlib.sha256).hexdigest()
    try:
        response = post(host + PATH, data=body, timeout=(2, 3), allow_redirects=False,
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                                          'X-Exam-Time': stamp, 'X-Exam-Signature': signature})
        if response.status_code != 200:
            raise CourseAccessUnavailable(f'HTTP {response.status_code}')
        data = response.json()
        if not isinstance(data, dict) or any(
            not isinstance(data.get(key), list) or len(data[key]) > BATCH_SIZE
            or not all(isinstance(item, str) for item in data[key]) for key in ('confirmed', 'stale')
        ):
            raise CourseAccessUnavailable('invalid acknowledgement')
        return data
    except (requests.RequestException, ValueError) as error:
        raise CourseAccessUnavailable('transport error') from error


def confirm(handle, user_id):
    data = sync(active=[{'id': handle, 'user_id': user_id}])
    if handle not in data['confirmed']:
        raise CourseAccessUnavailable('restriction was not acknowledged')


def release(handles):
    for start in range(0, len(handles), BATCH_SIZE):
        try:
            sync(release=handles[start:start + BATCH_SIZE])
        except CourseAccessUnavailable as error:
            logger.warning('Course material release will be reconciled: %s', error)


def active_bindings(handles=None):
    from models import Attempt, db
    from presence_models import AttemptPresence
    query = db.select(AttemptPresence.restriction_id, Attempt.user_id).join(
        Attempt, Attempt.id == AttemptPresence.attempt_id).where(
        Attempt.finished_at.is_(None), AttemptPresence.restriction_id.is_not(None))
    if handles is not None:
        query = query.where(AttemptPresence.restriction_id.in_(handles))
    rows = db.session.execute(query).all()
    db.session.rollback()
    return [{'id': handle, 'user_id': user_id} for handle, user_id in rows]


def reconcile(bindings):
    if not bindings and not config.GEEKEXAM_COURSE_ACCESS_SECRET:
        return
    try:
        for start in range(0, len(bindings), BATCH_SIZE):
            sync(active=bindings[start:start + BATCH_SIZE])
        stale = sync(reconcile=True)['stale']
        if stale:
            live = {row['id'] for row in active_bindings(stale)}
            orphaned = [handle for handle in stale if handle not in live]
            if orphaned:
                sync(release_stale=orphaned)
    except CourseAccessUnavailable as error:
        logger.warning('Course material reconciliation will retry: %s', error)
