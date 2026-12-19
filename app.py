import os
import subprocess
import sys


def _use_project_venv():
    """Always run with the project's virtualenv when it exists."""
    if os.environ.get('YAR_VENV_ACTIVE') == '1':
        return
    root = os.path.dirname(os.path.abspath(__file__))
    venv = os.path.join(
        root, '.venv', 'Scripts' if os.name == 'nt' else 'bin', 'python.exe' if os.name == 'nt' else 'python',
    )
    if not os.path.exists(venv):
        return
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(os.path.abspath(venv)):
        return
    env = dict(os.environ, YAR_VENV_ACTIVE='1')
    code = subprocess.call([venv, *sys.argv], env=env)
    if code and sys.stdin and sys.stdin.isatty():
        try:
            input('برای بستن پنجره Enter بزنید...')
        except EOFError:
            pass
    raise SystemExit(code)


_use_project_venv()

import json
import re
import secrets
from base64 import b64encode
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from io import BytesIO
from math import ceil
from pathlib import Path
from random import SystemRandom
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import jdatetime
from flask import (
    Flask, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file,
    session, url_for,
)
from flask_wtf.csrf import CSRFProtect
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import delete, event, inspect as sa_inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload
from werkzeug.security import check_password_hash, generate_password_hash

from analytics import exam_readiness, rate_plan
from backup import BackupError, restore_backup
from icons import ICONS
from models import (
    Activity, CalendarEntry, Commitment, Course, DashboardPhoto, DEFAULT_WEIGHTS, HomeworkReminder,
    Plan, PlanItem, PracticeAttempt, RestDay, StudyTimer, StudyTiming, Task, Topic, User, WeeklyRest, db,
)
from planner import FACTOR_NAMES, available_slots, focus_hour, make_work, minutes_now, solve, windows
from question_sources import SourceUnavailable, konkur_questions, web_questions
from practice import (
    GRADE_NAMES, TOPICS, detect_grade, generated_questions, grade_answer, recommend_topic, text_questions,
)


class InvalidInput(ValueError):
    pass


STATUSES = {'done': 'انجام‌شده', 'partial': 'ناتمام', 'missed': 'انجام‌نشده'}
ATTEMPT_KINDS = {'text': 'جای‌خالی از متن درس', 'konkur': 'بانک سؤال کنکور ۱۴۰۴', 'web': 'سؤال تازه از وب'}
WEEKDAYS = ('دوشنبه', 'سه‌شنبه', 'چهارشنبه', 'پنجشنبه', 'جمعه', 'شنبه', 'یکشنبه')
HORIZONS = {'day': 1, 'week': 7, 'month': 30}
MIN_PASSWORD_LENGTH = 6
PHOTO_LIMIT = 8 * 1024 * 1024
IMPORT_LIMIT = 16 * 1024 * 1024
FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
ASCII_DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫', '01234567890123456789.')
JALALI_MONTHS = (
    'فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
    'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند',
)
CALENDAR_MIN = date(1900, 1, 1)
CALENDAR_MAX = date(2200, 12, 31)
GRADE_GROUPS = (
    ('ابتدایی', tuple((index, f'پایهٔ {name}') for index, name in enumerate(GRADE_NAMES[:6], 1))),
    ('متوسطهٔ اول', tuple((index, f'پایهٔ {name}') for index, name in enumerate(GRADE_NAMES[6:9], 7))),
    ('متوسطهٔ دوم', tuple((index, f'پایهٔ {name}') for index, name in enumerate(GRADE_NAMES[9:12], 10))),
    ('دانشگاه', ((13, 'دانشگاه'),)),
)


def grade_label(value):
    for _, options in GRADE_GROUPS:
        for number, label in options:
            if number == value:
                return label
    return 'فضای شخصی'


def create_app(config=None):
    app = Flask(__name__)
    database_uri = os.environ.get('DATABASE_URL', 'sqlite:///zendegios.sqlite3')
    if database_uri.startswith(('postgres://', 'postgresql://')):
        database_uri = 'postgresql+psycopg://' + database_uri.split('://', 1)[1]
    app.config.from_mapping(
        SQLALCHEMY_DATABASE_URI=database_uri, SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.getenv('HTTPS_ONLY') == '1',
        MAX_CONTENT_LENGTH=64 * 1024, SECRET_KEY=os.getenv('SECRET_KEY'),
    )
    if config:
        app.config.update(config)
    if not app.config['SECRET_KEY']:
        if app.config['SESSION_COOKIE_SECURE'] or not app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:'):
            raise RuntimeError('Set SECRET_KEY before using PostgreSQL or HTTPS.')
        instance = Path(app.instance_path)
        instance.mkdir(parents=True, exist_ok=True)
        key_path = instance / 'session.key'
        try:
            with key_path.open('x', encoding='ascii') as key:
                key.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        app.config['SECRET_KEY'] = key_path.read_text(encoding='ascii').strip()
    db.init_app(app)
    with app.app_context():
        if db.engine.dialect.name == 'sqlite':
            @event.listens_for(db.engine, 'connect')
            def sqlite_foreign_keys(connection, _):
                connection.execute('PRAGMA foreign_keys=ON')
            db.create_all()
            columns = {column['name'] for column in sa_inspect(db.engine).get_columns(User.__tablename__)}
            if 'grade' not in columns:
                with db.engine.begin() as connection:
                    connection.execute(text('ALTER TABLE "user" ADD COLUMN grade INTEGER'))

    @app.cli.command('init-db')
    def init_db():
        db.create_all()
        print('Yar-e Zendegi schema initialized.')

    @app.before_request
    def load_user():
        if request.endpoint == 'dashboard_photo' and request.method == 'POST':
            request.max_content_length = PHOTO_LIMIT + 64 * 1024
        elif request.endpoint == 'import_data' and request.method == 'POST':
            request.max_content_length = IMPORT_LIMIT + 64 * 1024
        g.user = db.session.get(User, session['user_id']) if 'user_id' in session else None
        g.now = datetime.now(ZoneInfo(g.user.timezone if g.user else 'Asia/Tehran'))
        g.today = g.now.date()

    CSRFProtect(app)

    @app.after_request
    def response_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Frame-Options'] = 'DENY'
        if g.user or request.endpoint in {'login', 'register', 'logout'}:
            response.cache_control.no_store = True
        return response

    app.jinja_env.globals.update(
        statuses=STATUSES, factor_names=FACTOR_NAMES, horizons=HORIZONS,
        min_password_length=MIN_PASSWORD_LENGTH, weekdays=WEEKDAYS,
        calendar_min=CALENDAR_MIN, calendar_max=CALENDAR_MAX,
        icons=ICONS, grade_groups=GRADE_GROUPS, attempt_kinds=ATTEMPT_KINDS,
    )
    app.jinja_env.filters.update(
        fa=lambda value: str(value).translate(FA_DIGITS).replace('.', '٫') if value is not None else '—',
        clock=clock,
        dayname=lambda day: WEEKDAYS[day.weekday()],
        duration=lambda seconds: f'{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}',
        jalali_iso=jalali_iso,
        jalali_label=jalali_label,
        jalali_day=lambda value: str(jdatetime.date.fromgregorian(date=value).day).translate(FA_DIGITS),
        grade_label=grade_label,
        jalali_datetime=jalali_datetime,
    )

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error_page(error):
        if error.code == 413 and request.endpoint == 'dashboard_photo':
            flash('حجم تصویر باید حداکثر ۸ مگابایت باشد.', 'error')
            return redirect(url_for('dashboard', _anchor='dashboard-photo'))
        if error.code == 413 and request.endpoint == 'import_data':
            flash('حجم فایل پشتیبان باید حداکثر ۱۶ مگابایت باشد.', 'error')
            return redirect(url_for('settings', _anchor='account-data'))
        message = {
            400: 'درخواست معتبر نیست. صفحه را دوباره باز کنید.',
            404: 'این صفحه پیدا نشد.',
            413: 'حجم درخواست بیشتر از حد مجاز است.',
        }[error.code]
        return render_template('error.html', message=message), error.code

    register_routes(app)
    return app


