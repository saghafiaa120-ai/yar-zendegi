"""Validate and restore the JSON backup produced by ``/settings/export``.

Imported rows always receive new primary keys and belong to the current user.
References inside the backup are rewritten through old-id -> new-id maps.
"""

import base64
import binascii
import math
from datetime import date, datetime, timezone
from io import BytesIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select

from models import (
    DEFAULT_WEIGHTS, Activity, CalendarEntry, Commitment, Course, DashboardPhoto,
    HomeworkReminder, Plan, PlanItem, PracticeAttempt, RestDay, StudyTimer, StudyTiming,
    Task, Topic, WeeklyRest, db,
)
from planner import FACTOR_NAMES


class BackupError(ValueError):
    """Raised when an uploaded backup is malformed or inconsistent."""


MAX_ID = 2 ** 63 - 1
MAX_ROWS_PER_TABLE = 50_000
MAX_TOTAL_ROWS = 100_000
PHOTO_LIMIT = 8 * 1024 * 1024
CALENDAR_MIN = date(1900, 1, 1)
CALENDAR_MAX = date(2200, 12, 31)
PLAN_STATUSES = {'draft', 'approved', 'rejected'}
ACTIVITY_STATUSES = {'done', 'partial', 'missed'}
RESULT_STATUSES = {'correct', 'wrong', 'blank', 'format'}
TABLES = (
    'course', 'topic', 'task', 'homework_reminder', 'commitment', 'calendar_entry',
    'rest_day', 'weekly_rest', 'practice_attempt', 'plan', 'plan_item', 'activity',
    'study_timer', 'study_timing',
)


def fail(detail=''):
    message = 'فایل پشتیبان معتبر نیست.'
    if detail:
        message = f'فایل پشتیبان معتبر نیست ({detail}).'
    raise BackupError(message)


def _text(value, field, maximum, *, required=True, default=''):
    if value is None:
        if required:
            fail(field)
        return default
    if not isinstance(value, str):
        fail(field)
    value = value.strip()
    if len(value) > maximum or (required and not value):
        fail(field)
    return value


def _integer(value, field, low, high, *, optional=False):
    if value is None:
        if optional:
            return None
        fail(field)
    if isinstance(value, bool) or not isinstance(value, int):
        fail(field)
    if not low <= value <= high:
        fail(field)
    return value


