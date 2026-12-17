"""Report server costs per route without logging student or request data."""
from time import perf_counter
from flask import g, has_request_context, request
from sqlalchemy import event


def install(app, db):
    @app.before_request
    def begin():
        g.api_started = perf_counter()
        g.query_count = 0
        g.sql_ms = 0.0

    def before_sql(conn, cursor, statement, params, context, many):
        if has_request_context() and hasattr(g, 'api_started'):
            context.exam_started = perf_counter()
            g.query_count += 1

    def after_sql(conn, cursor, statement, params, context, many):
        if hasattr(context, 'exam_started'):
            g.sql_ms += (perf_counter() - context.exam_started) * 1000

    with app.app_context():
        event.listen(db.engine, 'before_cursor_execute', before_sql)
        event.listen(db.engine, 'after_cursor_execute', after_sql)

    @app.after_request
    def timing(response):
        if not hasattr(g, 'api_started') or not request.path.startswith('/api/'):
            return response
        elapsed = (perf_counter() - g.api_started) * 1000
        response.headers.add('Server-Timing', f'api;dur={elapsed:.1f}, sql;dur={g.sql_ms:.1f};desc="{g.query_count} queries"')
        if elapsed >= 500 or g.query_count >= 30:
            app.logger.warning('slow_api route=%s method=%s status=%s ms=%.1f sql_ms=%.1f queries=%d',
                           request.url_rule.rule if request.url_rule else 'unknown', request.method,
                           response.status_code, elapsed, g.sql_ms, g.query_count)
        return response