def signed_in(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapped


def field(name, label, maximum=100, required=True):
    value = request.form.get(name, '').strip()
    if len(value) > maximum or (required and not value):
        raise InvalidInput(f'«{label}» را با حداکثر {maximum} نویسه وارد کنید.')
    return value


def number(name, label, low, high, *, optional=False, parser=int):
    value = request.form.get(name, '').strip().translate(ASCII_DIGITS)
    if optional and not value:
        return None
    try:
        result = parser(value)
    except ValueError:
        result = -1
    if not low <= result <= high:
        raise InvalidInput(f'«{label}» باید بین {low} و {high} باشد.')
    return result


def parse_date(value):
    normalized = value.strip().translate(ASCII_DIGITS)
    if '/' in normalized:
        parts = re.fullmatch(r'([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})', normalized)
        if not parts:
            raise ValueError('Invalid Jalali format')
        return jdatetime.date(*map(int, parts.groups())).togregorian()
    parts = re.fullmatch(r'(1[2-5][0-9]{2}|1600)-([0-9]{1,2})-([0-9]{1,2})', normalized)
    if parts:
        return jdatetime.date(*map(int, parts.groups())).togregorian()
    return date.fromisoformat(normalized)


def jalali_iso(value):
    day = jdatetime.date.fromgregorian(date=value)
    return f'{day.year:04}/{day.month:02}/{day.day:02}'


def jalali_label(value):
    day = jdatetime.date.fromgregorian(date=value)
    return f'{day.day} {JALALI_MONTHS[day.month - 1]} {day.year}'.translate(FA_DIGITS)


def jalali_datetime(value):
    if value is None:
        return '—'
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone(ZoneInfo(g.user.timezone if g.user else 'Asia/Tehran'))
    return f'{jalali_label(local.date())} · {local:%H:%M}'.translate(FA_DIGITS)


def calendar_day(name):
    try:
        return parse_date(request.form.get(name, ''))
    except ValueError as exc:
        raise InvalidInput('تاریخ شمسی معتبری مثل ۱۴۰۵/۰۹/۲۳ وارد کن.') from exc


def minute(name):
    value = request.form.get(name, '').translate(ASCII_DIGITS)
    try:
        parsed = datetime.strptime(value, '%H:%M')
    except ValueError as exc:
        raise InvalidInput('ساعت معتبر وارد کنید.') from exc
    return minutes_now(parsed)


def clock(value):
    return f'{value // 60:02}:{value % 60:02}'


def minutes_from_seconds(value):
    return value // 60 if value % 60 == 0 else round(value / 60, 2)


def records(model, **kwargs):
    return select(model).filter_by(user_id=g.user.id, **kwargs)


def owned(model, record_id, **kwargs):
    result = db.session.scalar(records(model, id=record_id, **kwargs))
    if result is None:
        abort(404)
    return result


def claim_revision():
    result = db.session.execute(
        update(User).where(User.id == g.user.id, User.revision == g.user.revision)
        .values(revision=User.revision + 1)
    )
    if result.rowcount != 1:
        raise InvalidInput('اطلاعات در صفحهٔ دیگری تغییر کرد. صفحه را بازخوانی و دوباره تلاش کنید.')


def commit_change():
    claim_revision()
    db.session.commit()


def studies():
    courses = db.session.scalars(records(Course, archived=False).order_by(Course.name)).all()
    logs = db.session.scalars(records(Activity).options(joinedload(Activity.item))).all()
    blocks, spent = capacity_snapshot()
    preferred = focus_hour(g.user, [log for log in logs if log.day >= g.today - timedelta(days=60)])
    capacity = sum(
        len(available_slots(g.user, blocks, day, g.now, preferred, spent[day]))
        for day in (g.today + timedelta(days=offset) for offset in range(7))
    ) * g.user.session_minutes
    jobs = make_work(g.user, courses, logs, g.today, capacity, preferred)
    return courses, logs, blocks, spent, preferred, jobs


def plan_items(start, end):
    return db.session.scalars(
        records(PlanItem, retired=False).join(Plan).where(
            Plan.status == 'approved', PlanItem.day.between(start, end),
        ).options(joinedload(PlanItem.outcome), joinedload(PlanItem.course)).order_by(
            PlanItem.day, PlanItem.start_minute,
        )
    ).all()


def has_started(day, start):
    return day < g.today or (day == g.today and start <= minutes_now(g.now))


def capacity_snapshot():
    blocks = db.session.scalars(records(Commitment)).all()
    spent = defaultdict(int)
    for day in db.session.scalars(select(RestDay.day).where(RestDay.user_id == g.user.id, RestDay.day >= g.today)):
        blocks.append(SimpleNamespace(day=day, start_minute=0, end_minute=1440, weekly=False))
    for weekday in weekly_rest_days():
        day = g.today + timedelta(days=(weekday - g.today.weekday()) % 7)
        blocks.append(SimpleNamespace(day=day, start_minute=0, end_minute=1440, weekly=True))
    entries = db.session.scalars(records(CalendarEntry).where(
        CalendarEntry.day >= g.today, CalendarEntry.start_minute.is_not(None),
    ))
    for entry in entries:
        blocks.append(SimpleNamespace(
            day=entry.day, start_minute=entry.start_minute, end_minute=entry.end_minute, weekly=False,
        ))
        left = max(entry.start_minute, minutes_now(g.now)) if entry.day == g.today else entry.start_minute
        spent[entry.day] += max(0, entry.end_minute - left)
    started = [item for item in plan_items(g.today, g.today) if has_started(item.day, item.start_minute)]
    independent = db.session.scalars(records(Activity, day=g.today, item_id=None)).all()
    spent[g.today] += sum(log.minutes for log in independent)
    for item in started:
        spent[g.today] += item.outcome.minutes if item.outcome and item.outcome.status == 'missed' else max(
            item.minutes, item.outcome.minutes if item.outcome else 0,
        )
        length = max(item.minutes, item.outcome.minutes if item.outcome else 0)
        blocks.append(SimpleNamespace(
            day=g.today, start_minute=item.start_minute, weekly=False,
            end_minute=item.start_minute + length + g.user.break_minutes,
        ))
    for log in independent:
        if log.minutes:
            blocks.append(SimpleNamespace(
                day=g.today, start_minute=log.start_minute, weekly=False, end_minute=log.start_minute + log.minutes,
            ))
    return blocks, spent


def weekly_rest_days():
    setting = db.session.get(WeeklyRest, g.user.id)
    return setting.weekdays if setting else []


def retire_on_rest_days(start, end, predicate):
    for item in plan_items(start, end):
        if predicate(item.day) and not item.outcome and not has_started(item.day, item.start_minute):
            item.retired = True


def form_change(target, action):
    try:
        action()
    except InvalidInput as exc:
        db.session.rollback()
        flash(str(exc), 'error')
    except IntegrityError:
        db.session.rollback()
        flash('این تغییر با دادهٔ ثبت‌شده تداخل دارد. صفحه را بازخوانی کنید.', 'error')
    return redirect(target)


def course_fields():
    return {
        'name': field('name', 'نام درس', 80), 'teacher': field('teacher', 'استاد', 80, False),
        'resource': field('resource', 'منبع', 300, False),
        'importance': number('importance', 'اهمیت', 0, 100),
        'coefficient': number('coefficient', 'ضریب', 1, 5),
        'target_grade': number('target_grade', 'نمرهٔ هدف', 0, 20, parser=float),
        'goal_alignment': number('goal_alignment', 'اولویت از نظر تو', 0, 100),
    }


def topic_fields():
    return {
        'name': field('name', 'نام مبحث'),
        'estimate': number('estimate', 'زمان مطالعه', 5, 7200),
        'mastery': number('mastery', 'تسلط', 0, 100),
        'difficulty': number('difficulty', 'سختی', 0, 100),
    }


def task_fields(course):
    kind = request.form.get('kind')
    if kind not in {'exam', 'assignment'}:
        raise InvalidInput('نوع فعالیت را مشخص کنید.')
    topic_id = number('topic_id', 'مبحث', 1, 2147483647, optional=True)
    if topic_id is not None:
        owned(Topic, topic_id, course_id=course.id)
    return {
        **task_basics(), 'kind': kind, 'topic_id': topic_id,
        'grade': number('grade', 'نمرهٔ واقعی', 0, 20, optional=True, parser=float),
        'done': 'done' in request.form,
    }


def task_basics():
    return {
        'name': field('name', 'عنوان'), 'due': calendar_day('due'),
        'estimate': number('estimate', 'زمان لازم', 5, 7200),
    }


def homework_tasks(*, pending_only=False):
    query = records(Task, kind='assignment').join(Course).where(Course.archived.is_(False))
    if pending_only:
        query = query.where(Task.done.is_(False))
    return db.session.scalars(
        query.options(joinedload(Task.reminder), joinedload(Task.course)).order_by(Task.due, Task.id),
    ).all()


def reminder_time(task):
    setting = task.reminder
    lead = setting.lead_days if setting else 1
    return date.fromordinal(max(1, task.due.toordinal() - lead)), setting.start_minute if setting else 1080


def due_reminders(tasks):
    now = (g.today, minutes_now(g.now))
    for task in tasks:
        if not task.done and (task.reminder is None or task.reminder.enabled):
            when = reminder_time(task)
            if when <= now:
                yield task, when


def retire_finished_homework(task):
    if task.kind != 'assignment' or not task.done:
        return
    for item in plan_items(g.today, date.max):
        if item.task_id == task.id and not item.outcome and not has_started(item.day, item.start_minute):
            item.retired = True


def save_values(model, values, record=None, **parents):
    if record is None:
        db.session.add(model(user_id=g.user.id, **parents, **values))
    else:
        for key, value in values.items():
            setattr(record, key, value)
        if model is Task:
            retire_finished_homework(record)
    commit_change()
    flash('تغییرات ذخیره شد.', 'success')


def register_routes(app):
    @app.get('/')
    def index():
        return send_file(Path(app.root_path) / 'plan.html')

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if g.user:
            return redirect(url_for('dashboard'))
        if request.method == 'POST':
            email = request.form.get('email', '').strip().lower()
            password = request.form.get('password', '')
            candidate = db.session.scalar(select(User).where(User.email == email)) if len(email) <= 254 else None
            if candidate and len(password) <= 128 and check_password_hash(candidate.password_hash, password):
                session.clear()
                session['user_id'] = candidate.id
                return redirect(url_for('dashboard'))
            flash('ایمیل یا گذرواژه درست نیست.', 'error')
        return render_template('auth.html', registering=False)

    @app.route('/register', methods=['GET', 'POST'])
    def register():
        if g.user:
            return redirect(url_for('dashboard'))
        if request.method == 'POST':
            try:
                name = field('name', 'نام', 80)
                email = field('email', 'ایمیل', 254).lower()
                password = request.form.get('password', '')
                grade = number('grade', 'مقطع تحصیلی', 1, 13, optional=True)
                if email.count('@') != 1 or not all(email.split('@')) or any(char.isspace() for char in email):
                    raise InvalidInput('ایمیل معتبر وارد کنید.')
                if not MIN_PASSWORD_LENGTH <= len(password) <= 128:
                    minimum = str(MIN_PASSWORD_LENGTH).translate(FA_DIGITS)
                    raise InvalidInput(f'گذرواژه باید بین {minimum} و ۱۲۸ نویسه باشد.')
                user = User(name=name, email=email, password_hash=generate_password_hash(password), grade=grade)
                db.session.add(user)
                db.session.commit()
                session.clear()
                session['user_id'] = user.id
                flash('حساب ساخته شد. بازهٔ آزاد و ظرفیت روزانه را بررسی کنید.', 'success')
                return redirect(url_for('settings'))
            except InvalidInput as exc:
                flash(str(exc), 'error')
            except IntegrityError:
                db.session.rollback()
                flash('امکان ساخت حساب با این ایمیل وجود ندارد.', 'error')
        return render_template('auth.html', registering=True)

    @app.post('/logout')
    @signed_in
    def logout():
        session.clear()
        return redirect(url_for('login'))

    @app.get('/dashboard')
    @signed_in
    def dashboard():
        courses, logs, _, _, _, jobs = studies()
        today_items = plan_items(g.today, g.today)
        week_start = g.today - timedelta(days=6)
        week = [week_start + timedelta(days=offset) for offset in range(7)]
        actual = defaultdict(int)
        for log in logs:
            if log.minutes:
                actual[log.day] += log.timing.seconds if log.timing else log.minutes * 60
        exams = sorted(
            (task for course in courses for task in course.tasks if task.kind == 'exam' and not task.done and task.due >= g.today),
            key=lambda task: task.due,
        )
        week_actual = {day: minutes_from_seconds(actual[day]) for day in week}
        return render_template(
            'dashboard.html', courses=courses, jobs=[job for job in jobs if job.release <= g.today][:3],
            today_items=today_items, week=week, actual=week_actual, peak=max([*week_actual.values(), .02]),
            exams=exams[:4], exam_count=len(exams),
            has_photo=db.session.scalar(select(DashboardPhoto.user_id).where(DashboardPhoto.user_id == g.user.id)) is not None,
        )

    @app.route('/dashboard/photo', methods=['GET', 'POST'])
    @signed_in
    def dashboard_photo():
        photo = db.session.get(DashboardPhoto, g.user.id)
        if request.method == 'GET':
            if photo is None:
                abort(404)
            return Response(photo.image, mimetype='image/webp')
        target = url_for('dashboard', _anchor='dashboard-photo')

        def change():
            if request.form.get('action') == 'remove':
                if photo is not None:
                    db.session.delete(photo)
                    db.session.commit()
                    flash('تصویر برداشته شد.', 'success')
                return
            image = prepare_photo(request.files.get('photo'))
            if photo is None:
                db.session.add(DashboardPhoto(user_id=g.user.id, image=image))
            else:
                photo.image = image
            db.session.commit()
            flash('تصویر داشبورد ذخیره شد.', 'success')

        return form_change(target, change)

    @app.route('/courses', methods=['GET', 'POST'])
    @signed_in
    def courses():
        if request.method == 'POST':
            return form_change(url_for('courses'), lambda: save_values(Course, course_fields()))
        courses, _, _, _, _, jobs = studies()
        earliest = {}
        for job in jobs:
            if job.release <= g.today:
                earliest.setdefault(job.course_id, job)
        archived = db.session.scalars(records(Course, archived=True).order_by(Course.name)).all()
        return render_template('courses.html', courses=courses, archived=archived, priorities=earliest)

    @app.route('/courses/<int:course_id>', methods=['GET', 'POST'])
    @signed_in
    def course_detail(course_id):
        course = owned(Course, course_id)
        if request.method == 'POST':
            target = url_for('course_detail', course_id=course.id)

            def change():
                operation = request.form.get('action')
                if operation == 'archive':
                    course.archived = not course.archived
                    if course.archived:
                        for item in plan_items(g.today, date.max):
                            if item.course_id == course.id and not item.outcome and not has_started(item.day, item.start_minute):
                                item.retired = True
                    commit_change()
                    flash('وضعیت درس تغییر کرد.', 'success')
                    return
                if course.archived:
                    raise InvalidInput('برای ویرایش، ابتدا درس را بازیابی کنید.')
                if operation == 'course':
                    save_values(Course, course_fields(), course)
                elif operation in {'topic', 'task'}:
                    model, values = (Topic, topic_fields) if operation == 'topic' else (Task, lambda: task_fields(course))
                    record_id = number('record_id', 'شناسه', 1, 2147483647, optional=True)
                    record = owned(model, record_id, course_id=course.id) if record_id else None
                    save_values(model, values(), record, course_id=course.id)
                else:
                    abort(400)

            return form_change(target, change)
        _, _, _, _, _, jobs = studies()
        topic_logs = db.session.scalars(records(Activity, course_id=course.id).where(Activity.minutes > 0)).all()
        last_review = {}
        course_minutes = 0
        for log in topic_logs:
            course_minutes += log.minutes
            if log.topic_id and (log.topic_id not in last_review or log.day > last_review[log.topic_id]):
                last_review[log.topic_id] = log.day
        matching_rating = None
        approved = db.session.scalars(records(Plan, status='approved').order_by(Plan.id.desc()).limit(12)).all()
        for plan in approved:
            rating = rate_plan(plan, course.id, include_retired=False)
            if rating:
                matching_rating = (plan, rating)
                break
        return render_template(
            'course.html', course=course, last_review=last_review, course_minutes=course_minutes,
            matching_rating=matching_rating,
            jobs=[job for job in jobs if job.course_id == course.id and job.release <= g.today],
        )

    @app.route('/courses/<int:course_id>/practice', methods=['GET', 'POST'])
    @signed_in
    def practice(course_id):
        course = owned(Course, course_id)
        values = request.form if request.method == 'POST' else request.args
        topic = min(course.topics, key=lambda item: item.mastery, default=None)
        if 'topic' in values:
            topic_id = values.get('topic', type=int)
            topic = next((item for item in course.topics if item.id == topic_id), None)
        last_logs = db.session.scalars(records(Activity, course_id=course.id).where(Activity.minutes > 0)
                                      .order_by(Activity.day.desc(), Activity.id.desc()).limit(5)).all()
        habit = round(sum(log.minutes for log in last_logs) / len(last_logs)) if last_logs else g.user.session_minutes
        default_grade = g.user.grade or detect_grade(g.user.background, course.name)
        grade = values.get('grade', default_grade, type=int) if values.get('grade') != '' else None
        grade = grade if grade in range(1, 14) else None
        minutes = max(5, min(180, values.get('minutes', habit, type=int)))
        selected_kind = values.get('kind', '')
        source = values.get('source', '')[:4000]
        origin = values.get('origin', 'local')
        origin = origin if origin in ('local', 'konkur', 'web') else 'local'
        recommended = recommend_topic(course.name, topic.name if topic else '', grade)
        if request.method == 'POST':
            try:
                minutes = number('minutes', 'زمان تمرین', 5, 180)
                grade = number('grade', 'پایه', 1, 13, optional=True)
                action = request.form.get('action')
                if action == 'from-text':
                    kind = 'text'
                    source = field('source', 'متن درس', 4000)
                    questions = text_questions(source, minutes, SystemRandom())
                    if not questions:
                        raise InvalidInput('چند جملهٔ کامل از درس را با نقطه یا خط جدید جدا کن و دوباره امتحان کن.')
                elif action == 'generate':
                    kind = selected_kind or recommend_topic(course.name, topic.name if topic else '', grade)
                    questions = None
                    if origin == 'konkur':
                        try:
                            questions = konkur_questions(
                                Path(current_app.instance_path) / 'konkur1404.json',
                                course.name, topic.name if topic else '', grade, minutes, SystemRandom(),
                            )
                            kind = 'konkur'
                        except SourceUnavailable as exc:
                            flash(f'{exc} سؤال‌ها با سؤال‌ساز محلی ساخته شدند.', 'error')
                    elif origin == 'web':
                        try:
                            questions = web_questions(
                                course.name, topic.name if topic else '', grade, minutes, SystemRandom(),
                                cache_path=Path(current_app.instance_path) / 'web_questions.json',
                            )
                            kind = 'web'
                        except SourceUnavailable as exc:
                            flash(f'{exc} سؤال‌ها با سؤال‌ساز محلی ساخته شدند.', 'error')
                    if questions is None:
                        origin = 'local'
                        if kind not in TOPICS:
                            raise InvalidInput('برای این مبحث یک نوع تمرین از فهرست انتخاب کن، یا از متن درس سؤال بساز.')
                        _, start, end, _ = TOPICS[kind]
                        if grade is not None and not start <= grade <= end:
                            raise InvalidInput('این نوع تمرین برای پایهٔ انتخابی پیشنهاد نمی‌شود. موضوع یا پایه را تغییر بده.')
                        questions = generated_questions(kind, grade, minutes, SystemRandom())
                else:
                    abort(400)
                attempt = PracticeAttempt(
                    user_id=g.user.id, course_id=course.id, created_at=datetime.now(timezone.utc), kind=kind,
                    grade=grade, minutes=minutes, questions=questions,
                )
                db.session.add(attempt)
                db.session.commit()
                return redirect(url_for('practice_attempt', course_id=course.id, attempt_id=attempt.id))
            except InvalidInput as exc:
                flash(str(exc), 'error')
        attempts = db.session.scalars(records(PracticeAttempt, course_id=course.id)
                                      .order_by(PracticeAttempt.id.desc()).limit(5)).all()
        return render_template(
            'practice.html', course=course, topic=topic, grade=grade, minutes=minutes, recommended=recommended,
            topics=TOPICS, grades=GRADE_NAMES, kind=selected_kind, source=source, origin=origin, attempts=attempts,
        )

    @app.route('/courses/<int:course_id>/practice/<int:attempt_id>', methods=['GET', 'POST'])
    @signed_in
    def practice_attempt(course_id, attempt_id):
        course = owned(Course, course_id)
        attempt = owned(PracticeAttempt, attempt_id, course_id=course.id)
        if request.method == 'POST':
            if attempt.results is None:
                results = []
                for index, item in enumerate(attempt.questions):
                    submitted = request.form.get(f'answer-{index}', '').strip()[:200]
                    results.append({'submitted': submitted, 'status': grade_answer(item, submitted)})
                db.session.execute(
                    update(PracticeAttempt).where(
                        PracticeAttempt.id == attempt.id, PracticeAttempt.user_id == g.user.id,
                        PracticeAttempt.results.is_(None),
                    ).values(results=results)
                )
                db.session.commit()
            return redirect(url_for('practice_attempt', course_id=course.id, attempt_id=attempt.id))
        correct = sum(item['status'] == 'correct' for item in (attempt.results or []))
        return render_template(
            'practice_attempt.html', course=course, attempt=attempt, correct=correct,
            title=TOPICS[attempt.kind][0] if attempt.kind in TOPICS else ATTEMPT_KINDS.get(attempt.kind, 'جای‌خالی از متن درس'),
        )

    @app.route('/homework', methods=['GET', 'POST'])
    @signed_in
    def homework():
        if request.method == 'POST':
            return form_change(url_for('homework'), change_homework)
        tasks = homework_tasks()
        return render_template(
            'homework.html', pending=[task for task in tasks if not task.done],
            completed=[task for task in reversed(tasks) if task.done],
            reminders={task.id: reminder_time(task) for task in tasks},
            due_ids={task.id for task, _ in due_reminders(tasks)},
            courses=db.session.scalars(records(Course, archived=False).order_by(Course.name)).all(),
        )

    @app.get('/homework/reminders')
    @signed_in
    def homework_reminders():
        due = [
            {'key': f'{task.id}-{day.isoformat()}-{start}', 'title': task.name,
             'course': task.course.name, 'url': url_for('homework', _anchor=f'homework-{task.id}')}
            for task, (day, start) in due_reminders(homework_tasks(pending_only=True))
        ]
        return jsonify(due)

    @app.route('/plan', methods=['GET', 'POST'])
    @signed_in
    def plans():
        if request.method == 'GET':
            recent = db.session.scalars(records(Plan).order_by(Plan.id.desc()).limit(12)).all()
            grouped = defaultdict(list)
            for item in plan_items(g.today, g.today + timedelta(days=29)):
                grouped[item.day].append(item)
            return render_template('plans.html', plans=recent, grouped=grouped)
        target = url_for('plans')
        try:
            start = calendar_day('start')
            horizon = request.form.get('horizon')
            if not g.today <= start <= g.today + timedelta(days=60) or horizon not in HORIZONS:
                raise InvalidInput('شروع باید از امروز تا ۶۰ روز بعد باشد و بازه معتبر باشد.')
            end = start + timedelta(days=HORIZONS[horizon] - 1)
            _, _, blocks, spent, preferred, jobs = studies()
            items, unallocated = solve(g.user, blocks, jobs, start, end, g.now, preferred, spent)
            plan = Plan(
                user_id=g.user.id, start_day=start, end_day=end, revision=g.user.revision,
                created_at=datetime.now(timezone.utc), unallocated=unallocated,
            )
            plan.items = [PlanItem(user_id=g.user.id, **item) for item in items]
            db.session.add(plan)
            db.session.commit()
            flash('پیش‌نویس آماده است.', 'success')
            target = url_for('plan_detail', plan_id=plan.id)
        except (InvalidInput, RuntimeError) as exc:
            db.session.rollback()
            flash(str(exc), 'error')
        return redirect(target)

    @app.route('/plan/<int:plan_id>', methods=['GET', 'POST'])
    @signed_in
    def plan_detail(plan_id):
        plan = owned(Plan, plan_id)
        if request.method == 'POST':
            def change():
                action = request.form.get('action')
                if plan.status != 'draft':
                    raise InvalidInput('این نسخه قبلاً بررسی شده است.')
                if action == 'reject':
                    changed = db.session.execute(
                        update(Plan).where(Plan.id == plan.id, Plan.status == 'draft').values(status='rejected')
                    )
                    if changed.rowcount != 1:
                        raise InvalidInput('این نسخه قبلاً بررسی شده است.')
                    db.session.commit()
                    flash('پیش‌نویس رد شد.', 'success')
                    return
                if plan.revision != g.user.revision:
                    raise InvalidInput('ورودی‌های برنامه تغییر کرده‌اند. پیش‌نویس تازه بسازید.')
                if action == 'approve':
                    if not plan.items or any(has_started(item.day, item.start_minute) for item in plan.items):
                        raise InvalidInput('پیش‌نویس خالی است یا زمان بخشی از آن گذشته است. برنامه‌ای تازه بسازید.')
                    claim_revision()
                    changed = db.session.execute(
                        update(Plan).where(Plan.id == plan.id, Plan.status == 'draft').values(status='approved')
                    )
                    if changed.rowcount != 1:
                        raise InvalidInput('این نسخه قبلاً بررسی شده است.')
                    validate_today(plan)
                    for item in plan_items(plan.start_day, plan.end_day):
                        if item.plan_id != plan.id and not item.outcome and not has_started(item.day, item.start_minute):
                            item.retired = True
                    db.session.commit()
                    flash('برنامه تأیید شد و در تقویم مطالعه قرار گرفت.', 'success')
                elif action == 'move':
                    item = owned(PlanItem, number('item_id', 'شناسه', 1, 2147483647), plan_id=plan.id)
                    move_item(plan, item)
                else:
                    abort(400)

            return form_change(url_for('plan_detail', plan_id=plan.id), change)
        grouped = defaultdict(list)
        for item in plan.items:
            grouped[item.day].append(item)
        return render_template(
            'plan.html', plan=plan, grouped=grouped, stale=plan.revision != g.user.revision,
            rating=rate_plan(plan),
        )

    @app.route('/activity', methods=['GET', 'POST'])
    @signed_in
    def activity():
        if request.method == 'POST':
            return form_change(url_for('activity'), record_activity)
        courses = db.session.scalars(records(Course, archived=False).order_by(Course.name)).all()
        items = plan_items(g.today - timedelta(days=29), g.today)
        pending = [item for item in items if not item.outcome and has_started(item.day, item.start_minute)]
        logs = db.session.scalars(records(Activity).order_by(Activity.day.desc(), Activity.id.desc()).limit(30)).all()
        timer = db.session.get(StudyTimer, g.user.id)
        return render_template(
            'activity.html', courses=courses, pending=pending, logs=logs, now_minute=minutes_now(g.now),
            timer=timer, elapsed=timer_seconds(timer) if timer else 0,
        )

    @app.post('/activity/timer')
    @signed_in
    def study_timer():
        return form_change(url_for('activity', _anchor='study-timer'), change_timer)

    @app.get('/dates/jalali')
    @signed_in
    def jalali_month():
        year = request.args.get('year', 0, type=int)
        month = request.args.get('month', 0, type=int)
        if not (1200 <= year <= 1600 and 1 <= month <= 12):
            abort(400)
        first = jdatetime.date(year, month, 1)
        next_month = jdatetime.date(year + (month == 12), month % 12 + 1, 1)
        return jsonify(
            label=f'{JALALI_MONTHS[month - 1]} {year}'.translate(FA_DIGITS),
            offset=(first.togregorian().weekday() - 5) % 7,
            days=(next_month.togregorian() - first.togregorian()).days,
        )

    @app.route('/calendar', methods=['GET', 'POST'])
    @signed_in
    def calendar():
        try:
            selected = parse_date(request.args.get('day', g.today.isoformat()))
            if not CALENDAR_MIN <= selected <= CALENDAR_MAX:
                raise ValueError
        except ValueError:
            flash('تاریخ انتخابی تقویم معتبر نیست.', 'error')
            selected = g.today
        if request.method == 'POST':
            return form_change(url_for('calendar', day=selected), lambda: change_calendar(selected))
        first = selected - timedelta(days=(selected.weekday() - 5) % 7)
        days = [first + timedelta(days=index) for index in range(7)]
        entries = defaultdict(list)
        for entry in db.session.scalars(records(CalendarEntry).where(CalendarEntry.day.between(days[0], days[-1]))):
            entries[entry.day].append(entry)
        for values in entries.values():
            values.sort(key=lambda entry: (entry.start_minute is None, entry.start_minute or 0, entry.id))
        planned = defaultdict(list)
        for item in plan_items(days[0], days[-1]):
            planned[item.day].append(item)
        deadlines = defaultdict(list)
        for task in homework_tasks(pending_only=True):
            if days[0] <= task.due <= days[-1]:
                deadlines[task.due].append(task)
        overrides = set(db.session.scalars(select(RestDay.day).where(
            RestDay.user_id == g.user.id, RestDay.day.between(days[0], days[-1]),
        )))
        weekly = weekly_rest_days()
        return render_template(
            'calendar.html', selected=selected, days=days, entries=entries, planned=planned, deadlines=deadlines,
            overrides=overrides,
            rests=overrides | {day for day in days if day.weekday() in weekly},
            previous=selected - timedelta(days=7), following=selected + timedelta(days=7),
            courses=db.session.scalars(records(Course, archived=False).order_by(Course.name)).all(),
        )

    @app.get('/reports')
    @signed_in
    def reports():
        period = request.args.get('period', 'week')
        period = period if period in HORIZONS else 'week'
        days = HORIZONS[period]
        start = g.today - timedelta(days=days - 1)
        logs = db.session.scalars(records(Activity).where(Activity.day.between(start, g.today))).all()
        items = [item for item in plan_items(start, g.today) if has_started(item.day, item.start_minute)]
        actual, planned, course_minutes, focus = defaultdict(int), defaultdict(int), defaultdict(int), []
        for log in logs:
            seconds = log.timing.seconds if log.timing else log.minutes * 60
            actual[log.day] += seconds
            course_minutes[(log.course_id, log.course.name)] += seconds
            if log.minutes and log.focus is not None:
                focus.append(log.focus)
        for item in items:
            planned[item.day] += item.minutes
        for entry in db.session.scalars(records(CalendarEntry).where(
            CalendarEntry.day.between(start, g.today), CalendarEntry.start_minute.is_not(None),
        )):
            if has_started(entry.day, entry.start_minute):
                planned[entry.day] += entry.end_minute - entry.start_minute
        series = [(start + timedelta(days=index)) for index in range(days)]
        total_actual, total_planned = minutes_from_seconds(sum(actual.values())), sum(planned.values())
        actual = {day: minutes_from_seconds(actual[day]) for day in series}
        done = sum(bool(item.outcome and item.outcome.status == 'done') for item in items)
        partial = sum(bool(item.outcome and item.outcome.status == 'partial') for item in items)
        missed = sum(bool(item.outcome and item.outcome.status == 'missed') for item in items)
        current_courses = db.session.scalars(records(Course, archived=False)).all()
        exam_logs = db.session.scalars(records(Activity).where(Activity.topic_id.is_not(None))).all()
        return render_template(
            'reports.html', period=period, series=series, actual=actual, planned=planned,
            peak=max([.02, *actual.values(), *planned.values()]), total_actual=total_actual,
            total_planned=total_planned, done=done, partial=partial, missed=missed,
            pending=len(items) - done - partial - missed, adherence=round(done * 100 / len(items)) if items else None,
            course_minutes=[(name, minutes_from_seconds(seconds)) for (_, name), seconds in sorted(
                course_minutes.items(), key=lambda entry: -entry[1],
            )],
            focus=round(sum(focus) / len(focus)) if focus else None,
            readiness=exam_readiness(current_courses, exam_logs, g.today),
        )

    @app.route('/settings', methods=['GET', 'POST'])
    @signed_in
    def settings():
        if request.method == 'POST':
            return form_change(url_for('settings'), save_settings)
        blocks = db.session.scalars(records(Commitment).order_by(Commitment.day, Commitment.start_minute)).all()
        return render_template('settings.html', blocks=blocks, rest_weekdays=weekly_rest_days())

    @app.get('/settings/export')
    @signed_in
    def export_data():
        def serialize(row):
            exported = {}
            for column in row.__table__.columns:
                if column.name in {'password_hash', 'revision', 'user_id'}:
                    continue
                value = getattr(row, column.name)
                exported[column.name] = value.isoformat() if isinstance(value, (date, datetime)) else value
            return exported

        payload = {'profile': serialize(g.user)}
        for model in (
            Course, Topic, Task, HomeworkReminder, Commitment, CalendarEntry, RestDay, WeeklyRest, PracticeAttempt,
            Plan, PlanItem, Activity, StudyTimer, StudyTiming,
        ):
            payload[model.__tablename__] = [serialize(row) for row in db.session.scalars(records(model))]
        photo = db.session.get(DashboardPhoto, g.user.id)
        if photo is not None:
            payload['dashboard_photo'] = {
                'media_type': 'image/webp', 'base64': b64encode(photo.image).decode('ascii'),
            }
        response = jsonify(payload)
        response.headers['Content-Disposition'] = 'attachment; filename=yar-zendegi-data.json'
        return response

    @app.post('/settings/import')
    @signed_in
    def import_data():
        target = url_for('settings', _anchor='account-data')

        def change():
            upload = request.files.get('backup')
            if not upload or not upload.filename:
                raise InvalidInput('یک فایل پشتیبان JSON انتخاب کن.')
            content = upload.stream.read(IMPORT_LIMIT + 1)
            if len(content) > IMPORT_LIMIT:
                raise InvalidInput('حجم فایل پشتیبان باید حداکثر ۱۶ مگابایت باشد.')
            try:
                payload = json.loads(content.decode('utf-8-sig'))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
                raise InvalidInput('فایل پشتیبان باید JSON معتبر باشد.') from exc
            try:
                counts = restore_backup(g.user, payload, revision=g.user.revision + 1)
            except BackupError as exc:
                raise InvalidInput(str(exc)) from exc
            commit_change()
            summary = '، '.join(f'{counts[key]} {label}' for key, label in (
                ('course', 'درس'), ('topic', 'مبحث'), ('task', 'فعالیت'),
                ('plan', 'برنامه'), ('plan_item', 'جلسهٔ برنامه'),
                ('activity', 'ثبت مطالعه'), ('practice_attempt', 'تمرین'),
            ) if counts.get(key))
            if summary:
                summary = summary.translate(FA_DIGITS)
                flash(f'داده‌های پشتیبان بازیابی شد ({summary}).', 'success')
            else:
                flash('تنظیمات پشتیبان بازیابی شد.', 'success')

        return form_change(target, change)

    @app.post('/settings/delete-account')
    @signed_in
    def delete_account():
        password = request.form.get('password', '')
        if len(password) > 128 or not check_password_hash(g.user.password_hash, password):
            flash('گذرواژه برای حذف حساب درست نیست.', 'error')
            return redirect(url_for('settings'))
        db.session.delete(g.user)
        db.session.commit()
        session.clear()
        flash('حساب و داده‌های آن حذف شد.', 'success')
        return redirect(url_for('login'))


def change_homework():
    action = request.form.get('action')
    task_id = number('task_id', 'تکلیف', 1, 2147483647, optional=True)
    task = owned(Task, task_id, kind='assignment') if task_id else None
    if task is not None and task.course.archived:
        raise InvalidInput('برای ویرایش تکلیف، ابتدا درس را از بایگانی بازیابی کن.')
    if action in {'complete', 'reopen'} and task is not None:
        task.done = action == 'complete'
        retire_finished_homework(task)
        commit_change()
        flash('وضعیت تکلیف به‌روز شد.', 'success')
        return
    if action != 'save':
        abort(400)
    details = task_basics()
    reminder = {
        'lead_days': number('lead_days', 'فاصله تا تحویل', 0, 30),
        'start_minute': minute('reminder_time'),
        'enabled': 'reminder_enabled' in request.form,
        'note': field('note', 'توضیحات تکلیف', 600, False),
    }
    if task is None:
        course = owned(Course, number('course_id', 'درس', 1, 2147483647), archived=False)
        task = Task(user_id=g.user.id, course_id=course.id, kind='assignment', **details)
        db.session.add(task)
    else:
        for key, value in details.items():
            setattr(task, key, value)
    if task.reminder is None:
        task.reminder = HomeworkReminder(user_id=g.user.id, **reminder)
    else:
        for key, value in reminder.items():
            setattr(task.reminder, key, value)
    commit_change()
    flash('تکلیف و زمان یادآوری ذخیره شد.', 'success')


def change_calendar(selected):
    action = request.form.get('action')
    if action in {'rest', 'clear-rest'}:
        rest = db.session.scalar(records(RestDay, day=selected))
        if action == 'rest' and rest is None:
            db.session.add(RestDay(user_id=g.user.id, day=selected))
            retire_on_rest_days(selected, selected, lambda _: True)
        elif action == 'clear-rest' and rest is not None:
            db.session.delete(rest)
        else:
            return
        commit_change()
        flash('وضعیت استراحت این روز به‌روز شد.', 'success')
        return
    entry_id = number('entry_id', 'یادداشت یا برنامه', 1, 2147483647, optional=True)
    entry = owned(CalendarEntry, entry_id) if entry_id else None
    if action == 'delete' and entry is not None:
        timed = entry.start_minute is not None
        db.session.delete(entry)
        commit_change() if timed else db.session.commit()
        flash('مورد از تقویم حذف شد.', 'success')
        return
    if action != 'save':
        abort(400)
    day = calendar_day('day')
    if not CALENDAR_MIN <= day <= CALENDAR_MAX:
        raise InvalidInput(f'تاریخ تقویم باید بین {jalali_iso(CALENDAR_MIN).translate(FA_DIGITS)} و {jalali_iso(CALENDAR_MAX).translate(FA_DIGITS)} باشد.')
    title = field('title', 'عنوان')
    note = field('note', 'یادداشت', 1000, False)
    course_id = number('course_id', 'درس', 1, 2147483647, optional=True)
    if course_id is not None:
        owned(Course, course_id)
    start = minute('start_time') if request.form.get('start_time') else None
    end = minute('end_time') if request.form.get('end_time') else None
    if (start is None) != (end is None) or (start is not None and start >= end):
        raise InvalidInput('برای برنامهٔ زمان‌دار، ساعت پایان باید بعد از ساعت شروع باشد.')
    timed = start is not None or (entry is not None and entry.start_minute is not None)
    if timed:
        claim_revision()
    if start is not None:
        check_calendar_overlap(day, start, end, entry_id)
    if entry is None:
        entry = CalendarEntry(user_id=g.user.id)
        db.session.add(entry)
    entry.day, entry.title, entry.note, entry.course_id = day, title, note, course_id
    entry.start_minute, entry.end_minute = start, end
    db.session.commit()
    flash('در تقویم ذخیره شد.', 'success')


def check_calendar_overlap(day, start, end, entry_id):
    manual = records(CalendarEntry, day=day).where(
        CalendarEntry.start_minute < end, CalendarEntry.end_minute > start,
    )
    if entry_id:
        manual = manual.where(CalendarEntry.id != entry_id)
    if db.session.scalar(manual.limit(1)):
        raise InvalidInput('این ساعت با برنامه‌ای که در تقویم نوشته‌ای تداخل دارد.')
    blocks = db.session.scalars(records(Commitment)).all()
    for block in blocks:
        repeats = block.weekly and block.day <= day and block.day.weekday() == day.weekday()
        if (block.day == day or repeats) and start < block.end_minute and end > block.start_minute:
            raise InvalidInput('این ساعت با یکی از تعهدهای ثابت تداخل دارد.')
    for item in plan_items(day, day):
        if end > item.start_minute and start < item.start_minute + item.minutes + g.user.break_minutes:
            raise InvalidInput('این ساعت با یک جلسهٔ تأییدشده یا استراحت بعد از آن تداخل دارد.')


def timer_seconds(timer):
    running = max(0, int(g.now.timestamp()) - timer.running_since) if timer.running_since is not None else 0
    return timer.elapsed_seconds + running


def change_timer():
    action = request.form.get('action')
    current = int(g.now.timestamp())
    timer = db.session.get(StudyTimer, g.user.id)
    if action == 'start':
        if timer is not None:
            raise InvalidInput('تایمر دیگری برای حسابت باز است.')
        course = owned(Course, number('course_id', 'درس', 1, 2147483647), archived=False)
        topic_id = number('topic_id', 'مبحث', 1, 2147483647, optional=True)
        if topic_id:
            owned(Topic, topic_id, course_id=course.id)
        db.session.add(StudyTimer(
            user_id=g.user.id, course_id=course.id, topic_id=topic_id, token=secrets.token_hex(16),
            started_at=current, running_since=current, timezone=g.user.timezone,
        ))
        db.session.commit()
        return
    if timer is None or request.form.get('token') != timer.token:
        raise InvalidInput('وضعیت تایمر تغییر کرده است. صفحه را بازخوانی کن.')
    match = (
        StudyTimer.user_id == g.user.id, StudyTimer.token == timer.token,
        StudyTimer.running_since == timer.running_since, StudyTimer.elapsed_seconds == timer.elapsed_seconds,
    )
    elapsed = timer_seconds(timer)
    if action == 'pause' and timer.running_since is not None:
        statement = update(StudyTimer).where(*match).values(running_since=None, elapsed_seconds=elapsed)
    elif action == 'resume' and timer.running_since is None:
        statement = update(StudyTimer).where(*match).values(running_since=current)
    elif action == 'cancel':
        statement = delete(StudyTimer).where(*match)
    elif action == 'finish':
        if elapsed < 1:
            raise InvalidInput('برای ثبت، بگذار دست‌کم یک ثانیه از تایمر بگذرد.')
        started = datetime.fromtimestamp(timer.started_at, ZoneInfo(timer.timezone))
        activity = Activity(
            user_id=g.user.id, course_id=timer.course_id, topic_id=timer.topic_id,
            day=started.date(), start_minute=minutes_now(started), minutes=ceil(elapsed / 60),
            status='done', note=field('note', 'یادداشت', 400, False),
        )
        activity.timing = StudyTiming(user_id=g.user.id, seconds=elapsed)
        claim_revision()
        db.session.add(activity)
        statement = delete(StudyTimer).where(*match)
    else:
        raise InvalidInput('وضعیت تایمر تغییر کرده است. صفحه را بازخوانی کن.')
    result = db.session.execute(statement)
    if result.rowcount != 1:
        raise InvalidInput('تایمر در صفحهٔ دیگری تغییر کرد. صفحه را بازخوانی کن.')
    db.session.commit()
    if action == 'finish':
        flash('جلسهٔ تایمر در ثبت عملکرد و گزارش‌ها ذخیره شد.', 'success')
    elif action == 'cancel':
        flash('تایمر لغو شد.', 'success')


def prepare_photo(upload):
    if not upload or not upload.filename:
        raise InvalidInput('یک تصویر برای داشبورد انتخاب کنید.')
    content = upload.stream.read(PHOTO_LIMIT + 1)
    if len(content) > PHOTO_LIMIT:
        raise InvalidInput('حجم تصویر باید حداکثر ۸ مگابایت باشد.')
    try:
        with Image.open(BytesIO(content), formats=('JPEG', 'PNG', 'WEBP')) as source:
            if source.width * source.height > 25_000_000 or getattr(source, 'is_animated', False):
                raise InvalidInput('یک تصویر ثابت با حداکثر ۲۵ مگاپیکسل انتخاب کنید.')
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1600, 1600))
            output = BytesIO()
            image.convert('RGBA' if image.has_transparency_data else 'RGB').save(output, 'WEBP', quality=86)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise InvalidInput('تصویر قابل خواندن نیست. فایل JPG، PNG یا WebP انتخاب کنید.') from exc


