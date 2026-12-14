from sqlalchemy import UniqueConstraint
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

DEFAULT_WEIGHTS = {
    'urgency': 18, 'importance': 9, 'coefficient': 6, 'grades': 7,
    'mastery': 14, 'volume': 12, 'pace': 5, 'difficulty': 5,
    'review': 5, 'capacity': 5, 'focus': 4, 'overdue': 5, 'goal': 5,
}


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    timezone = db.Column(db.String(80), nullable=False, default='Asia/Tehran')
    grade = db.Column(db.Integer)
    background = db.Column(db.String(180), nullable=False, default='')
    goal = db.Column(db.String(300), nullable=False, default='')
    start_minute = db.Column(db.Integer, nullable=False, default=540)
    end_minute = db.Column(db.Integer, nullable=False, default=1140)
    daily_limit = db.Column(db.Integer, nullable=False, default=120)
    focus_minute = db.Column(db.Integer, nullable=False, default=600)
    session_minutes = db.Column(db.Integer, nullable=False, default=25)
    break_minutes = db.Column(db.Integer, nullable=False, default=5)
    reserve_minutes = db.Column(db.Integer, nullable=False, default=15)
    weights = db.Column(db.JSON, nullable=False, default=lambda: DEFAULT_WEIGHTS.copy())
    revision = db.Column(db.Integer, nullable=False, default=0)