def _number(value, field, low, high, *, optional=False):
    if value is None:
        if optional:
            return None
        fail(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(field)
    result = float(value)
    if not math.isfinite(result) or not low <= result <= high:
        fail(field)
    return result


def _boolean(value, field):
    if not isinstance(value, bool):
        fail(field)
    return value


def _date(value, field):
    if not isinstance(value, str):
        fail(field)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        fail(field)
    if parsed.isoformat() != value:
        fail(field)
    return parsed


def _optional_date(value, field):
    return None if value is None else _date(value, field)


def _datetime(value, field):
    if not isinstance(value, str):
        fail(field)
    raw = value[:-1] + '+00:00' if value.endswith('Z') else value
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        fail(field)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _old_id(row, mapping, field):
    old = _integer(row.get('id'), field, 1, MAX_ID)
    if old in mapping:
        fail('شناسهٔ تکراری')
    return old


def _reference(mapping, row, field, label, *, optional=False):
    value = row.get(field)
    if value is None:
        if optional:
            return None
        fail(label)
    old = _integer(value, label, 1, MAX_ID)
    if old not in mapping:
        fail(label)
    return mapping[old]


def _profile_values(profile):
    name = _text(profile.get('name'), 'نام', 80)
    zone = _text(profile.get('timezone'), 'منطقهٔ زمانی', 80)
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        fail('منطقهٔ زمانی')
    grade = _integer(profile.get('grade'), 'مقطع تحصیلی', 1, 13, optional=True)
    background = _text(profile.get('background', ''), 'وضعیت تحصیلی', 180, required=False)
    goal = _text(profile.get('goal', ''), 'هدف', 300, required=False)
    start = _integer(profile.get('start_minute'), 'شروع بازهٔ آزاد', 0, 1439)
    end = _integer(profile.get('end_minute'), 'پایان بازهٔ آزاد', 0, 1439)
    focus = _integer(profile.get('focus_minute'), 'ساعت تمرکز', 0, 1439)
    session = _integer(profile.get('session_minutes'), 'مدت جلسه', 10, 90)
    rest = _integer(profile.get('break_minutes'), 'زمان استراحت', 0, 30)
    reserve = _integer(profile.get('reserve_minutes'), 'ذخیرهٔ روزانه', 0, 180)
    limit = _integer(profile.get('daily_limit'), 'سقف مطالعه', session, 600)
    if end - start < session + rest + reserve or not start <= focus < end:
        fail('بازهٔ آزاد')
    raw_weights = profile.get('weights')
    if not isinstance(raw_weights, dict):
        fail('وزن‌ها')
    weights = {}
    for key in FACTOR_NAMES:
        weights[key] = _integer(
            raw_weights.get(key, DEFAULT_WEIGHTS[key]), 'وزن ' + key, 0, 100,
        )
    if not any(weights.values()):
        fail('وزن‌ها')
    return {
        'name': name, 'timezone': zone, 'grade': grade, 'background': background,
        'goal': goal, 'start_minute': start, 'end_minute': end, 'focus_minute': focus,
        'session_minutes': session, 'break_minutes': rest, 'reserve_minutes': reserve,
        'daily_limit': limit, 'weights': weights,
    }


def _questions(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        fail('سؤال‌های تمرین')
    sanitized = []
    for item in value:
        if not isinstance(item, dict):
            fail('سؤال‌های تمرین')
        prompt = _text(item.get('prompt'), 'متن سؤال', 4000)
        answer = item.get('answer')
        if isinstance(answer, bool) or not isinstance(answer, (str, int, float)):
            fail('پاسخ سؤال')
        answer = str(answer).strip()
        if not answer or len(answer) > 500:
            fail('پاسخ سؤال')
        explanation = _text(item.get('explanation'), 'توضیح', 4000, required=False)
        expression = _text(item.get('expression'), 'عبارت', 1000, required=False)
        kind = _text(item.get('kind', 'number'), 'نوع سؤال', 20)
        raw_choices = item.get('choices', [])
        if not isinstance(raw_choices, list) or len(raw_choices) > 10:
            fail('گزینه‌ها')
        choices = []
        for choice in raw_choices:
            choice = _text(choice, 'گزینه', 500)
            choices.append(choice)
        entry = {
            'prompt': prompt, 'answer': answer, 'explanation': explanation,
            'expression': expression, 'choices': choices, 'kind': kind,
        }
        if item.get('source') is not None:
            entry['source'] = _text(item.get('source'), 'منبع سؤال', 400, required=False)
        sanitized.append(entry)
    return sanitized


def _results(value, question_count):
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != question_count:
        fail('نتیجهٔ تمرین')
    sanitized = []
    for item in value:
        if not isinstance(item, dict):
            fail('نتیجهٔ تمرین')
        submitted = item.get('submitted', '')
        if not isinstance(submitted, str) or len(submitted) > 200:
            fail('پاسخ ثبت‌شده')
        status = item.get('status')
        if status not in RESULT_STATUSES:
            fail('وضعیت پاسخ')
        sanitized.append({'submitted': submitted, 'status': status})
    return sanitized


def _unallocated(value, course_map):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ROWS_PER_TABLE:
        fail('کارهای زمان‌بندی‌نشده')
    sanitized = []
    for entry in value:
        if not isinstance(entry, dict):
            fail('کارهای زمان‌بندی‌نشده')
        label = _text(entry.get('label'), 'عنوان کار', 180)
        minutes = _integer(entry.get('minutes'), 'مدت کار', 0, 10_000_000)
        score = _number(entry.get('score'), 'امتیاز کار', 0, 1000)
        old_course = entry.get('course_id')
        if old_course is None:
            course_id = None
        else:
            old_course = _integer(old_course, 'درس کار', 1, MAX_ID)
            if old_course not in course_map:
                fail('درس کار')
            course_id = course_map[old_course]
        deadline = entry.get('deadline')
        if deadline is not None:
            deadline = _date(deadline, 'مهلت کار').isoformat()
        reason = _text(entry.get('reason'), 'دلیل کار', 400, required=False)
        sanitized.append({
            'label': label, 'minutes': minutes, 'course_id': course_id,
            'score': score, 'deadline': deadline, 'reason': reason,
        })
    return sanitized


def _photo(value):
    if not isinstance(value, dict) or value.get('media_type') != 'image/webp':
        fail('تصویر داشبورد')
    encoded = value.get('base64')
    if not isinstance(encoded, str) or len(encoded) > 16 * 1024 * 1024:
        fail('تصویر داشبورد')
    compact = ''.join(encoded.split())
    try:
        content = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        fail('تصویر داشبورد')
    if not content or len(content) > PHOTO_LIMIT:
        fail('تصویر داشبورد')
    try:
        with Image.open(BytesIO(content), formats=('WEBP',)) as source:
            if source.width * source.height > 25_000_000 or getattr(source, 'is_animated', False):
                fail('تصویر داشبورد')
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1600, 1600))
            output = BytesIO()
            image.convert('RGBA' if image.has_transparency_data else 'RGB').save(
                output, 'WEBP', quality=86,
            )
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise BackupError('فایل پشتیبان معتبر نیست (تصویر داشبورد).') from exc