def move_item(plan, item):
    day, start = calendar_day('day'), minute('start_time')
    if not plan.start_day <= day <= plan.end_day or has_started(day, start):
        raise InvalidInput('جلسه باید در آینده و در بازهٔ همان برنامه باشد.')
    if item.due and item.due >= g.today and day > item.due:
        raise InvalidInput('این جلسه بعد از مهلت فعالیت قرار می‌گیرد.')
    if day < item.release:
        raise InvalidInput('این جلسه پیش از موعد مرور قرار می‌گیرد.')
    blocks, spent = capacity_snapshot()
    end = start + item.minutes + g.user.break_minutes
    free = windows(g.user, blocks, day, g.now)
    if not any(left <= start and end <= right for left, right in free):
        raise InvalidInput('جلسه و استراحت در زمان آزاد جا نمی‌شوند.')
    siblings = [other for other in plan.items if other.id != item.id and other.day == day]
    if any(start < other.start_minute + other.minutes + g.user.break_minutes and other.start_minute < end for other in siblings):
        raise InvalidInput('جلسه با زمان مطالعه یا استراحت دیگری تداخل دارد.')
    if sum(other.minutes for other in siblings) + item.minutes + spent[day] > g.user.daily_limit:
        raise InvalidInput('سقف مطالعهٔ روزانه پر شده است.')
    if sum(right - left for left, right in free) - sum(other.minutes + g.user.break_minutes for other in siblings) - (end - start) < g.user.reserve_minutes:
        raise InvalidInput('برای این جابه‌جایی زمان ذخیرهٔ کافی باقی نمی‌ماند.')
    claim_revision()
    changed = db.session.execute(
        update(Plan).where(Plan.id == plan.id, Plan.status == 'draft').values(revision=g.user.revision)
    )
    if changed.rowcount != 1:
        raise InvalidInput('این نسخه قبلاً بررسی شده است.')
    item.day, item.start_minute = day, start
    db.session.commit()
    flash('جلسه در پیش‌نویس جابه‌جا شد.', 'success')


