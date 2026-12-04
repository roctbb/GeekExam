from application import app, db, migrate
from realtime import channel, message_queue, socketio

socketio.init_app(app, message_queue=message_queue, channel=channel,
                 cors_allowed_origins='*', async_mode='eventlet')
