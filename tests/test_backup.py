import copy
import json
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image

from app import create_app
from models import PracticeAttempt, StudyTimer, db


class StudyClock(datetime):
    current = datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo('Asia/Tehran'))

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


class BackupImportTest(unittest.TestCase):
    def setUp(self):
        StudyClock.current = datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo('Asia/Tehran'))
        clock = patch('app.datetime', StudyClock)
        clock.start()
        self.addCleanup(clock.stop)
        self.app = create_app({
            'TESTING': True, 'SECRET_KEY': 'test-only', 'WTF_CSRF_ENABLED': False,
            'SQLALCHEMY_DATABASE_URI': 'sqlite://',
        })
        self.source = self.app.test_client()
        self.target = self.app.test_client()
        self.register(self.source, 'source@example.com', 'منبع', 'source-password-123')
        self.register(self.target, 'target@example.com', 'مقصد', 'target-password-123')

    def register(self, client, email, name, password):
        response = client.post('/register', data={'name': name, 'email': email, 'password': password})
        self.assertTrue(response.location.endswith('/settings'))

    def seed_source(self):
        client = self.source
        client.post('/courses', data={
            'name': 'ریاضی', 'importance': 90, 'coefficient': 5,
            'target_grade': 18.5, 'goal_alignment': 80,
        })
        client.post('/courses/1', data={
            'action': 'topic', 'name': 'حد', 'estimate': 40, 'mastery': 35, 'difficulty': 75,
        })
        client.post('/courses/1', data={
            'action': 'task', 'kind': 'exam', 'name': 'آزمون ریاضی',
            'topic_id': 1, 'due': '2026-12-18', 'estimate': 60,
        })
        client.post('/homework', data={
            'action': 'save', 'course_id': 1, 'name': 'تمرین حد', 'estimate': 40,
            'due': '2026-12-17', 'lead_days': 2, 'reminder_time': '09:00',
            'reminder_enabled': 'on', 'note': 'تمرین‌های ۱ تا ۵',
        })
        client.post('/settings', data={
            'action': 'block', 'name': 'مدرسه', 'day': '2026-12-14',
            'start_time': '09:00', 'end_time': '10:00', 'weekly': 'on',
        })
        client.post('/settings', data={'action': 'weekly-rest', 'weekday': '4'})
        client.post('/calendar?day=2026-12-15', data={'action': 'rest'})
        client.post('/calendar?day=2026-12-16', data={
            'action': 'save', 'day': '2026-12-16', 'title': 'یادداشت مرور',
            'note': 'سه سؤال منتخب', 'course_id': 1,
        })
        client.post('/calendar?day=2026-12-16', data={
            'action': 'save', 'day': '2026-12-16', 'title': 'کلاس دستی',
            'start_time': '11:00', 'end_time': '12:00', 'course_id': 1,
        })
        client.post('/activity', data={
            'course_id': 1, 'topic_id': 1, 'day': '2026-12-14', 'start_time': '08:00',
            'status': 'done', 'minutes': 20, 'focus': 80, 'energy': 70,
            'mastery': 55, 'note': 'مطالعهٔ مستقل',
        })
        client.post('/activity/timer', data={'action': 'start', 'course_id': 1, 'topic_id': 1})
        StudyClock.current += timedelta(seconds=75)
        with self.app.app_context():
            token = db.session.get(StudyTimer, 1).token
        client.post('/activity/timer', data={'action': 'finish', 'token': token, 'note': 'مرور حد'})
        response = client.post('/courses/1/practice', data={
            'grade': 12, 'minutes': 12, 'topic': 1, 'action': 'generate',
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            attempt = db.session.get(PracticeAttempt, 1)
            answer = attempt.questions[0]['answer']
        client.post(response.location, data={'answer-0': answer})
        image = BytesIO()
        Image.new('RGB', (800, 400), '#6f7a46').save(image, 'PNG')
        image.seek(0)
        client.post('/dashboard/photo', data={'photo': (image, 'study.png')})
        response = client.post('/plan', data={'start': '2026-12-14', 'horizon': 'week'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.startswith('/plan/'))

    def export(self, client):
        response = client.get('/settings/export')
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def import_payload(self, client, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        return client.post('/settings/import', data={
            'backup': (BytesIO(raw), 'backup.json'),
        }, content_type='multipart/form-data', follow_redirects=True)

    def assert_roundtrip_counts(self, source_data, target_data):
        for table in (
            'course', 'topic', 'task', 'homework_reminder', 'commitment', 'calendar_entry',
            'rest_day', 'weekly_rest', 'practice_attempt', 'plan', 'plan_item', 'activity',
            'study_timing',
        ):
            self.assertEqual(len(target_data[table]), len(source_data[table]), table)
        self.assertEqual(target_data['profile']['weights'], source_data['profile']['weights'])
        self.assertEqual(bool(target_data.get('dashboard_photo')), bool(source_data.get('dashboard_photo')))

    def test_export_import_roundtrip_remaps_ids_and_keeps_account_identity(self):
        self.seed_source()
        source_data = self.export(self.source)
        payload = copy.deepcopy(source_data)
        payload['profile']['email'] = 'attacker@example.com'
        payload['profile']['password_hash'] = 'injected'
        payload['profile']['revision'] = 999
        for row in payload['course']:
            row['user_id'] = 1
        response = self.import_payload(self.target, payload)
        self.assertIn('داده‌های پشتیبان بازیابی شد', response.get_data(as_text=True))
        target_data = self.export(self.target)
        self.assert_roundtrip_counts(source_data, target_data)
        self.assertEqual(target_data['profile']['email'], 'target@example.com')
        self.assertEqual(target_data['profile']['name'], 'منبع')
        self.assertNotEqual(target_data['profile']['timezone'], None)
        self.assertNotEqual(target_data['course'][0]['id'], source_data['course'][0]['id'])
        target_course_id = target_data['course'][0]['id']
        target_plan_id = target_data['plan'][0]['id']
        target_item_id = target_data['plan_item'][0]['id']
        self.assertEqual(target_data['topic'][0]['course_id'], target_course_id)
        self.assertEqual(target_data['task'][0]['course_id'], target_course_id)
        self.assertIn(target_data['homework_reminder'][0]['task_id'], {row['id'] for row in target_data['task']})
        self.assertEqual(target_data['calendar_entry'][0]['course_id'], target_course_id)
        self.assertEqual(target_data['practice_attempt'][0]['course_id'], target_course_id)
        self.assertEqual(target_data['plan_item'][0]['plan_id'], target_plan_id)
        self.assertEqual(target_data['plan_item'][0]['course_id'], target_course_id)
        activity_ids = {row['id'] for row in target_data['activity']}
        timing_ids = {row['activity_id'] for row in target_data['study_timing']}
        self.assertTrue(timing_ids)
        self.assertTrue(timing_ids <= activity_ids)
        self.assertEqual(len(target_data['study_timing']), 1)
        self.assertIsNotNone(target_data['practice_attempt'][0]['results'])
        self.assertEqual(self.source.get('/dashboard/photo').status_code, 200)
        self.assertEqual(self.target.get('/dashboard/photo').status_code, 200)
        self.assertEqual(len(self.export(self.source)['course']), 1)
        plan_page = self.target.get(f'/plan/{target_plan_id}').get_data(as_text=True)
        self.assertNotIn('ورودی‌ها بعد از ساخت این پیش‌نویس تغییر کرده‌اند', plan_page)
        self.assertIsNotNone(target_item_id)
        login = self.app.test_client().post('/login', data={
            'email': 'target@example.com', 'password': 'target-password-123',
        })
        self.assertTrue(login.location.endswith('/dashboard'))

    def test_import_again_adds_new_ids_and_deduplicates_rest_days(self):
        self.seed_source()
        payload = self.export(self.source)
        self.import_payload(self.target, payload)
        first = self.export(self.target)
        response = self.import_payload(self.target, payload)
        self.assertIn('بازیابی شد', response.get_data(as_text=True))
        second = self.export(self.target)
        self.assertEqual(len(second['course']), 2 * len(first['course']))
        self.assertEqual(len({row['id'] for row in second['course']}), len(second['course']))
        self.assertEqual(len(second['plan']), 2 * len(first['plan']))
        self.assertEqual(len(second['study_timing']), 2 * len(first['study_timing']))
        self.assertEqual(len(second['rest_day']), len(first['rest_day']))

    def test_invalid_files_are_rejected_without_partial_changes(self):
        self.seed_source()
        valid = copy.deepcopy(self.export(self.source))
        self.target.post('/courses', data={
            'name': 'درس فعلی', 'importance': 50, 'coefficient': 2,
            'target_grade': 15, 'goal_alignment': 40,
        })
        before = self.export(self.target)

        bad_json = self.target.post('/settings/import', data={
            'backup': (BytesIO(b'not-json'), 'bad.json'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn('JSON معتبر', bad_json.get_data(as_text=True))

        empty = self.target.post('/settings/import', data={}, content_type='multipart/form-data',
                                 follow_redirects=True)
        self.assertIn('فایل پشتیبان JSON انتخاب کن', empty.get_data(as_text=True))

        bad_reference = copy.deepcopy(valid)
        bad_reference['topic'][0]['course_id'] = 987654
        response = self.import_payload(self.target, bad_reference)
        self.assertIn('فایل پشتیبان معتبر نیست', response.get_data(as_text=True))

        cross_account = copy.deepcopy(valid)
        cross_account['course'] = []
        response = self.import_payload(self.target, cross_account)
        self.assertIn('فایل پشتیبان معتبر نیست', response.get_data(as_text=True))

        bad_photo = copy.deepcopy(valid)
        bad_photo['dashboard_photo']['base64'] = '***'
        response = self.import_payload(self.target, bad_photo)
        self.assertIn('فایل پشتیبان معتبر نیست', response.get_data(as_text=True))

        after = self.export(self.target)
        self.assertEqual(len(after['course']), 1)
        self.assertEqual(after['course'][0]['name'], 'درس فعلی')
        self.assertEqual(after['profile']['name'], 'مقصد')
        for table in ('topic', 'task', 'plan', 'plan_item', 'activity', 'practice_attempt'):
            self.assertEqual(after[table], [], table)
        self.assertEqual(before['course'], after['course'])
        self.assertNotIn('dashboard_photo', self.target.get('/settings/export').get_json())


if __name__ == '__main__':
    unittest.main()