def validate_today(plan):
    today_items = [item for item in plan.items if item.day == g.today]
    if not today_items:
        return
    blocks, spent = capacity_snapshot()
    free = windows(g.user, blocks, g.today, g.now)
    if (
        sum(item.minutes for item in today_items) + spent[g.today] > g.user.daily_limit
        or sum(right - left for left, right in free) - sum(
            item.minutes + g.user.break_minutes for item in today_items
        ) < g.user.reserve_minutes
        or any(not any(
            left <= item.start_minute and item.start_minute + item.minutes + g.user.break_minutes <= right
            for left, right in free
        ) for item in today_items)
    ):
        raise InvalidInput('ظرفیت امروز تغییر کرده است. پیش‌نویس تازه بسازید.')


def record_activity():
    item_id = number('item_id', 'جلسه', 1, 2147483647, optional=True)
    item = owned(PlanItem, item_id, retired=False) if item_id else None
    status = request.form.get('status')
    if status not in STATUSES:
        raise InvalidInput('نتیجهٔ جلسه را انتخاب کنید.')
    if item:
        plan = owned(Plan, item.plan_id)
        if plan.status != 'approved' or item.outcome or not has_started(item.day, item.start_minute):
            raise InvalidInput('ثبت نتیجه برای این جلسه در دسترس نیست.')
        day, start = item.day, item.start_minute
        course_id, topic_id, task_id = item.course_id, item.topic_id, item.task_id
    else:
        course = owned(Course, number('course_id', 'درس', 1, 2147483647), archived=False)
        course_id = course.id
        topic_id = number('topic_id', 'مبحث', 1, 2147483647, optional=True)
        task_id = number('task_id', 'آزمون یا تکلیف', 1, 2147483647, optional=True)
        if task_id:
            task = owned(Task, task_id, course_id=course_id)
            if topic_id and task.topic_id and task.topic_id != topic_id:
                raise InvalidInput('مبحث انتخاب‌شده با مبحث آزمون یا تکلیف هم‌خوانی ندارد.')
            topic_id = topic_id or task.topic_id
        day, start = calendar_day('day'), minute('start_time')
        if not has_started(day, start):
            raise InvalidInput('زمان ثبت مطالعه نمی‌تواند در آینده باشد.')
    actual = 0 if status == 'missed' else number('minutes', 'مدت واقعی', 1, 720)
    focus = None if not actual else number('focus', 'تمرکز', 0, 100, optional=True)
    energy = None if not actual else number('energy', 'انرژی', 0, 100, optional=True)
    mastery = None if not actual or not topic_id else number('mastery', 'تسلط جدید', 0, 100, optional=True)
    if topic_id:
        topic = owned(Topic, topic_id, course_id=course_id)
        latest = db.session.scalar(
            records(Activity, topic_id=topic_id).where(Activity.mastery.is_not(None))
            .order_by(Activity.day.desc(), Activity.start_minute.desc()).limit(1)
        )
        if mastery is not None and (not latest or (day, start) >= (latest.day, latest.start_minute)):
            topic.mastery = mastery
    db.session.add(Activity(
        user_id=g.user.id, course_id=course_id, topic_id=topic_id, task_id=task_id,
        item_id=item.id if item else None, day=day, start_minute=start, status=status,
        minutes=actual, focus=focus, energy=energy, mastery=mastery,
        note=field('note', 'یادداشت', 400, False),
    ))
    commit_change()
    flash('نتیجه ثبت شد. برنامهٔ بعدی این تغییر را در نظر می‌گیرد.', 'success')


