from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil
from statistics import mean

from ortools.sat.python import cp_model

from models import DEFAULT_WEIGHTS


FACTOR_NAMES = {
    'urgency': 'نزدیکی مهلت', 'importance': 'اهمیت درس', 'coefficient': 'ضریب درس',
    'grades': 'فاصلهٔ نمره تا هدف', 'mastery': 'شکاف تسلط', 'volume': 'حجم باقی‌مانده',
    'pace': 'زمان یادگیری بیشتر از تخمین', 'difficulty': 'سختی مبحث',
    'review': 'نیاز به مرور', 'capacity': 'فشار ظرفیت', 'focus': 'تناسب با ساعت تمرکز',
    'overdue': 'عقب‌افتادگی', 'goal': 'اولویت از نظر تو',
}
REVIEW_INTERVALS = (1, 3, 7, 14)


@dataclass(frozen=True)
class Work:
    course_id: int
    topic_id: int | None
    task_id: int | None
    label: str
    release: date
    due: date | None
    remaining: int
    difficulty: int
    score: float
    reasons: tuple
    coverage: int


def minutes_now(now):
    return now.hour * 60 + now.minute


def windows(user, commitments, day, now):
    start = user.start_minute
    if day == now.date():
        start = max(start, minutes_now(now) + 1)
    end = user.end_minute
    busy = sorted(
        (block.start_minute, block.end_minute) for block in commitments
        if block.day == day or (block.weekly and block.day <= day and block.day.weekday() == day.weekday())
    )
    free = []
    for left, right in busy:
        if right <= start or left >= end:
            continue
        if left > start:
            free.append((start, left))
        start = max(start, right)
    if start < end:
        free.append((start, end))
    return free


