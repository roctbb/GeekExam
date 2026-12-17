import eventlet
eventlet.monkey_patch()

from manage import app, socketio, db
import request_timing
from routes.auth import auth_bp
from routes.tests import tests_bp
from routes.attempts import attempts_bp
from routes.answers import answers_bp
from routes.course_planner import planner_bp
from routes.executor import executor_bp
from routes.presence import presence_bp
from routes.recordings import recordings_bp
import routes.presence_auto  # Register automatic binding before blueprint setup.
from socket_events import register_socket_handlers

request_timing.install(app, db)
app.register_blueprint(auth_bp)
app.register_blueprint(tests_bp)
app.register_blueprint(attempts_bp)
app.register_blueprint(answers_bp)
app.register_blueprint(executor_bp)
app.register_blueprint(presence_bp)
app.register_blueprint(recordings_bp)
app.register_blueprint(planner_bp)
app.register_blueprint(planner_bp, url_prefix='/api/integrations/course-planner/v1', name='course_planner_api')


register_socket_handlers(socketio)


if __name__ == '__main__':
    from config import PORT, DEBUG
    socketio.run(app, host='0.0.0.0', port=PORT, debug=DEBUG, allow_unsafe_werkzeug=True)