def save_settings():
    action = request.form.get('action')
    if action == 'profile':
        start, end = minute('start_time'), minute('end_time')
        focus = minute('focus_time')
        session_length = number('session_minutes', 'مدت هر جلسه', 10, 90)
        rest = number('break_minutes', 'مدت استراحت', 0, 30)
        reserve = number('reserve_minutes', 'ذخیرهٔ روزانه', 0, 180)
        limit = number('daily_limit', 'سقف مطالعه', session_length, 600)
        if end - start < session_length + rest + reserve or not start <= focus < end:
            raise InvalidInput('بازهٔ آزاد باید برای جلسه و استراحت و ذخیره کافی باشد و ساعت تمرکز داخل آن قرار گیرد.')
        zone = field('timezone', 'منطقهٔ زمانی', 80)
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise InvalidInput('یک منطقهٔ زمانی معتبر مانند Asia/Tehran وارد کنید.') from exc
        values = {
            'name': field('name', 'نام', 80), 'background': field('background', 'وضعیت تحصیلی', 180, False),
            'goal': field('goal', 'هدف', 300, False), 'timezone': zone, 'daily_limit': limit,
            'grade': number('grade', 'مقطع تحصیلی', 1, 13, optional=True),
            'start_minute': start, 'end_minute': end, 'focus_minute': focus,
            'session_minutes': session_length, 'break_minutes': rest, 'reserve_minutes': reserve,
        }
        save_values(User, values, g.user)
    elif action == 'weights':
        weights = {key: number(key, label, 0, 100) for key, label in FACTOR_NAMES.items()}
        if not any(weights.values()):
            raise InvalidInput('دست‌کم یک وزن را بیشتر از صفر قرار دهید.')
        save_values(User, {'weights': weights}, g.user)
    elif action == 'weekly-rest':
        weekdays = request.form.getlist('weekday')
        if any(value not in set('0123456') for value in weekdays):
            raise InvalidInput('روز استراحت معتبر انتخاب کن.')
        selected = sorted({int(value) for value in weekdays})
        setting = db.session.get(WeeklyRest, g.user.id)
        if setting is None:
            db.session.add(WeeklyRest(user_id=g.user.id, weekdays=selected))
        else:
            setting.weekdays = selected
        retire_on_rest_days(g.today, date.max, lambda day: day.weekday() in selected)
        commit_change()
        flash('روزهای استراحت هفتگی ذخیره شدند.', 'success')
    elif action == 'block':
        start, end = minute('start_time'), minute('end_time')
        if start >= end:
            raise InvalidInput('پایان تعهد باید بعد از شروع باشد.')
        save_values(Commitment, {
            'name': field('name', 'عنوان تعهد'), 'day': calendar_day('day'),
            'start_minute': start, 'end_minute': end, 'weekly': 'weekly' in request.form,
        })
    elif action == 'remove-block':
        block = owned(Commitment, number('block_id', 'تعهد', 1, 2147483647))
        db.session.delete(block)
        commit_change()
        flash('تعهد حذف شد.', 'success')
    else:
        abort(400)


