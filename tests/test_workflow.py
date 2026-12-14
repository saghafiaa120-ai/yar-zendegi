import unittest
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image

from app import create_app
from models import Activity, CalendarEntry, Course, Plan, PlanItem, PracticeAttempt, StudyTimer, Task, Topic, db
from practice import grade_answer, question, recommend_topic


class StudyClock(datetime):
    current = datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo('Asia/Tehran'))

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        StudyClock.current = datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo('Asia/Tehran'))
        clock = patch('app.datetime', StudyClock)
        clock.start()
        self.addCleanup(clock.stop)
        self.app = create_app({
            'TESTING': True, 'SECRET_KEY': 'test-only', 'WTF_CSRF_ENABLED': False,
            'SQLALCHEMY_DATABASE_URI': 'sqlite://',
        })
        self.client = self.app.test_client()
        self.register(self.client, 'test@example.com')

    def register(self, client, email):
        response = client.post('/register', data={'name': 'نیلوفر', 'email': email, 'password': 'test-password-123'})
        self.assertTrue(response.location.endswith('/settings'))

    def seed_course(self):
        response = self.client.post('/courses', data={
            'name': 'ریاضی', 'importance': 90, 'coefficient': 5,
            'target_grade': 18.5, 'goal_alignment': 80,
        })
        self.assertEqual(response.status_code, 302)
        self.client.post('/courses/1', data={
            'action': 'topic', 'name': 'حد', 'estimate': 40, 'mastery': 35, 'difficulty': 75,
        })
        self.client.post('/courses/1', data={
            'action': 'task', 'kind': 'exam', 'name': 'آزمون ریاضی',
            'topic_id': 1, 'due': '2026-12-17', 'estimate': 90,
        })
        with self.app.app_context():
            self.assertEqual(db.session.get(Course, 1).name, 'ریاضی')
            self.assertEqual(db.session.get(Task, 1).estimate, 90)

    def draft(self):
        return self.client.post('/plan', data={'start': '2026-12-14', 'horizon': 'week'}).location

    def test_study_to_plan_to_report_and_replan(self):
        for path in ('/', '/courses', '/plan', '/activity', '/reports', '/settings'):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.seed_course()
        self.assertIn('پوشش عوامل', self.client.get('/courses/1').text)
        self.client.post('/settings', data={
            'action': 'block', 'name': 'مدرسه', 'day': '2026-12-14',
            'start_time': '09:00', 'end_time': '10:00', 'weekly': 'on',
        })
        first = self.draft()
        self.assertEqual(first, '/plan/1')
        with self.app.app_context():
            plan = db.session.get(Plan, 1)
            self.assertEqual(sum(item.minutes for item in plan.items), 90)
            item = plan.items[0]
            self.assertGreaterEqual(item.start_minute, 600)
            self.assertEqual(item.day, StudyClock.current.date())
            item_id, start_minute = item.id, item.start_minute
            for left, right in zip(plan.items, plan.items[1:]):
                if left.day == right.day:
                    self.assertLessEqual(left.start_minute + left.minutes + 5, right.start_minute)
        bad_move = self.client.post(first, data={
            'action': 'move', 'item_id': item_id, 'day': '2026-12-14', 'start_time': '09:30',
        }, follow_redirects=True)
        self.assertIn('در زمان آزاد جا نمی‌شوند', bad_move.text)
        good_move = self.client.post(first, data={
            'action': 'move', 'item_id': item_id, 'day': '2026-12-14', 'start_time': '16:00',
        }, follow_redirects=True)
        self.assertIn('جابه‌جا شد', good_move.text)
        self.assertIn('برنامه تأیید شد', self.client.post(first, data={'action': 'approve'}, follow_redirects=True).text)
        StudyClock.current += timedelta(hours=8, minutes=30)
        response = self.client.post('/activity', data={
            'item_id': item_id, 'status': 'partial', 'minutes': 17, 'focus': 90, 'mastery': 58,
        }, follow_redirects=True)
        self.assertIn('نتیجه ثبت شد', response.text)
        with self.app.app_context():
            self.assertEqual(db.session.get(Topic, 1).mastery, 58)
            self.assertEqual(db.session.get(Activity, 1).minutes, 17)
        self.assertIn('۱۷', self.client.get('/reports?period=day').text)
        revised = self.draft()
        self.assertEqual(revised, '/plan/2')
        with self.app.app_context():
            replacement = db.session.get(Plan, 2)
            self.assertEqual(sum(item.minutes for item in replacement.items if item.task_id == 1), 73)
            self.assertTrue(all(item.start_minute > 990 for item in replacement.items if item.day == StudyClock.current.date()))
            self.assertNotEqual(start_minute, db.session.get(PlanItem, item_id).start_minute)

    def test_isolation_and_stale_draft(self):
        self.seed_course()
        first = self.draft()
        outsider = self.app.test_client()
        self.register(outsider, 'other@example.com')
        self.assertEqual(outsider.get('/courses/1').status_code, 404)
        self.assertEqual(outsider.post(first, data={'action': 'approve'}).status_code, 404)
        self.assertEqual(outsider.get('/settings/export').json['course'], [])
        self.client.post('/courses/1', data={
            'action': 'topic', 'record_id': 1, 'name': 'حد و مشتق',
            'estimate': 75, 'mastery': 52, 'difficulty': 80,
        })
        self.assertIn('پیش‌نویس تازه بسازید', self.client.post(first, data={'action': 'approve'}, follow_redirects=True).text)
        result = self.client.post('/settings/delete-account', data={'password': 'test-password-123'})
        self.assertEqual(result.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Course, 1))
            self.assertIsNone(db.session.get(Plan, 1))
        self.assertEqual(outsider.get('/').status_code, 200)

    def test_csrf_required_by_default(self):
        secure_app = create_app({
            'TESTING': True, 'SECRET_KEY': 'test-only', 'SQLALCHEMY_DATABASE_URI': 'sqlite://',
        })
        response = secure_app.test_client().post('/register', data={'email': 'new@example.com'})
        self.assertEqual(response.status_code, 400)

    def test_dashboard_photo_is_validated_private_and_removable(self):
        image = BytesIO()
        Image.new('RGB', (1800, 900), '#6f7a46').save(image, 'PNG')
        image.seek(0)
        path = '/dashboard/photo'
        upload = self.client.post(path, data={'photo': (image, 'study.png')}, follow_redirects=True)
        self.assertIn('تصویر داشبورد ذخیره شد', upload.text)
        response = self.client.get(path)
        self.assertEqual(response.mimetype, 'image/webp')
        self.assertEqual(Image.open(BytesIO(response.data)).size, (1600, 800))
        invalid = self.client.post(path, data={'photo': (BytesIO(b'invalid'), 'fake.png')}, follow_redirects=True)
        self.assertIn('تصویر قابل خواندن نیست', invalid.text)
        self.assertEqual(self.client.get(path).data, response.data)
        other = self.app.test_client()
        self.register(other, 'photo-other@example.com')
        self.assertEqual(other.get(path).status_code, 404)
        self.assertNotIn('dashboard_photo', other.get('/settings/export').json)
        self.assertIn('dashboard_photo', self.client.get('/settings/export').json)
        self.client.post(path, data={'action': 'remove'})
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_calendar_rest_days_and_manual_reservations_influence_plans(self):
        self.seed_course()
        monday = '/calendar?day=2026-12-14'
        tuesday = '/calendar?day=2026-12-15'
        self.assertIn('تقویم مطالعه', self.client.get(monday).text)
        self.client.post('/settings', data={'action': 'weekly-rest', 'weekday': '0'})
        self.client.post(tuesday, data={'action': 'rest'})
        self.client.post(tuesday, data={
            'action': 'save', 'day': '2026-12-15', 'title': 'یادداشت مرور',
            'note': 'سه سؤال منتخب حل شود.',
        })
        self.assertIn('یادداشت مرور', self.client.get(tuesday).text)
        wednesday = '/calendar?day=2026-12-16'
        self.client.post(wednesday, data={
            'action': 'save', 'day': '2026-12-16', 'title': 'مطالعهٔ دستی',
            'start_time': '09:00', 'end_time': '11:00', 'course_id': 1,
        })
        response = self.client.post(wednesday, data={
            'action': 'save', 'day': '2026-12-16', 'title': 'تداخل',
            'start_time': '10:00', 'end_time': '10:30',
        }, follow_redirects=True)
        self.assertIn('تداخل دارد', response.text)
        plan_url = self.draft()
        self.assertIn('امتیاز تناسب برنامه', self.client.get(plan_url).text)
        with self.app.app_context():
            dates = {item.day.isoformat() for item in db.session.get(Plan, 1).items}
            self.assertTrue(dates)
            self.assertTrue(dates.isdisjoint({'2026-12-14', '2026-12-15', '2026-12-16'}))
            entry_id = db.session.scalar(db.select(CalendarEntry.id).where(CalendarEntry.course_id == 1))
        stranger = self.app.test_client()
        self.register(stranger, 'calendar-outsider@example.com')
        self.assertEqual(stranger.post(wednesday, data={'action': 'delete', 'entry_id': entry_id}).status_code, 404)
        self.client.post(wednesday, data={'action': 'delete', 'entry_id': entry_id})
        self.assertNotIn('مطالعهٔ دستی', self.client.get(wednesday).text)

    def test_timer_persists_excludes_pause_and_saves_exactly_once(self):
        self.seed_course()
        route = '/activity/timer'
        self.client.post(route, data={'action': 'start', 'course_id': 1, 'topic_id': 1})
        with self.app.app_context():
            token = db.session.get(StudyTimer, 1).token
        StudyClock.current += timedelta(seconds=31)
        self.assertIn('۰۰:۰۰:۳۱', self.client.get('/activity').text)
        self.client.post(route, data={'action': 'pause', 'token': token})
        StudyClock.current += timedelta(minutes=5)
        self.assertIn('۰۰:۰۰:۳۱', self.client.get('/activity').text)
        self.client.post(route, data={'action': 'resume', 'token': token})
        StudyClock.current += timedelta(seconds=44)
        self.client.post(route, data={'action': 'finish', 'token': token, 'note': 'مرور حد'})
        self.client.post(route, data={'action': 'finish', 'token': token})
        with self.app.app_context():
            logs = db.session.scalars(db.select(Activity)).all()
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0].timing.seconds, 75)
            self.assertIsNone(db.session.get(StudyTimer, 1))
        self.assertIn('data-actual="1.25"', self.client.get('/reports?period=day').text)

    def test_generated_practice_is_private_and_graded_only_after_submission(self):
        self.seed_course()
        url = '/courses/1/practice'
        self.assertIn('ساخت سؤال و شروع تمرین', self.client.get(url).text)
        response = self.client.post(url, data={'grade': 12, 'minutes': 12, 'topic': 1, 'action': 'generate'})
        location = response.location
        self.assertEqual(location, url + '/1')
        with self.app.app_context():
            attempt = db.session.get(PracticeAttempt, 1)
            self.assertEqual(attempt.kind, 'limit')
            self.assertEqual(len(attempt.questions), 3)
            self.assertNotIn(attempt.questions[0]['explanation'], self.client.get(location).text)
            answers = [item['answer'] for item in attempt.questions]
        outsider = self.app.test_client()
        self.register(outsider, 'practice-outsider@example.com')
        self.assertEqual(outsider.get(location).status_code, 404)
        submitted = {'answer-0': answers[0], 'answer-1': '1/0'}
        result = self.client.post(location, data=submitted, follow_redirects=True)
        self.assertIn('۱ از ۳ پاسخ درست', result.text)
        self.assertIn('قالب عددی خوانده نشد', result.text)
        self.assertIn('بی‌پاسخ', result.text)
        self.assertIn('پاسخ درست', result.text)
        self.client.post(location, data={'answer-0': '0'})
        self.assertIn('۱ از ۳ پاسخ درست', self.client.get(location).text)

    def test_practice_from_text_and_equivalent_answers(self):
        self.seed_course()
        response = self.client.post('/courses/1/practice', data={
            'grade': '', 'minutes': 10, 'action': 'from-text',
            'source': 'گیاهان با فتوسنتز انرژی نور را ذخیره می‌کنند. سلول واحد ساختاری موجودات زنده است.',
        })
        self.assertEqual(response.location, '/courses/1/practice/1')
        with self.app.app_context():
            attempt = db.session.get(PracticeAttempt, 1)
            self.assertEqual(attempt.kind, 'text')
            self.assertEqual(len(attempt.questions), 2)
            answer = attempt.questions[0]['answer']
        self.assertIn('۱ از ۲ پاسخ درست', self.client.post(
            response.location, data={'answer-0': answer}, follow_redirects=True,
        ).text)
        question_data = question('کسر', '3/4', 'توضیح')
        for value in ('۶/۸', '۰٫۷۵', '0.75', '+3/4'):
            self.assertEqual(grade_answer(question_data, value), 'correct')
        self.assertEqual(recommend_topic('ریاضی', 'حد و پیوستگی', 12), 'limit')
        self.assertIsNone(recommend_topic('ریاضی', 'حد و پیوستگی', 7))

    def test_homework_reminder_calendar_and_completion(self):
        self.seed_course()
        self.assertIn('یادآوری تکلیف', self.client.get('/homework').text)
        data = {
            'action': 'save', 'course_id': 1, 'name': 'تمرین نامعادله', 'estimate': 50,
            'due': '2026-12-17', 'lead_days': 3, 'reminder_time': '09:00',
            'reminder_enabled': 'on', 'note': 'پرسش‌های ۱ تا ۵',
        }
        saved = self.client.post('/homework', data=data, follow_redirects=True)
        self.assertIn('تمرین نامعادله', saved.text)
        self.assertEqual(self.client.get('/homework/reminders').json, [])
        self.assertIn('تمرین نامعادله', self.client.get('/calendar?day=2026-12-17').text)
        draft = self.draft()
        with self.app.app_context():
            plan = db.session.get(Plan, 1)
            self.assertTrue(any(item.task_id == 2 for item in plan.items))
        stranger = self.app.test_client()
        self.register(stranger, 'homework-outsider@example.com')
        self.assertEqual(stranger.post('/homework', data={'action': 'complete', 'task_id': 2}).status_code, 404)
        StudyClock.current += timedelta(hours=1)
        alerts = self.client.get('/homework/reminders').json
        self.assertEqual([item['title'] for item in alerts], ['تمرین نامعادله'])
        self.assertEqual(stranger.get('/homework/reminders').json, [])
        self.client.post('/homework', data={'action': 'complete', 'task_id': 2})
        self.assertEqual(self.client.get('/homework/reminders').json, [])
        self.assertNotIn('تمرین نامعادله', self.client.get('/calendar?day=2026-12-17').text)
        self.assertIn('پیش‌نویس تازه بسازید', self.client.post(draft, data={'action': 'approve'}, follow_redirects=True).text)
        self.client.post('/homework', data={'action': 'reopen', 'task_id': 2})
        self.assertEqual(len(self.client.get('/homework/reminders').json), 1)
        self.client.post('/homework', data={key: value for key, value in (data | {'task_id': 2}).items()
                                           if key != 'reminder_enabled'})
        self.assertEqual(self.client.get('/homework/reminders').json, [])


if __name__ == '__main__':
    unittest.main()
