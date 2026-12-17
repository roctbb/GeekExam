"""Durable recording spool and upload outbox. No media is stored in PostgreSQL."""
from datetime import datetime
from uuid import uuid4
from models import db


class ScreenSession(db.Model):
    __tablename__ = 'screen_sessions'
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid4()))
    test_id = db.Column(db.Integer, db.ForeignKey('tests.id', ondelete='SET NULL'), index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    attempt_id = db.Column(db.Integer, db.ForeignKey('attempts.id', ondelete='SET NULL'), index=True)
    token_digest = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    last_frame_at = db.Column(db.DateTime)
    stopped_at = db.Column(db.DateTime)
    admission = db.Column(db.JSON)
    candidate = db.Column(db.JSON)
    proof_id = db.Column(db.String(36))
    config_version = db.Column(db.Integer, nullable=False)


class ScreenFrame(db.Model):
    __tablename__ = 'screen_frames'
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid4()))
    session_id = db.Column(db.String(36), db.ForeignKey('screen_sessions.id', ondelete='CASCADE'), nullable=False, index=True)
    received_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    video_ms = db.Column(db.Integer)  # NULL denotes a standalone WebP.
    size = db.Column(db.Integer, nullable=False)
    uploaded = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false(), index=True)


class PauseAction(db.Model):
    __tablename__ = 'attempt_pause_actions'
    id = db.Column(db.Integer, primary_key=True)
    attempt_id = db.Column(db.Integer, db.ForeignKey('attempts.id', ondelete='CASCADE'), nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    scope = db.Column(db.String(12), nullable=False)
    paused = db.Column(db.Boolean, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
