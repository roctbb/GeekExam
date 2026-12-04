"""Database application shared by HTTP and task processes, without a socket server."""
from flask import Flask
from flask_migrate import Migrate

from config import CONNECTION_STRING, SECRET_KEY
from models import db

app = Flask(__name__)
app.config.update(
    SQLALCHEMY_DATABASE_URI=CONNECTION_STRING,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SECRET_KEY=SECRET_KEY,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_HTTPONLY=True,
    MAX_CONTENT_LENGTH=53 * 1024 * 1024,
)
db.init_app(app)
import execution_models  # noqa: E402,F401: register migration metadata
import presence_models  # noqa: E402,F401
import recording_models  # noqa: E402,F401
migrate = Migrate(app, db)