def focus_hour(user, logs):
    groups = defaultdict(list)
    for log in logs:
        ratings = [value for value in (log.focus, log.energy) if value is not None]
        if log.minutes > 0 and ratings:
            groups[log.start_minute // 180].append(mean(ratings))
    supported = {hour: mean(values) for hour, values in groups.items() if len(values) >= 5}
    if not supported:
        return user.focus_minute
    best = max(supported, key=lambda hour: (supported[hour], -abs(hour * 180 + 90 - user.focus_minute)))
    return best * 180 + 90


def available_slots(user, commitments, day, now, preferred, spent=0):
    stride = user.session_minutes + user.break_minutes
    free = windows(user, commitments, day, now)
    starts = [
        start for left, right in free
        for start in range(ceil(left / 5) * 5, right - stride + 1, stride)
    ]
    available_minutes = sum(right - left for left, right in free)
    count = min(
        max(0, available_minutes - user.reserve_minutes) // stride,
        max(0, user.daily_limit - spent) // user.session_minutes,
    )
    return sorted(starts, key=lambda start: (abs(start - preferred), start))[:count]


def make_work(user, courses, logs, today, capacity, preferred):
    weights = DEFAULT_WEIGHTS | user.weights
    actual_task = defaultdict(int)
    reviews = defaultdict(list)
    pace_data = defaultdict(list)
    for log in logs:
        if log.minutes <= 0:
            continue
        actual_task[log.task_id] += log.minutes
        if log.topic_id:
            reviews[log.topic_id].append(log.day)
        if log.status == 'done' and log.item and log.item.minutes > 0 and log.day >= today - timedelta(days=180):
            pace_data[log.course_id].append(log.minutes / log.item.minutes)
    jobs = []
    for course in courses:
        recent_grades = [task.grade for task in course.tasks if task.grade is not None][-5:]
        ratios = pace_data[course.id]
        pace = max(.8, min(1.7, mean(ratios))) if len(ratios) >= 5 else 1
        active_topics = {task.topic_id for task in course.tasks if not task.done}
        all_mastery = mean(topic.mastery for topic in course.topics) if course.topics else None
        for task, topic in (
            [(task, task.topic) for task in course.tasks if not task.done]
            + [(None, topic) for topic in course.topics if topic.id not in active_topics or reviews[topic.id]]
        ):
            history = sorted(set(reviews[topic.id])) if topic else []
            interval = REVIEW_INTERVALS[min(max(len(history) - 1, 0), len(REVIEW_INTERVALS) - 1)]
            review_day = history[-1] + timedelta(days=interval) if history else None
            due = task.due if task else None
            days = (due - today).days if due else None
            release = today if task or review_day is None else review_day
            difficulty = topic.difficulty if topic else 50
            if task:
                remaining = ceil(task.estimate * pace) - actual_task[task.id]
            else:
                remaining = min(topic.estimate, user.session_minutes) if history else ceil(topic.estimate * pace)
            if remaining <= 0:
                continue
            mastery = topic.mastery if topic else all_mastery
            values = {
                'urgency': max(0, 100 * (1 - max(days, 0) / 14)) if days is not None else None,
                'importance': course.importance,
                'coefficient': course.coefficient * 20,
                'grades': max(0, (course.target_grade - mean(recent_grades)) * 5) if recent_grades else None,
                'mastery': 100 - mastery if mastery is not None else None,
                'volume': min(100, 100 * remaining / 180),
                'pace': min(100, max(0, (pace - 1) * 100)) if len(ratios) >= 5 else None,
                'difficulty': topic.difficulty if topic else None,
                'review': min(100, max(0, (today - history[-1]).days / interval * 100)) if history else None,
                'capacity': min(100, remaining * 100 / max(1, capacity)),
                'focus': 100 - min(100, abs(preferred - (user.start_minute + user.end_minute) / 2) / 4),
                'overdue': max(0, min(100, -days * 20)) if days is not None else None,
                'goal': course.goal_alignment,
            }
            factors = [
                (key, values[key] * weight) for key, weight in weights.items()
                if weight and values[key] is not None
            ]
            total = sum(weights[key] for key, _ in factors)
            score = round(sum(points for _, points in factors) / total, 1) if total else 0
            reasons = tuple(FACTOR_NAMES[key] for key, points in sorted(factors, key=lambda factor: -factor[1])[:3] if points)
            action = ('آمادگی برای ' if task.kind == 'exam' else 'تکلیف · ') + task.name if task else (
                'مرور · ' + topic.name if history else 'مطالعهٔ ' + topic.name
            )
            jobs.append(Work(
                course.id, topic.id if topic else None, task.id if task else None, action,
                release, due, remaining, difficulty, score, reasons,
                round(total * 100 / sum(weights.values())) if sum(weights.values()) else 0,
            ))
    return sorted(jobs, key=lambda job: (-job.score, job.due is None, job.due, job.label))


def solve(user, commitments, jobs, start, end, now, preferred, spent_by_day=None):
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    spent_by_day = spent_by_day or {}
    slots = {
        day: available_slots(user, commitments, day, now, preferred, spent_by_day.get(day, 0))
        for day in days
    }
    model = cp_model.CpModel()
    by_day, by_job, objective = defaultdict(list), defaultdict(list), []
    for index, job in enumerate(jobs):
        sessions = ceil(job.remaining / user.session_minutes)
        for offset, day in enumerate(days):
            if not slots[day] or day < job.release or (job.due and job.due >= now.date() and day > job.due):
                continue
            count = model.new_int_var(0, min(sessions, len(slots[day])), f'n_{index}_{offset}')
            first = model.new_bool_var(f'first_{index}_{offset}')
            model.add(count >= first)
            model.add(count == 0).only_enforce_if(first.Not())
            by_day[day].append((index, count))
            by_job[index].append(count)
            # Reward coverage first, add a small preference for early days and distributed practice.
            objective.extend((count * (100 + round(job.score * 10) + len(days) - offset), first * 15))
        if by_job[index]:
            model.add(sum(by_job[index]) <= sessions)
    for day, variables in by_day.items():
        model.add(sum(count for _, count in variables) <= len(slots[day]))
    model.maximize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 3
    solver.parameters.num_search_workers = 1
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError('زمان‌بند به پاسخ قابل استفاده نرسید. دوباره تلاش کنید.')
    remaining = [job.remaining for job in jobs]
    items = []
    for day in days:
        scheduled = [
            index for index, count in by_day[day] for _ in range(solver.value(count))
        ]
        scheduled.sort(key=lambda index: (-jobs[index].difficulty, -jobs[index].score))
        for index, start_minute in zip(scheduled, slots[day]):
            job = jobs[index]
            length = min(remaining[index], user.session_minutes)
            remaining[index] -= length
            items.append({
                'course_id': job.course_id, 'topic_id': job.topic_id, 'task_id': job.task_id,
                'label': job.label, 'day': day, 'start_minute': start_minute,
                'minutes': length, 'score': job.score, 'due': job.due, 'release': job.release,
            })
    unallocated = [
        {'label': job.label, 'minutes': left, 'course_id': job.course_id,
         'score': job.score, 'deadline': job.due.isoformat() if job.due else None, 'reason': (
            'مهلت پیش از شروع این بازه است' if job.due and now.date() <= job.due < start else
            'ظرفیت کافی پیش از مهلت یا در این بازه پیدا نشد'
        )} for job, left in zip(jobs, remaining) if left > 0 and job.release <= end
    ]
    return items, unallocated