def restore_backup(user, payload, *, revision=None):
    """Restore backup data into ``user`` with fresh IDs without committing."""
    if not isinstance(payload, dict) or not isinstance(payload.get('profile'), dict):
        fail()
    profile = _profile_values(payload['profile'])
    tables = {}
    for name in TABLES:
        if name not in payload:
            tables[name] = []
            continue
        rows = payload[name]
        if not isinstance(rows, list) or len(rows) > MAX_ROWS_PER_TABLE:
            fail(name)
        if any(not isinstance(row, dict) for row in rows):
            fail(name)
        tables[name] = rows
    if sum(len(rows) for rows in tables.values()) > MAX_TOTAL_ROWS:
        fail()
    photo_bytes = None
    if payload.get('dashboard_photo') is not None:
        photo_bytes = _photo(payload['dashboard_photo'])
    next_revision = user.revision if revision is None else revision
    counts = {}

    def add(record):
        db.session.add(record)
        db.session.flush()
        return record

    course_map = {}
    for row in tables['course']:
        old = _old_id(row, course_map, 'درس')
        record = add(Course(
            user_id=user.id,
            name=_text(row.get('name'), 'نام درس', 80),
            teacher=_text(row.get('teacher', ''), 'استاد', 80, required=False),
            resource=_text(row.get('resource', ''), 'منبع درس', 300, required=False),
            importance=_integer(row.get('importance'), 'اهمیت', 0, 100),
            coefficient=_integer(row.get('coefficient'), 'ضریب', 1, 5),
            target_grade=_number(row.get('target_grade'), 'نمرهٔ هدف', 0, 20),
            goal_alignment=_integer(row.get('goal_alignment'), 'اولویت درس', 0, 100),
            archived=_boolean(row.get('archived', False), 'بایگانی درس'),
        ))
        course_map[old] = record.id
    counts['course'] = len(course_map)

    topic_map, topic_course = {}, {}
    for row in tables['topic']:
        old = _old_id(row, topic_map, 'مبحث')
        course_id = _reference(course_map, row, 'course_id', 'درس مبحث')
        record = add(Topic(
            user_id=user.id, course_id=course_id,
            name=_text(row.get('name'), 'نام مبحث', 100),
            mastery=_integer(row.get('mastery'), 'تسلط', 0, 100),
            difficulty=_integer(row.get('difficulty'), 'سختی', 0, 100),
            estimate=_integer(row.get('estimate'), 'زمان مطالعه', 5, 7200),
        ))
        topic_map[old] = record.id
        topic_course[record.id] = course_id
    counts['topic'] = len(topic_map)

    task_map, task_course = {}, {}
    for row in tables['task']:
        old = _old_id(row, task_map, 'فعالیت')
        course_id = _reference(course_map, row, 'course_id', 'درس فعالیت')
        topic_id = _reference(topic_map, row, 'topic_id', 'مبحث فعالیت', optional=True)
        if topic_id is not None and topic_course[topic_id] != course_id:
            fail('مبحث فعالیت')
        kind = row.get('kind')
        if kind not in {'exam', 'assignment'}:
            fail('نوع فعالیت')
        record = add(Task(
            user_id=user.id, course_id=course_id, topic_id=topic_id, kind=kind,
            name=_text(row.get('name'), 'عنوان فعالیت', 100),
            due=_date(row.get('due'), 'مهلت فعالیت'),
            estimate=_integer(row.get('estimate'), 'زمان لازم', 5, 7200),
            done=_boolean(row.get('done', False), 'وضعیت فعالیت'),
            grade=_number(row.get('grade'), 'نمره', 0, 20, optional=True),
        ))
        task_map[old] = record.id
        task_course[record.id] = course_id
    counts['task'] = len(task_map)

    reminder_tasks = set()
    for row in tables['homework_reminder']:
        old_task = _integer(row.get('task_id'), 'تکلیف یادآوری', 1, MAX_ID)
        if old_task not in task_map or task_map[old_task] in reminder_tasks:
            fail('یادآوری تکلیف')
        task_id = task_map[old_task]
        reminder_tasks.add(task_id)
        add(HomeworkReminder(
            task_id=task_id, user_id=user.id,
            lead_days=_integer(row.get('lead_days'), 'فاصلهٔ یادآوری', 0, 30),
            start_minute=_integer(row.get('start_minute'), 'ساعت یادآوری', 0, 1439),
            enabled=_boolean(row.get('enabled', True), 'فعال بودن یادآوری'),
            note=_text(row.get('note', ''), 'توضیحات یادآوری', 600, required=False),
        ))
    counts['homework_reminder'] = len(reminder_tasks)

    commitment_map = {}
    for row in tables['commitment']:
        old = _old_id(row, commitment_map, 'تعهد')
        start = _integer(row.get('start_minute'), 'شروع تعهد', 0, 1439)
        end = _integer(row.get('end_minute'), 'پایان تعهد', 0, 1439)
        if start >= end:
            fail('ساعت تعهد')
        record = add(Commitment(
            user_id=user.id, name=_text(row.get('name'), 'عنوان تعهد', 100),
            day=_date(row.get('day'), 'تاریخ تعهد'), start_minute=start, end_minute=end,
            weekly=_boolean(row.get('weekly', False), 'تکرار تعهد'),
        ))
        commitment_map[old] = record.id
    counts['commitment'] = len(commitment_map)

    entry_map = {}
    for row in tables['calendar_entry']:
        old = _old_id(row, entry_map, 'یادداشت تقویم')
        day = _date(row.get('day'), 'تاریخ تقویم')
        if not CALENDAR_MIN <= day <= CALENDAR_MAX:
            fail('تاریخ تقویم')
        start = _integer(row.get('start_minute'), 'شروع برنامهٔ تقویم', 0, 1439, optional=True)
        end = _integer(row.get('end_minute'), 'پایان برنامهٔ تقویم', 0, 1439, optional=True)
        if (start is None) != (end is None) or (start is not None and start >= end):
            fail('ساعت برنامهٔ تقویم')
        record = add(CalendarEntry(
            user_id=user.id, day=day,
            title=_text(row.get('title'), 'عنوان تقویم', 100),
            note=_text(row.get('note', ''), 'یادداشت تقویم', 1000, required=False),
            start_minute=start, end_minute=end,
            course_id=_reference(course_map, row, 'course_id', 'درس تقویم', optional=True),
        ))
        entry_map[old] = record.id
    counts['calendar_entry'] = len(entry_map)

    rest_map = {}
    rest_ids = {}
    rest_added = 0
    for rest_id, rest_day in db.session.execute(
        select(RestDay.id, RestDay.day).where(RestDay.user_id == user.id),
    ):
        rest_ids[rest_day] = rest_id
    for row in tables['rest_day']:
        old = _old_id(row, rest_map, 'روز استراحت')
        day = _date(row.get('day'), 'تاریخ استراحت')
        if day in rest_ids:
            rest_map[old] = rest_ids[day]
            continue
        record = add(RestDay(user_id=user.id, day=day))
        rest_map[old] = record.id
        rest_ids[day] = record.id
        rest_added += 1
    counts['rest_day'] = rest_added

    if len(tables['weekly_rest']) > 1:
        fail('روزهای استراحت هفتگی')
    if tables['weekly_rest']:
        row = tables['weekly_rest'][0]
        raw_weekdays = row.get('weekdays', [])
        if not isinstance(raw_weekdays, list) or len(raw_weekdays) > 7:
            fail('روزهای استراحت هفتگی')
        weekdays = sorted({
            _integer(day, 'روز استراحت هفتگی', 0, 6) for day in raw_weekdays
        })
        setting = db.session.get(WeeklyRest, user.id)
        if setting is None:
            db.session.add(WeeklyRest(user_id=user.id, weekdays=weekdays))
        else:
            setting.weekdays = weekdays

    attempt_map = {}
    for row in tables['practice_attempt']:
        old = _old_id(row, attempt_map, 'تمرین')
        course_id = _reference(course_map, row, 'course_id', 'درس تمرین')
        questions = _questions(row.get('questions'))
        record = add(PracticeAttempt(
            user_id=user.id, course_id=course_id,
            created_at=_datetime(row.get('created_at'), 'زمان تمرین'),
            kind=_text(row.get('kind'), 'نوع تمرین', 25),
            grade=_integer(row.get('grade'), 'پایهٔ تمرین', 1, 13, optional=True),
            minutes=_integer(row.get('minutes'), 'مدت تمرین', 1, 1000),
            questions=questions,
            results=_results(row.get('results'), len(questions)),
        ))
        attempt_map[old] = record.id
    counts['practice_attempt'] = len(attempt_map)

    plan_map = {}
    for row in tables['plan']:
        old = _old_id(row, plan_map, 'برنامه')
        start_day = _date(row.get('start_day'), 'شروع برنامه')
        end_day = _date(row.get('end_day'), 'پایان برنامه')
        if start_day > end_day:
            fail('بازهٔ برنامه')
        status = row.get('status')
        if status not in PLAN_STATUSES:
            fail('وضعیت برنامه')
        record = add(Plan(
            user_id=user.id, created_at=_datetime(row.get('created_at'), 'زمان برنامه'),
            start_day=start_day, end_day=end_day, revision=next_revision, status=status,
            unallocated=_unallocated(row.get('unallocated'), course_map),
        ))
        plan_map[old] = record.id
    counts['plan'] = len(plan_map)

    item_map, item_course = {}, {}
    for row in tables['plan_item']:
        old = _old_id(row, item_map, 'جلسهٔ برنامه')
        plan_id = _reference(plan_map, row, 'plan_id', 'برنامهٔ جلسه')
        course_id = _reference(course_map, row, 'course_id', 'درس جلسه')
        topic_id = _reference(topic_map, row, 'topic_id', 'مبحث جلسه', optional=True)
        if topic_id is not None and topic_course[topic_id] != course_id:
            fail('مبحث جلسه')
        task_id = _reference(task_map, row, 'task_id', 'فعالیت جلسه', optional=True)
        if task_id is not None and task_course[task_id] != course_id:
            fail('فعالیت جلسه')
        record = add(PlanItem(
            user_id=user.id, plan_id=plan_id, course_id=course_id, topic_id=topic_id,
            task_id=task_id, label=_text(row.get('label'), 'عنوان جلسه', 180),
            day=_date(row.get('day'), 'روز جلسه'),
            start_minute=_integer(row.get('start_minute'), 'ساعت جلسه', 0, 1439),
            minutes=_integer(row.get('minutes'), 'مدت جلسه', 1, 1440),
            score=_number(row.get('score'), 'امتیاز جلسه', 0, 1000),
            due=_optional_date(row.get('due'), 'مهلت جلسه'),
            release=_date(row.get('release'), 'موعد مرور جلسه'),
            retired=_boolean(row.get('retired', False), 'بازنشستگی جلسه'),
        ))
        item_map[old] = record.id
        item_course[record.id] = course_id
    counts['plan_item'] = len(item_map)

    activity_map = {}
    activity_items = set()
    for row in tables['activity']:
        old = _old_id(row, activity_map, 'ثبت مطالعه')
        course_id = _reference(course_map, row, 'course_id', 'درس ثبت مطالعه')
        topic_id = _reference(topic_map, row, 'topic_id', 'مبحث ثبت مطالعه', optional=True)
        if topic_id is not None and topic_course[topic_id] != course_id:
            fail('مبحث ثبت مطالعه')
        task_id = _reference(task_map, row, 'task_id', 'فعالیت ثبت مطالعه', optional=True)
        if task_id is not None and task_course[task_id] != course_id:
            fail('فعالیت ثبت مطالعه')
        item_id = _reference(item_map, row, 'item_id', 'جلسهٔ ثبت مطالعه', optional=True)
        if item_id is not None:
            if item_id in activity_items or item_course[item_id] != course_id:
                fail('جلسهٔ ثبت مطالعه')
            activity_items.add(item_id)
        status = row.get('status')
        if status not in ACTIVITY_STATUSES:
            fail('وضعیت مطالعه')
        record = add(Activity(
            user_id=user.id, course_id=course_id, topic_id=topic_id, task_id=task_id,
            item_id=item_id, day=_date(row.get('day'), 'روز مطالعه'),
            start_minute=_integer(row.get('start_minute'), 'ساعت مطالعه', 0, 1439),
            minutes=_integer(row.get('minutes'), 'مدت مطالعه', 0, 100_000),
            status=status,
            focus=_integer(row.get('focus'), 'تمرکز', 0, 100, optional=True),
            energy=_integer(row.get('energy'), 'انرژی', 0, 100, optional=True),
            mastery=_integer(row.get('mastery'), 'تسلط', 0, 100, optional=True),
            note=_text(row.get('note', ''), 'یادداشت مطالعه', 400, required=False),
        ))
        activity_map[old] = record.id
    counts['activity'] = len(activity_map)

    timing_activities = set()
    for row in tables['study_timing']:
        old_activity = _integer(row.get('activity_id'), 'ثبت زمان‌دار', 1, MAX_ID)
        if old_activity not in activity_map or activity_map[old_activity] in timing_activities:
            fail('زمان مطالعه')
        activity_id = activity_map[old_activity]
        timing_activities.add(activity_id)
        add(StudyTiming(
            activity_id=activity_id, user_id=user.id,
            seconds=_integer(row.get('seconds'), 'ثانیه‌های مطالعه', 1, 1_000_000_000),
        ))
    counts['study_timing'] = len(timing_activities)

    if len(tables['study_timer']) > 1:
        fail('تایمر مطالعه')
    counts['study_timer'] = 0
    if tables['study_timer'] and db.session.get(StudyTimer, user.id) is None:
        row = tables['study_timer'][0]
        course_id = _reference(course_map, row, 'course_id', 'درس تایمر')
        topic_id = _reference(topic_map, row, 'topic_id', 'مبحث تایمر', optional=True)
        if topic_id is not None and topic_course[topic_id] != course_id:
            fail('مبحث تایمر')
        zone = _text(row.get('timezone'), 'منطقهٔ زمانی تایمر', 80)
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            fail('منطقهٔ زمانی تایمر')
        add(StudyTimer(
            user_id=user.id, course_id=course_id, topic_id=topic_id,
            token=_text(row.get('token'), 'نشانهٔ تایمر', 64),
            started_at=_integer(row.get('started_at'), 'شروع تایمر', 0, 4_102_444_800),
            running_since=_integer(
                row.get('running_since'), 'ادامهٔ تایمر', 0, 4_102_444_800, optional=True,
            ),
            elapsed_seconds=_integer(row.get('elapsed_seconds', 0), 'زمان تایمر', 0, 1_000_000_000),
            timezone=zone,
        ))
        counts['study_timer'] = 1

    if photo_bytes is not None:
        photo = db.session.get(DashboardPhoto, user.id)
        if photo is None:
            add(DashboardPhoto(user_id=user.id, image=photo_bytes))
        else:
            photo.image = photo_bytes
        counts['dashboard_photo'] = 1
    else:
        counts['dashboard_photo'] = 0

    for field, value in profile.items():
        if field == 'weights':
            user.weights = dict(value)
        else:
            setattr(user, field, value)
    return counts
