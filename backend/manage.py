import os
from flask import Flask
from flask_migrate import Migrate
from flask_socketio import SocketIO
from models import db
from config import CONNECTION_STRING, SECRET_KEY, REDIS_URL

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = CONNECTION_STRING
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = SECRET_KEY
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['MAX_CONTENT_LENGTH'] = 53 * 1024 * 1024

db.init_app(app)
import execution_models  # Register the complete metadata for Flask-Migrate.
import presence_models
migrate = Migrate(app, db)

# Celery workers emit Socket.IO events from separate processes.
# Use Redis message queue by default so events reach connected clients.
_use_mq = os.getenv('SOCKETIO_USE_MESSAGE_QUEUE', 'true').lower() == 'true'
_mq = REDIS_URL if _use_mq else None
socketio = SocketIO(app, message_queue=_mq, channel=os.getenv('SOCKETIO_CHANNEL', 'geekexam_socketio'),
                    cors_allowed_origins='*', async_mode='eventlet')