if __name__ == '__main__':
    import socket
    import threading
    import webbrowser
    from urllib.request import urlopen

    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

    def port_open(number):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.4)
            return probe.connect_ex(('127.0.0.1', number)) == 0

    def already_running(number):
        try:
            with urlopen(f'http://127.0.0.1:{number}/login', timeout=1.5) as response:
                return response.status == 200 and 'یار زندگی'.encode('utf-8') in response.read()
        except Exception:
            return False

    def pause():
        if os.name == 'nt' and sys.stdin and sys.stdin.isatty():
            try:
                input('برای بستن این پنجره Enter بزنید...')
            except EOFError:
                pass

    port = int(os.environ.get('PORT', '5000'))
    if port_open(port) and already_running(port):
        url = f'http://127.0.0.1:{port}'
        print(f'\nیار زندگی از قبل روی {url} در حال اجراست؛ مرورگر باز می‌شود.\n', flush=True)
        if os.environ.get('YAR_NO_BROWSER') != '1':
            webbrowser.open(url)
        raise SystemExit(0)
    while port < 65000 and port_open(port):
        port += 1
    url = f'http://127.0.0.1:{port}'
    try:
        application = create_app()
        print(f'\nیار زندگی روی {url} اجرا شد. برای توقف Ctrl+C را بزنید.\n', flush=True)
        if os.environ.get('YAR_NO_BROWSER') != '1':
            threading.Timer(0.9, lambda: webbrowser.open(url)).start()
        application.run(host='127.0.0.1', port=port)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f'\nاجرای یار زندگی ممکن نشد: {exc}\n', file=sys.stderr)
        pause()
        raise SystemExit(1)
