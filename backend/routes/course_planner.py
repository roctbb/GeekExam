"""Read-only, bounded content catalog for the course planner."""
import base64
import hashlib
import json
from functools import wraps

import jwt
from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import func
from sqlalchemy.orm import load_only

from config import COURSE_PLANNER_SECRET, FRONTEND_URL
from models import db, User, Test, Variant, Question

planner_bp = Blueprint('course_planner', __name__, url_prefix='/integrations/course-planner/v1')


def failure(code, message, status):
    return jsonify({'code': code, 'message': message}), status


def planner_required(fn):
    @wraps(fn)
    def decorated(*args, **kwargs):
        secret = current_app.config.get('COURSE_PLANNER_SECRET') or COURSE_PLANNER_SECRET
        if not secret:
            return failure('integration_not_configured', 'Integration is not configured', 503)
        try:
            auth = request.headers.get('Authorization', '')
            if not auth.startswith('Bearer '):
                raise ValueError('missing bearer')
            claims = jwt.decode(auth[7:], secret, algorithms=['HS256'], audience='geekexam', issuer='codingprojects',
                                options={'require': ['sub', 'iat', 'exp', 'purpose', 'scope']})
            needed = 'content:read' if request.path.endswith('/detail') else 'catalog:read'
            if claims['purpose'] != 'course-planner' or needed not in set(claims['scope'].split()):
                raise ValueError('invalid purpose or scope')
            if type(claims['iat']) is not int or type(claims['exp']) is not int or not 0 < claims['exp'] - claims['iat'] <= 60:
                raise ValueError('invalid lifetime')
            if not str(claims['sub']).isdigit() or len(str(claims['sub'])) > 18:
                raise ValueError('invalid subject')
        except (jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError):
            return failure('integration_unauthorized', 'Unauthorized', 401)
        actor = db.session.get(User, int(claims['sub']))
        if not actor or actor.role not in ('teacher', 'admin'):
            return failure('access_denied', 'Forbidden', 403)
        g.planner_actor = actor
        return fn(*args, **kwargs)
    return decorated


def manifest_data():
    return {'protocol_version': '1', 'provider_key': 'geekexam', 'display_name': 'GeekExam',
            'resource_types': [{'key': 'test', 'label': 'Тест', 'capabilities': {'children': False, 'components': False, 'course_deadline': 'planner'}}],
            'pagination': {'mode': 'cursor', 'default_limit': 25, 'max_limit': 50},
            'search': {'server_side': True, 'fields': ['title', 'description']}}


@planner_bp.get('/manifest')
@planner_required
def manifest():
    return jsonify(manifest_data())


def cards(rows):
    ids = [row.id for row in rows]
    variant_points = db.session.query(Variant.test_id.label('test_id'), func.sum(Question.max_points).label('points'))\
        .join(Question, Question.variant_id == Variant.id).filter(Variant.test_id.in_(ids), Variant.archived.is_(False)).group_by(Variant.id, Variant.test_id).subquery()
    maxima = dict(db.session.query(variant_points.c.test_id, func.max(variant_points.c.points)).group_by(variant_points.c.test_id).all()) if ids else {}
    result = []
    for row in rows:
        metadata = {'duration_minutes': row.time_limit, 'points': {'value': maxima.get(row.id, 0), 'unit': 'geekexam.points'}}
        result.append({'external_id': str(row.id), 'type': 'test', 'type_label': 'Тест', 'title': row.title,
                       'description': (row.description or '')[:1000], 'open_url': FRONTEND_URL.rstrip('/') + '/admin/tests/' + str(row.id),
                       'source_revision': (row.updated_at or row.created_at).isoformat(),
                       'source_state': 'active' if row.is_active else 'draft', 'public_metadata': metadata})
    return result


def base_query():
    return Test.query.options(load_only(Test.id, Test.title, Test.description, Test.time_limit, Test.is_active, Test.updated_at, Test.created_at))


@planner_bp.get('/resources')
@planner_required
def resources():
    kind = request.args.get('type', '')
    query = request.args.get('query', '').strip()
    if kind not in ('', 'test') or len(query) > 200:
        return failure('invalid_filter', 'Invalid type or query', 422)
    try:
        limit = int(request.args.get('limit', 25))
        if not 1 <= limit <= 50:
            raise ValueError()
    except (TypeError, ValueError):
        return failure('invalid_filter', 'Limit must be between 1 and 50', 422)
    signature = hashlib.sha256(json.dumps([str(g.planner_actor.id), query, kind], ensure_ascii=False).encode()).hexdigest()
    after = 0
    cursor = request.args.get('cursor')
    if cursor:
        try:
            if len(cursor) > 4096:
                raise ValueError()
            data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            if data['signature'] != signature or type(data['after']) is not int or not 0 <= data['after'] < 10**18:
                raise ValueError()
            after = data['after']
        except (ValueError, KeyError, TypeError):
            return failure('cursor_expired', 'Refresh the catalog from the first page', 409)
    rows_query = base_query().filter(Test.id > after)
    if query:
        escaped = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        rows_query = rows_query.filter(db.or_(Test.title.ilike('%' + escaped + '%', escape='\\'), Test.description.ilike('%' + escaped + '%', escape='\\')))
    rows = rows_query.order_by(Test.id).limit(limit + 1).all()
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = base64.urlsafe_b64encode(json.dumps({'signature': signature, 'after': rows[-1].id}).encode()).decode() if more else None
    return jsonify({'protocol_version': '1', 'provider_key': 'geekexam', 'items': cards(rows),
                    'page': {'has_more': more, 'next_cursor': next_cursor, 'total_count': None}})


@planner_bp.get('/resources/detail')
@planner_required
def detail():
    external_id = request.args.get('external_id', '')
    if request.args.get('type') != 'test' or not external_id.isdigit() or len(external_id) > 18:
        return failure('resource_not_found', 'Material not found', 404)
    row = base_query().filter(Test.id == int(external_id)).first()
    if not row:
        return failure('resource_not_found', 'Material not found', 404)
    return jsonify(cards([row])[0])
