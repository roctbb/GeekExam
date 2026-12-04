"""Check worker initialization in a fresh interpreter, independent of HTTP tests."""
import os
from pathlib import Path
import subprocess
import sys


def test_worker_tasks_do_not_initialize_the_web_socket_server():
    result = subprocess.run([sys.executable, '-c', '''
import sys
from celery_app import celery
celery.loader.import_default_modules()
from application import app
from realtime import socketio
assert 'manage' not in sys.modules
assert 'eventlet' not in sys.modules
assert socketio.server.async_mode == 'threading'
assert 'socketio' not in app.extensions
socketio.emit('worker_probe', {'ok': True})
'''], cwd=Path(__file__).resolve().parents[1], env={**os.environ,
        'CONNECTION_STRING': 'sqlite://', 'SOCKETIO_USE_MESSAGE_QUEUE': 'false'},
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_http_initialization_replaces_the_write_only_publisher_with_a_subscriber():
    result = subprocess.run([sys.executable, '-c', '''
from realtime import socketio
assert socketio.server.manager.write_only
from manage import app, socketio
assert app.extensions['socketio'] is socketio
assert not socketio.server.manager.write_only
assert socketio.server.manager.channel == 'memory-check-channel'
assert socketio.server.async_mode == 'eventlet'
'''], cwd=Path(__file__).resolve().parents[1], env={**os.environ,
        'CONNECTION_STRING': 'sqlite://', 'SOCKETIO_USE_MESSAGE_QUEUE': 'true',
        'SOCKETIO_CHANNEL': 'memory-check-channel'},
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
