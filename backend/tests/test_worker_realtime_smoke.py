"""Optional real Redis + Gunicorn check of cross-process worker events."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from threading import Event
import time

from flask import Flask
import pytest
import redis
import socketio


def free_port():
    with socket.socket() as connection:
        connection.bind(('127.0.0.1', 0))
        return connection.getsockname()[1]


@pytest.mark.skipif(not shutil.which('redis-server'), reason='redis-server is not installed')
def test_worker_event_reaches_an_authenticated_http_socket_client(tmp_path):
    root = Path(__file__).resolve().parents[1]
    redis_port, http_port = free_port(), free_port()
    redis_url = f'redis://127.0.0.1:{redis_port}/0'
    env = {**os.environ, 'CONNECTION_STRING': 'sqlite://', 'SECRET_KEY': 'memory-realtime-test',
           'REDIS_URL': redis_url, 'CELERY_BROKER': redis_url,
           'SOCKETIO_CHANNEL': 'memory-real-smoke', 'SOCKETIO_USE_MESSAGE_QUEUE': 'true'}
    processes = []
    client = socketio.Client(reconnection=False)
    with (tmp_path / 'services.log').open('w+') as log:
        try:
            processes.append(subprocess.Popen(['redis-server', '--bind', '127.0.0.1',
                '--port', str(redis_port), '--save', '', '--appendonly', 'no',
                '--dir', str(tmp_path)], stdout=log, stderr=log))
            cache = redis.Redis.from_url(redis_url)
            for _ in range(100):
                try:
                    if cache.ping():
                        break
                except redis.ConnectionError:
                    time.sleep(.05)
            else:
                pytest.fail('Temporary Redis did not start')
            processes.append(subprocess.Popen([sys.executable, '-m', 'gunicorn',
                '--bind', f'127.0.0.1:{http_port}', '--worker-class', 'eventlet',
                '--workers', '1', 'app:app'], cwd=root, env=env, stdout=log, stderr=log))
            session_app = Flask('cookie')
            session_app.secret_key = env['SECRET_KEY']
            cookie = session_app.session_interface.get_signing_serializer(session_app).dumps(
                {'user_id': 1, 'role': 'student'})
            ready = Event()
            received = []
            @client.on('memory_smoke')
            def receive(value):
                received.append(value)
                ready.set()
            for _ in range(100):
                try:
                    client.connect(f'http://127.0.0.1:{http_port}',
                        headers={'Cookie': f'session={cookie}'}, transports=['websocket'])
                    break
                except socketio.exceptions.ConnectionError:
                    if processes[-1].poll() is not None:
                        break
                    time.sleep(.05)
            assert client.connected, 'Temporary Gunicorn did not start'
            assert client.call('join', {'room': 'user_1'}, timeout=5) == {'status': 'joined'}
            sent = subprocess.run([sys.executable, '-c', '''
from realtime import socketio
socketio.emit('memory_smoke', {'ok': True}, room='user_1')
'''], cwd=root, env=env, capture_output=True, text=True, timeout=15)
            assert sent.returncode == 0, sent.stderr
            assert ready.wait(5), 'Worker event did not reach the HTTP client'
            assert received == [{'ok': True}]
        except Exception:
            log.flush()
            log.seek(0)
            print(log.read())
            raise
        finally:
            if client.connected:
                client.disconnect()
            for process in reversed(processes):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
