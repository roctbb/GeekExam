"""A Redis publisher for workers; manage attaches this instance to HTTP only."""
import os
from flask_socketio import SocketIO
from config import REDIS_URL

use_message_queue = os.getenv('SOCKETIO_USE_MESSAGE_QUEUE', 'true').lower() == 'true'
message_queue = REDIS_URL if use_message_queue else None
channel = os.getenv('SOCKETIO_CHANNEL', 'geekexam_socketio')
socketio = SocketIO()
socketio.init_app(None, message_queue=message_queue, channel=channel, async_mode='threading')
