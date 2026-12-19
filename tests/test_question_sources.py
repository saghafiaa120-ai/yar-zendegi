import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from random import Random
from unittest.mock import patch
from zoneinfo import ZoneInfo

import question_sources
from app import create_app
from models import PracticeAttempt, db
from practice import normalize
from question_sources import (
    RateLimited, SourceUnavailable, classify_subject, course_subjects, konkur_questions,
    load_konkur_bank, plain_text, web_questions, _parse_generated,
)


def bank_item(identifier, subject, prompt, exam='riazi_nobat1'):
    return {
        'id': identifier, 'exam': exam, 'subject': subject, 'prompt': prompt,
        'choices': ['گزینه ۱', 'گزینه ۲', 'گزینه ۳', 'گزینه ۴'], 'answer': 1,
    }


class QuestionSourcesTest(unittest.TestCase):
    def test_plain_text_converts_common_latex(self):
        self.assertEqual(plain_text('$\\frac{1}{2} + \\sqrt{4}$'), '(1)/(2) + √(4)')
        self.assertEqual(plain_text('x^{2} + 3'), 'x² + 3')
        self.assertEqual(plain_text('cos(210^°)'), 'cos(210°)')
        self.assertEqual(plain_text('H2 + Br2 \\rightleftharpoons 2HBr'), 'H2 + Br2 ⇌ 2HBr')

    def test_course_subjects_mapping(self):
        self.assertEqual(course_subjects('ریاضی دهم'), ('math',))
        self.assertEqual(course_subjects('زیست‌شناسی'), ('biology',))
        self.assertEqual(course_subjects('انگلیسی'), ('english',))
        self.assertEqual(course_subjects('علوم تجربی'), ('physics', 'chemistry', 'biology'))
        self.assertEqual(course_subjects('نجوم'), ())

    def test_subject_classification_filters_noise(self):
        self.assertEqual(classify_subject('مقدار مشتق تابع در نقطه x برابر چند است؟', 'riazi_nobat1'), 'math')
        self.assertEqual(classify_subject('سرعت و شتاب جسمی با نیروی ثابت چند است؟', 'riazi_nobat1'), 'physics')
        self.assertEqual(classify_subject('یاخته‌های دستگاه عصبی و هورمون‌های غده', 'tajrobi_nobat1'), 'biology')
        self.assertEqual(classify_subject('Writing a paper is generally ... difficult as teaching.', 'zaban_nobat1'), 'english')
        self.assertEqual(classify_subject('Анна всегда заботится о своих друзьях.', 'zaban_nobat1'), 'other')
        self.assertEqual(classify_subject('Bei der Wahl der Temperatur ist nicht ...', 'zaban_nobat1'), 'other')
        self.assertEqual(classify_subject('در مقابل کدام گزینه مغالطه‌ای که رخ دهد به‌درستی آمده است؟', 'ensani_nobat2'), 'other')
        self.assertEqual(classify_subject('مقدار شاخص قیمت‌ها معادل ۳۶۰٬۰۰۰ تومان است.', 'ensani_nobat1'), 'other')

    def test_konkur_questions_use_cache_and_topic(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / 'bank.json'
            items = [
                bank_item('a1', 'math', 'حد تابع در نقطه صفر را حساب کن.'),
                bank_item('a2', 'math', 'حد عبارت مثلثاتی را به دست بیاور.'),
                bank_item('a3', 'math', 'مساحت مثلث را حساب کن.'),
                bank_item('p1', 'physics', 'نیروی وارد بر جسم چند نیوتن است؟'),
            ]
            cache.write_text(json.dumps(items, ensure_ascii=False), encoding='utf-8')
            bank = load_konkur_bank(cache)
            self.assertEqual(len(bank), 4)
            picked = konkur_questions(cache, 'ریاضی دهم', 'حد', 10, 20, Random(4))
            self.assertTrue(2 <= len(picked) <= 4)
            self.assertTrue(all(question['kind'] == 'choice' for question in picked))
            self.assertTrue(all(question['source'].startswith('بانک سؤال واقعی') for question in picked))
            self.assertTrue(any('حد' in question['prompt'] for question in picked))
            self.assertTrue(all(question['answer'] in question['choices'] for question in picked))
            with self.assertRaises(SourceUnavailable):
                konkur_questions(cache, 'موسیقی سنتی', '', 10, 20, Random(4))

    def test_generated_json_validation(self):
        content = '```json\n[{"prompt":"سؤال یک؟","choices":["الف","ب","ج","د"],"answer":2,"explanation":"چون ب درست است."},' \
                  '{"prompt":"سؤال دو؟","choices":["۱","۲","۳","۴"],"answer":4,"explanation":"چون ۴."}]\n```'
        questions = _parse_generated(content, 5)
        self.assertEqual(len(questions), 2)
        self.assertEqual(questions[0]['answer'], 'ب')
        self.assertEqual(questions[1]['answer'], '۴')
        with self.assertRaises(ValueError):
            _parse_generated('پاسخ نامعتبر', 3)

    def test_web_questions_cache_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / 'web.json'
            key = f'{normalize("ریاضی")}|{normalize("مشتق")}|10|3'
            cached = {'entries': {key: {'created': time.time(), 'questions': [
                {'prompt': 'سؤال ذخیره‌شده', 'answer': 'الف', 'choices': ['الف', 'ب', 'ج', 'د'],
                 'explanation': '', 'expression': '', 'kind': 'choice', 'source': 'وب'},
            ]}}, 'last_call': time.time()}
            cache.write_text(json.dumps(cached, ensure_ascii=False), encoding='utf-8')
            questions = web_questions('ریاضی', 'مشتق', 10, 15, Random(1), cache_path=cache)
            self.assertEqual(questions[0]['prompt'], 'سؤال ذخیره‌شده')
            cache.write_text(json.dumps({'entries': {}, 'last_call': time.time()}), encoding='utf-8')
            with self.assertRaises(RateLimited) as caught:
                web_questions('ریاضی', 'حد', 10, 15, Random(1), cache_path=cache)
            self.assertGreater(caught.exception.retry_after, 0)

    def test_concurrent_web_questions_do_not_lose_cache_entries(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / 'web.json'
            barrier = threading.Barrier(2)
            generated = json.dumps([
                {'prompt': 'سؤال یک؟', 'choices': ['الف', 'ب', 'ج', 'د'], 'answer': 1, 'explanation': 'الف'},
                {'prompt': 'سؤال دو؟', 'choices': ['۱', '۲', '۳', '۴'], 'answer': 2, 'explanation': '۲'},
            ], ensure_ascii=False)
            results, errors = [], []

            def fake_model(prompt):
                barrier.wait(timeout=5)
                return generated

            def worker(topic):
                try:
                    results.append(web_questions(
                        'ریاضی', topic, 10, 15, Random(1), cache_path=cache,
                    ))
                except Exception as exc:
                    errors.append(exc)

            with patch('question_sources._find_wiki_text', return_value=('عنوان', 'متن ' * 100)), \
                 patch('question_sources._ask_model', side_effect=fake_model), \
                 patch.object(question_sources, 'WEB_COOLDOWN_SECONDS', 0):
                threads = [threading.Thread(target=worker, args=(topic,)) for topic in ('مشتق', 'حد')]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=10)
            self.assertFalse(errors)
            self.assertEqual(len(results), 2)
            saved = json.loads(cache.read_text(encoding='utf-8'))
            self.assertEqual(len(saved['entries']), 2)
            self.assertTrue(all(len(entry['questions']) == 2 for entry in saved['entries'].values()))
            self.assertEqual([path.name for path in Path(folder).iterdir() if path.name.endswith('.tmp')], [])

    def test_concurrent_konkur_load_fetches_once_and_writes_atomically(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / 'bank.json'
            calls, errors, results = [], [], []
            calls_lock = threading.Lock()
            rows = [{
                'id': 'q1', 'exam_name': 'riazi_nobat1',
                'question': 'مقدار مشتق تابع در نقطهٔ صفر چند است؟',
                'choices': json.dumps(['۱', '۲', '۳', '۴'], ensure_ascii=False),
                'answer_key': '1',
            }]

            def fake_fetch():
                with calls_lock:
                    calls.append(1)
                time.sleep(0.15)
                return rows

            def worker():
                try:
                    results.append(load_konkur_bank(cache))
                except Exception as exc:
                    errors.append(exc)

            with patch('question_sources._fetch_konkur_rows', side_effect=fake_fetch):
                first = threading.Thread(target=worker)
                second = threading.Thread(target=worker)
                first.start()
                time.sleep(0.03)
                second.start()
                first.join(timeout=10)
                second.join(timeout=10)
            self.assertFalse(errors)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0], results[1])
            self.assertTrue(json.loads(cache.read_text(encoding='utf-8')))
            self.assertEqual([path.name for path in Path(folder).iterdir() if path.name.endswith('.tmp')], [])


class PracticeSourceFlowTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            'TESTING': True, 'SECRET_KEY': 'test-only', 'WTF_CSRF_ENABLED': False,
            'SQLALCHEMY_DATABASE_URI': 'sqlite://',
        })
        self.client = self.app.test_client()
        self.client.post('/register', data={'name': 'نیلوفر', 'email': 'test@example.com', 'password': 'test-password-123', 'grade': '10'})
        self.client.post('/courses', data={'name': 'ریاضی', 'importance': 90, 'coefficient': 5, 'target_grade': 18, 'goal_alignment': 80})

    def test_konkur_origin_saves_and_grades_choice_attempt(self):
        sample = [{
            'prompt': 'حد تابع چند است؟', 'answer': '۲', 'explanation': 'پاسخ درست گزینهٔ ۲ است.',
            'expression': '', 'choices': ['۱', '۲', '۳', '۴'], 'kind': 'choice', 'source': 'بانک سؤال واقعی',
        }]
        with patch('app.konkur_questions', return_value=sample):
            response = self.client.post('/courses/1/practice', data={
                'action': 'generate', 'origin': 'konkur', 'grade': '10', 'minutes': 10,
            })
        self.assertEqual(response.status_code, 302)
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn('بانک سؤال کنکور ۱۴۰۴', page)
        self.assertIn('حد تابع چند است؟', page)
        graded = self.client.post(response.location, data={'answer-0': '۲'}, follow_redirects=True)
        self.assertIn('۱ از ۱ پاسخ درست', graded.get_data(as_text=True))
        with self.app.app_context():
            attempt = db.session.get(PracticeAttempt, 1)
            self.assertEqual(attempt.kind, 'konkur')
            self.assertEqual(attempt.results[0]['status'], 'correct')

    def test_web_failure_falls_back_to_local_generator(self):
        with patch('app.web_questions', side_effect=SourceUnavailable('سرویس در دسترس نیست.')):
            response = self.client.post('/courses/1/practice', data={
                'action': 'generate', 'origin': 'web', 'grade': '10', 'minutes': 10, 'kind': 'equation',
            }, follow_redirects=True)
        text = response.get_data(as_text=True)
        self.assertIn('سؤال‌ها با سؤال‌ساز محلی ساخته شدند', text)
        self.assertIn('بازگشت به ساخت تمرین', text)
        with self.app.app_context():
            attempt = db.session.scalar(db.select(PracticeAttempt))
            self.assertEqual(attempt.kind, 'equation')
            self.assertGreaterEqual(len(attempt.questions), 2)


if __name__ == '__main__':
    unittest.main()
