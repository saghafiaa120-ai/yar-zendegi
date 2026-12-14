from collections import defaultdict
from datetime import timedelta
from statistics import mean


def exam_readiness(courses, logs, today):
    history = defaultdict(list)
    for log in logs:
        if log.topic_id and log.minutes:
            history[log.topic_id].append(log)
    exams = sorted(
        ((course, task) for course in courses for task in course.tasks
         if task.kind == 'exam' and not task.done and task.due >= today),
        key=lambda pair: pair[1].due,
    )
    result = []
    for course, exam in exams[:8]:
        topics = [exam.topic] if exam.topic else course.topics
        covered = [topic for topic in topics if history[topic.id]]
        fresh = [
            topic for topic in covered
            if max(log.day for log in history[topic.id]) >= today - timedelta(days=7)
        ]
        grades = [task.grade * 5 for task in course.tasks if task.grade is not None and task.due <= today][-3:]
        evidence = []
        reasons = []
        if topics:
            evidence.extend((mean(topic.mastery for topic in topics), 100 * len(fresh) / len(topics)))
            reasons.append(f'{len(covered)} از {len(topics)} مبحث سابقهٔ مطالعه دارد')
            reasons.append(f'{len(fresh)} مبحث در ۷ روز اخیر مرور شده')
        if grades:
            evidence.append(mean(grades))
            reasons.append(f'{len(grades)} نمرهٔ قبلی در برآورد لحاظ شده')
        supported = bool(covered or grades)
        confidence = 'متوسط' if grades and covered and len(covered) == len(topics) else 'پایین'
        result.append({
            'course': course, 'exam': exam, 'score': round(mean(evidence)) if supported else None,
            'confidence': confidence, 'reasons': reasons,
        })
    return result


def rate_plan(plan, course_id=None, *, include_retired=True):
    items = [
        item for item in plan.items
        if (course_id is None or item.course_id == course_id) and (include_retired or not item.retired)
    ]
    missing = [
        entry for entry in plan.unallocated if course_id is None or entry.get('course_id') == course_id
    ]
    scheduled = sum(item.minutes for item in items)
    unmet = sum(entry['minutes'] for entry in missing)
    if not scheduled + unmet:
        return None
    factors = [('پوشش زمان لازم', scheduled / (scheduled + unmet), 50)]
    due = sum(item.minutes for item in items if item.due) + sum(
        entry['minutes'] for entry in missing if entry.get('deadline')
    )
    if due:
        before_deadline = sum(item.minutes for item in items if item.due and item.day <= item.due)
        factors.append(('زمان اختصاص‌یافته پیش از مهلت', before_deadline / due, 30))
    priority_scheduled = sum(item.minutes * item.score for item in items)
    priority_missing = sum(entry['minutes'] * entry.get('score', 0) for entry in missing)
    if priority_scheduled + priority_missing and all('score' in entry for entry in missing):
        factors.append(('پوشش کارهای پراولویت', priority_scheduled / (priority_scheduled + priority_missing), 20))
    return {
        'score': round(100 * sum(value * weight for _, value, weight in factors) / sum(
            weight for _, _, weight in factors
        )),
        'scheduled': scheduled,
        'required': scheduled + unmet,
        'factors': [(label, round(value * 100)) for label, value, _ in factors],
    }