class DashboardPhoto(db.Model):
    user_id = db.Column(db.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
    image = db.Column(db.LargeBinary, nullable=False)


def owner_column():
    return db.Column(db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)


class Course(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    name = db.Column(db.String(80), nullable=False)
    teacher = db.Column(db.String(80), nullable=False, default='')
    resource = db.Column(db.String(300), nullable=False, default='')
    importance = db.Column(db.Integer, nullable=False)
    coefficient = db.Column(db.Integer, nullable=False)
    target_grade = db.Column(db.Float, nullable=False)
    goal_alignment = db.Column(db.Integer, nullable=False)
    archived = db.Column(db.Boolean, nullable=False, default=False)
    topics = db.relationship('Topic', order_by='Topic.id', lazy='selectin')
    tasks = db.relationship('Task', order_by='Task.due', lazy='selectin', back_populates='course')


class PracticeAttempt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    course_id = db.Column(db.ForeignKey('course.id', ondelete='CASCADE'), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    kind = db.Column(db.String(25), nullable=False)
    grade = db.Column(db.Integer)
    minutes = db.Column(db.Integer, nullable=False)
    questions = db.Column(db.JSON, nullable=False)
    results = db.Column(db.JSON(none_as_null=True))


class Topic(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    course_id = db.Column(db.ForeignKey('course.id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    mastery = db.Column(db.Integer, nullable=False)
    difficulty = db.Column(db.Integer, nullable=False)
    estimate = db.Column(db.Integer, nullable=False)


class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    course_id = db.Column(db.ForeignKey('course.id', ondelete='CASCADE'), nullable=False, index=True)
    topic_id = db.Column(db.ForeignKey('topic.id', ondelete='SET NULL'))
    name = db.Column(db.String(100), nullable=False)
    kind = db.Column(db.String(12), nullable=False)
    due = db.Column(db.Date, nullable=False)
    estimate = db.Column(db.Integer, nullable=False)
    done = db.Column(db.Boolean, nullable=False, default=False)
    grade = db.Column(db.Float)
    topic = db.relationship('Topic')
    course = db.relationship('Course', back_populates='tasks')
    reminder = db.relationship('HomeworkReminder', uselist=False)


class HomeworkReminder(db.Model):
    task_id = db.Column(db.ForeignKey('task.id', ondelete='CASCADE'), primary_key=True)
    user_id = owner_column()
    lead_days = db.Column(db.Integer, nullable=False, default=1)
    start_minute = db.Column(db.Integer, nullable=False, default=1080)
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    note = db.Column(db.String(600), nullable=False, default='')


class Commitment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    name = db.Column(db.String(100), nullable=False)
    day = db.Column(db.Date, nullable=False)
    start_minute = db.Column(db.Integer, nullable=False)
    end_minute = db.Column(db.Integer, nullable=False)
    weekly = db.Column(db.Boolean, nullable=False, default=False)


class CalendarEntry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    day = db.Column(db.Date, nullable=False, index=True)
    title = db.Column(db.String(100), nullable=False)
    note = db.Column(db.String(1000), nullable=False, default='')
    start_minute = db.Column(db.Integer)
    end_minute = db.Column(db.Integer)
    course_id = db.Column(db.ForeignKey('course.id', ondelete='SET NULL'))
    course = db.relationship('Course')


class RestDay(db.Model):
    __table_args__ = (UniqueConstraint('user_id', 'day'),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    day = db.Column(db.Date, nullable=False)


class WeeklyRest(db.Model):
    user_id = db.Column(db.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
    weekdays = db.Column(db.JSON, nullable=False, default=list)


class Plan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    start_day = db.Column(db.Date, nullable=False)
    end_day = db.Column(db.Date, nullable=False)
    revision = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(14), nullable=False, default='draft')
    unallocated = db.Column(db.JSON, nullable=False, default=list)
    items = db.relationship(
        'PlanItem', order_by='(PlanItem.day, PlanItem.start_minute)', lazy='selectin',
    )


class PlanItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    plan_id = db.Column(db.ForeignKey('plan.id', ondelete='CASCADE'), nullable=False, index=True)
    course_id = db.Column(db.ForeignKey('course.id', ondelete='CASCADE'), nullable=False)
    topic_id = db.Column(db.ForeignKey('topic.id', ondelete='SET NULL'))
    task_id = db.Column(db.ForeignKey('task.id', ondelete='SET NULL'))
    label = db.Column(db.String(180), nullable=False)
    day = db.Column(db.Date, nullable=False)
    start_minute = db.Column(db.Integer, nullable=False)
    minutes = db.Column(db.Integer, nullable=False)
    score = db.Column(db.Float, nullable=False)
    due = db.Column(db.Date)
    release = db.Column(db.Date, nullable=False)
    retired = db.Column(db.Boolean, nullable=False, default=False)
    course = db.relationship('Course')
    outcome = db.relationship('Activity', uselist=False, back_populates='item')


class Activity(db.Model):
    __table_args__ = (UniqueConstraint('item_id'),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = owner_column()
    course_id = db.Column(db.ForeignKey('course.id', ondelete='CASCADE'), nullable=False)
    topic_id = db.Column(db.ForeignKey('topic.id', ondelete='SET NULL'))
    task_id = db.Column(db.ForeignKey('task.id', ondelete='SET NULL'))
    item_id = db.Column(db.ForeignKey('plan_item.id', ondelete='SET NULL'))
    day = db.Column(db.Date, nullable=False, index=True)
    start_minute = db.Column(db.Integer, nullable=False)
    minutes = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(12), nullable=False)
    focus = db.Column(db.Integer)
    energy = db.Column(db.Integer)
    mastery = db.Column(db.Integer)
    note = db.Column(db.String(400), nullable=False, default='')
    course = db.relationship('Course')
    topic = db.relationship('Topic')
    task = db.relationship('Task')
    item = db.relationship('PlanItem', back_populates='outcome')
    timing = db.relationship('StudyTiming', uselist=False, lazy='selectin')


class StudyTimer(db.Model):
    user_id = db.Column(db.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
    token = db.Column(db.String(32), nullable=False)
    course_id = db.Column(db.ForeignKey('course.id', ondelete='CASCADE'), nullable=False)
    topic_id = db.Column(db.ForeignKey('topic.id', ondelete='SET NULL'))
    started_at = db.Column(db.BigInteger, nullable=False)
    running_since = db.Column(db.BigInteger)
    elapsed_seconds = db.Column(db.Integer, nullable=False, default=0)
    timezone = db.Column(db.String(80), nullable=False)
    course = db.relationship('Course')
    topic = db.relationship('Topic')


class StudyTiming(db.Model):
    activity_id = db.Column(db.ForeignKey('activity.id', ondelete='CASCADE'), primary_key=True)
    user_id = owner_column()
    seconds = db.Column(db.Integer, nullable=False)
