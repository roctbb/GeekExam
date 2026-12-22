from flask_sqlalchemy import SQLAlchemy
from datetime import datetime

db = SQLAlchemy()


class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    name = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(50), nullable=False)
    last_login = db.Column(db.DateTime, default=datetime.utcnow)


class TestGroup(db.Model):
    __tablename__ = 'test_groups'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)

    tests = db.relationship('Test', back_populates='group', passive_deletes=True)


class Test(db.Model):
    __tablename__ = 'tests'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    instructions = db.Column(db.Text, nullable=True)
    code = db.Column(db.String(50), unique=True, nullable=True)
    time_limit = db.Column(db.Integer, nullable=True)
    practice_mode = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    is_active = db.Column(db.Boolean, default=False, nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    source_json = db.deferred(db.Column(db.Text, nullable=True))
    group_id = db.Column(db.Integer, db.ForeignKey('test_groups.id', ondelete='SET NULL'), nullable=True, index=True)

    group = db.relationship('TestGroup', back_populates='tests')
    variants = db.relationship('Variant', backref='test', cascade='all, delete-orphan', order_by='Variant.order')
    activated_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'))
    attempts_paused = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    creator = db.relationship('User', foreign_keys=[created_by], backref='tests')

    @property
    def current_variants(self):
        return [variant for variant in self.variants if not variant.archived]


class Variant(db.Model):
    __tablename__ = 'variants'
    id = db.Column(db.Integer, primary_key=True)
    test_id = db.Column(db.Integer, db.ForeignKey('tests.id'), nullable=False)
    title = db.Column(db.String(255), nullable=False)
    order = db.Column(db.Integer, default=0)

    archived = db.Column(db.Boolean, nullable=False, server_default=db.false())
    revision = db.Column(db.Integer, nullable=False, server_default='1')

    questions = db.relationship('Question', backref='variant', cascade='all, delete-orphan', order_by='Question.order')


class Question(db.Model):
    __tablename__ = 'questions'
    id = db.Column(db.Integer, primary_key=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('variants.id'), nullable=False)
    order = db.Column(db.Integer, default=0)
    type = db.Column(db.String(50), nullable=False)
    title = db.Column(db.String(255), nullable=False)
    body = db.Column(db.Text, nullable=True)
    max_points = db.Column(db.Integer, nullable=False)
    check_type = db.Column(db.String(50), nullable=False)
    check_config = db.deferred(db.Column(db.JSON, nullable=True))
    delivery_config = db.Column(db.JSON, nullable=True)
    ui_config = db.Column(db.JSON, nullable=True)
    allow_intermediate_check = db.Column(db.Boolean, default=False, nullable=False)


SUBMISSION_KEYS = ('lang', 'allowed_languages', 'submission_modes', 'allowed_extensions',
                   'entrypoint', 'max_files', 'max_file_bytes', 'max_total_bytes')


@db.event.listens_for(Question.check_config, 'set')
def project_question_config(question, value, old_value, initiator):
    # Hot reads never need to deserialize private fixtures or checker code.
    config = value if isinstance(value, dict) else {}
    question.delivery_config = {k: config[k] for k in (*SUBMISSION_KEYS, 'score_step') if k in config}


class Attempt(db.Model):
    __tablename__ = 'attempts'
    __table_args__ = (db.UniqueConstraint('user_id', 'variant_id', name='uq_user_variant'),)

    id = db.Column(db.Integer, primary_key=True)
    test_id = db.Column(db.Integer, db.ForeignKey('tests.id'), nullable=False)
    variant_id = db.Column(db.Integer, db.ForeignKey('variants.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    practice_mode = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    manual_paused = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    paused_at = db.Column(db.DateTime)
    paused_seconds = db.Column(db.Float, nullable=False, default=0, server_default='0')
    recording_required = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    screen_session_id = db.Column(db.String(36))
    finished_at = db.Column(db.DateTime, nullable=True)
    is_checked = db.Column(db.Boolean, default=False, nullable=False)
    total_points = db.Column(db.Float(precision=53), nullable=True)
    max_points = db.Column(db.Integer, nullable=False)

    test = db.relationship('Test', backref='attempts')
    variant = db.relationship('Variant', backref='attempts')
    user = db.relationship('User', backref='attempts')
    answers = db.relationship('Answer', backref='attempt', cascade='all, delete-orphan', passive_deletes=True)


class Answer(db.Model):
    __tablename__ = 'answers'
    id = db.Column(db.Integer, primary_key=True)
    attempt_id = db.Column(db.Integer, db.ForeignKey('attempts.id', ondelete='CASCADE'), nullable=False)
    question_id = db.Column(db.Integer, db.ForeignKey('questions.id'), nullable=False)
    value = db.Column(db.JSON, nullable=True)
    points = db.Column(db.Float(precision=53), nullable=True)
    check_state = db.Column(db.String(20), default='pending', nullable=False)
    check_comment = db.Column(db.Text, nullable=True)
    value_revision = db.Column(db.Integer, nullable=False, server_default='0')
    versioned_writes = db.Column(db.Boolean, nullable=False, server_default=db.false())
    check_request_id = db.Column(db.String(36), nullable=True)
    latest_execution_id = db.Column(db.String(36), nullable=True)
    precheck_last = db.deferred(db.Column(db.JSON, nullable=True))
    precheck_best = db.deferred(db.Column(db.JSON, nullable=True))
    credited_check = db.deferred(db.Column(db.JSON, nullable=True))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    question = db.relationship('Question', backref='answers')


class GradeAction(db.Model):
    __tablename__ = 'grade_actions'
    id = db.Column(db.Integer, primary_key=True)
    answer_id = db.Column(db.Integer, db.ForeignKey('answers.id', ondelete='CASCADE'), index=True, nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    action = db.Column(db.String(16), nullable=False)
    previous_points = db.Column(db.Float(precision=53))
    points = db.Column(db.Float(precision=53))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    @classmethod
    def record(cls, answer, teacher_id, action, points=None):
        db.session.add(cls(answer_id=answer.id, teacher_id=teacher_id, action=action,
                           previous_points=answer.points, points=points))
