"""Question sources beyond the offline generator.

Two optional sources are provided:

* ``konkur`` — real multiple-choice questions from the public Konkur 1404
  dataset (``PersianML/persian-konkur-1404`` on Hugging Face, MIT licence),
  cached locally so later runs work offline.
* ``web`` — searches Persian Wikipedia for the lesson/topic, then asks a free
  OpenAI-compatible text endpoint (no API key required by default) to write
  fresh multiple-choice questions based on the retrieved text.
"""

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from practice import normalize, question


class SourceUnavailable(RuntimeError):
    """Raised when an external question source cannot provide questions."""


class RateLimited(SourceUnavailable):
    """Raised when the free AI endpoint asks the caller to wait before retrying."""

    def __init__(self, retry_after):
        self.retry_after = max(1, int(retry_after))
        super().__init__(
            f'سرویس رایگان هوش مصنوعی هر ۴۵ ثانیه یک بار پاسخ می‌دهد؛ '
            f'حدود {self.retry_after} ثانیهٔ دیگر دوباره تلاش کن.'
        )


_CACHE_LOCKS = {}
_CACHE_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(path):
    key = os.path.normcase(os.path.abspath(str(path)))
    with _CACHE_LOCKS_GUARD:
        lock = _CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _CACHE_LOCKS[key] = lock
        return lock


@contextmanager
def cache_lock(cache_path, timeout=30):
    """Serialize cache read/modify/write cycles across threads and processes."""
    cache = Path(cache_path)
    cache.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = _thread_lock_for(cache)
    if not thread_lock.acquire(timeout=timeout):
        raise TimeoutError('Could not acquire cache lock.')
    fd = None
    try:
        lock_path = cache.with_name(cache.name + '.lock')
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
        if os.name == 'nt':
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b'\0')
            deadline = time.monotonic() + timeout
            while True:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Could not acquire cache lock.')
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd is not None:
            try:
                if os.name == 'nt':
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)
        thread_lock.release()


def _atomic_write_json(cache_path, data):
    """Write JSON to a temporary file and atomically replace the cache file."""
    cache = Path(cache_path)
    cache.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix='.' + cache.name + '.', suffix='.tmp', dir=str(cache.parent),
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(10):
            try:
                os.replace(temp_name, cache)
                break
            except PermissionError:
                if os.name != 'nt' or attempt == 9:
                    raise
                time.sleep(0.05)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


KONKUR_DATASET = 'PersianML/persian-konkur-1404'
KONKUR_CACHE_MAX_AGE = 7 * 24 * 3600
USER_AGENT = 'Yar-e-Zendegi/1.0 (local study planner)'
DEFAULT_AI_URL = 'https://text.pollinations.ai/openai'
DEFAULT_AI_MODEL = 'openai-fast'

EXAM_LABELS = {
    'riazi': 'گروه ریاضی', 'tajrobi': 'گروه تجربی', 'ensani': 'گروه انسانی',
    'zaban': 'گروه زبان', 'honar': 'گروه هنر',
}
ROUND_LABELS = {'nobat1': 'نوبت اول', 'nobat2': 'نوبت دوم'}

SUBJECT_KEYWORDS = {
    'math': (
        'معادله', 'تابع', 'توابع', 'مشتق', 'پیوستگی', 'انتگرال', 'ماتریس', 'احتمال', 'دنباله',
        'هندسه', 'مثلث', 'دایره', 'مساحت', 'حجم', 'مجموعه', 'چند جمله', 'چندجمله', 'لگاریتم',
        'مثلثات', 'بردارها', 'بردارهای', 'مختصات', 'نامعادله', 'قدر مطلق', 'تصاعد', 'آمار',
        'جایگشت', 'درجه دوم', 'زاویه', 'مثلثاتی', 'عدد', 'اعداد', 'جبر', 'شیب', 'سهمی',
        'بیضی', 'هذلولی', 'وتر', 'شعاع', 'استوانه', 'مخروط', 'هرم', 'منشور', 'نامساوی',
        'ریاضی',
    ),
    'physics': (
        'سرعت', 'شتاب', 'نیرو', 'انرژی', 'موج', 'فرکانس', 'بسامد', 'الکتریکی', 'مغناطیسی',
        'مدار', 'مقاومت', 'ولتاژ', 'جریان', 'عدسی', 'آینه', 'شکست', 'گرما', 'دما', 'فشار',
        'حرکت', 'سقوط', 'فنر', 'نوسان', 'صوت', 'بار الکتریکی', 'میدان الکتریکی',
        'میدان مغناطیسی', 'القا', 'فوتون', 'تابش', 'چگالی', 'اصطکاک', 'تکانه', 'گشتاور',
        'اهرم', 'سیال', 'مکانیک', 'الکتریسیته', 'پتانسیل', 'فیزیک', 'ژول', 'وات',
    ),
    'chemistry': (
        'مول', 'اتم', 'عنصر', 'واکنش', 'محلول', 'اسید', 'pH', 'پیوند', 'شیمیایی', 'گاز',
        'مایع', 'جامد', 'استوکیومتری', 'فلز', 'نافلز', 'الکترون', 'پروتون', 'نوترون', 'رسوب',
        'اکسایش', 'کاتالیزگر', 'آنتالپی', 'گرمادهی', 'مولکول', 'یون', 'نمک', 'آلی',
        'هیدروکربن', 'الکل', 'استر', 'پلیمر', 'شیمی', 'ظرفیت گرمایی', 'عدد اکسایش',
    ),
    'biology': (
        'یاخته', 'سلول', 'ژن', 'DNA', 'RNA', 'خون', 'قلب', 'گوارش', 'تنفس', 'عصبی', 'هورمون',
        'غده', 'ماهیچه', 'استخوان', 'اسکلت', 'گیاه', 'فتوسنتز', 'جاندار', 'بافت', 'اندام',
        'ایمنی', 'لنف', 'کلیه', 'میتوز', 'میوز', 'وراثت', 'کروموزوم', 'زیست', 'جانوری',
        'مغز', 'مخچه', 'پروتئین', 'آنزیم', 'متابولیسم', 'غشا', 'ریبوزوم', 'ویروس', 'باکتری',
        'قارچ', 'آغازیان', 'سرطان', 'ژنتیک', 'دستگاه عصبی',
    ),
    'literature': (
        'شاعر', 'شعر', 'آرایه', 'تشبیه', 'استعاره', 'مجاز', 'کنایه', 'قافیه', 'عروض',
        'نویسنده', 'داستان', 'رمان', 'حماسه', 'ادبی', 'ادبیات', 'نثر', 'غزل', 'قصیده',
        'مثنوی', 'رباعی', 'تخلص', 'تلمیح', 'ایهام', 'استفهام', 'اقتباس', 'مراعات', 'بیت',
        'شعر فارسی', 'متون نظم', 'متون نثر',
    ),
    'arabic': (
        'عربی', 'اعراب', 'مبتدا', 'مفعول', 'مضاف الیه', 'ضمیر', 'ترجمه', 'مثنی', 'منادا',
        'مستثنی', 'تمییز', 'موصول', 'مجهول', 'معلوم', 'ثلاثی', 'رباعی', 'فعل ماضی',
        'فعل مضارع', 'جمع مکسر', 'اسم فاعل', 'اسم مفعول', 'حروف مشبهه', 'عین', 'عين',
        'ليس', 'فيه', 'الذي', 'التی', 'التي', 'الذین',
    ),
    'religion': (
        'آیه', 'سوره', 'پیامبر', 'امام', 'قرآن', 'حدیث', 'نماز', 'روزه', 'حج', 'زکات',
        'قیامت', 'رستاخیز', 'توحید', 'نبوت', 'امامت', 'عدل', 'دینی', 'انبیا', 'اهل بیت',
        'بهشت', 'جهنم', 'عبادت', 'فقه', 'احکام', 'مذهب', 'شیعه', 'دین و زندگی',
    ),
    'history': (
        'هخامنشی', 'هخامنشیان', 'ساسانی', 'ساسانیان', 'اشکانی', 'کتیبه', 'صفوی', 'قاجار',
        'پهلوی', 'مغول', 'سلجوقی', 'غزنوی', 'زندیه', 'افشاریه', 'مشروطه', 'پادشاه',
        'دودمان', 'خلافت', 'اموی', 'عباسی', 'بیزانس', 'بین‌النهرین', 'تاریخ اسلام',
        'تاریخ ایران', 'جنگ جهانی', 'انقلاب مشروطه', 'انقلاب اسلامی',
    ),
    'geography': (
        'جغراف', 'اقلیم', 'آب و هوا', 'ناهمواری', 'دریاچه', 'زمین‌شناسی', 'آتشفشان',
        'زلزله', 'بارندگی', 'بوم سازگان', 'نواحی خشک', 'آبخوان', 'کوهستان', 'جلگه',
        'ناهمواریها', 'اقلیمی',
    ),
    'psychology': (
        'روان', 'رفتار', 'یادگیری', 'حافظه', 'هوش', 'انگیزه', 'هیجان', 'شخصیت', 'ادراک',
        'تفکر', 'کودک', 'نوجوان', 'استرس', 'اضطراب', 'مشاوره', 'پیاژه', 'ویگوتسکی',
    ),
    'art': (
        'نقاشی', 'رنگ', 'بافت', 'طراحی', 'موسیقی', 'معماری', 'بنا', 'مسجد', 'کاشی',
        'نگارگری', 'مینیاتور', 'خوشنویسی', 'سینما', 'عکاسی', 'تئاتر', 'نمایش', 'مجسمه',
        'هنر', 'نقوش', 'تزئین', 'فرش', 'گلیم', 'سفال', 'فلزکاری', 'مقام', 'دستگاه موسیقی',
    ),
}
MIN_SCORE = {'geography': 2, 'psychology': 2, 'history': 2}
ARABIC_MARKERS = ('عین', 'عين', 'ليس', 'فيه', 'الذي', 'التی', 'التي', 'الذین', 'مفعول مطلق', 'اسم فاعل', 'اسم مفعول')
GROUP_SUBJECTS = {
    'zaban': ('english',),
    'riazi': ('math', 'physics', 'chemistry'),
    'tajrobi': ('biology', 'chemistry', 'physics', 'math'),
    'ensani': ('math', 'literature', 'arabic', 'religion', 'history', 'geography', 'psychology'),
    'honar': ('art', 'history', 'literature', 'religion', 'geography', 'math', 'physics', 'chemistry'),
}
GROUP_PRIOR = {'zaban': 'english'}
GROUP_PREFERENCE = {
    'riazi': ('math', 'physics', 'chemistry'),
    'tajrobi': ('biology', 'chemistry', 'physics', 'math'),
    'ensani': ('literature', 'arabic', 'religion', 'history', 'geography', 'psychology', 'math'),
    'honar': ('art', 'history', 'literature'),
}

COURSE_SUBJECTS = (
    (('ریاضی', 'حساب', 'هندسه', 'آمار', 'ریاضیات', 'جبر', 'مثلثات'), ('math',)),
    (('فیزیک',), ('physics',)),
    (('شیمی',), ('chemistry',)),
    (('زیست',), ('biology',)),
    (('علوم',), ('physics', 'chemistry', 'biology')),
    (('انگلیسی', 'english', 'زبان'), ('english',)),
    (('ادبیات', 'فارسی'), ('literature',)),
    (('عربی',), ('arabic',)),
    (('دین', 'دینی', 'قرآن', 'معارف', 'الهیات'), ('religion',)),
    (('تاریخ',), ('history',)),
    (('جغراف',), ('geography',)),
    (('روان',), ('psychology',)),
    (('هنر', 'نقاشی', 'موسیقی', 'طراحی'), ('art',)),
)

SUPERSCRIPT = str.maketrans('0123456789+-=()n', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ')
LANGUAGE_MARKERS = {
    'english': (
        'the', 'and', 'is', 'are', 'to', 'of', 'in', 'that', 'it', 'for', 'with', 'as', 'was',
        'were', 'has', 'have', 'be', 'not', 'by', 'this', 'from', 'which', 'you', 'your',
        'they', 'their', 'we', 'he', 'she', 'his', 'her', 'at', 'on', 'or', 'an', 'can', 'will',
        'would', 'should', 'could', 'there', 'what', 'when', 'where', 'who', 'how', 'than',
        'them', 'its', 'been', 'had', 'but', 'if', 'so', 'no', 'do', 'does', 'did',
    ),
    'german': (
        'der', 'die', 'das', 'und', 'ist', 'nicht', 'ein', 'eine', 'einen', 'einem', 'mit',
        'von', 'den', 'dem', 'des', 'sich', 'auf', 'für', 'auch', 'werden', 'wird', 'wurde',
        'sind', 'bei', 'nach', 'aus', 'oder', 'aber', 'kann', 'muss', 'soll', 'wie', 'als',
        'zu', 'im', 'am', 'zum', 'zur', 'über', 'unter', 'zwischen', 'durch', 'gegen', 'ohne',
        'um', 'wenn', 'dass', 'weil', 'noch', 'nur', 'sehr', 'mehr', 'man', 'dieser', 'diese',
    ),
    'french': (
        'le', 'la', 'les', 'est', 'une', 'des', 'que', 'qui', 'dans', 'pour', 'avec', 'sur',
        'pas', 'vous', 'nous', 'sont', 'mais', 'ce', 'cette', 'ces', 'il', 'elle', 'ils',
        'elles', 'au', 'aux', 'du', 'de', 'en', 'se', 'ne', 'plus', 'par', 'comme', 'leur',
        'leurs', 'être', 'avoir', 'fait', 'peut', 'tout', 'tous', 'bien', 'sans', 'sous',
        'entre', 'aussi', 'même', 'où', 'dont', 'si', 'pourquoi', 'réveillé',
    ),
    'italian': (
        'il', 'lo', 'gli', 'di', 'che', 'un', 'una', 'per', 'non', 'con', 'del', 'della',
        'dei', 'delle', 'nel', 'nella', 'sono', 'come', 'più', 'ma', 'anche', 'questo',
        'questa', 'cosa', 'potrebbe', 'essere', 'hanno', 'ci', 'si', 'al', 'alla', 'diversi',
    ),
    'spanish': (
        'el', 'los', 'las', 'que', 'es', 'una', 'por', 'para', 'con', 'no', 'del', 'se',
        'como', 'más', 'pero', 'sus', 'está', 'son', 'al', 'lo', 'un', 'y', 'en', 'de', 'la',
    ),
}

LATEX_SYMBOLS = {
    '\\pi': 'π', '\\times': '×', '\\div': '÷', '\\leq': '≤', '\\le': '≤', '\\geq': '≥',
    '\\ge': '≥', '\\neq': '≠', '\\pm': '±', '\\infty': '∞', '\\cup': '∪', '\\cap': '∩',
    '\\in': '∈', '\\subset': '⊂', '\\angle': '∠', '\\triangle': '△', '\\left': '',
    '\\right': '', '\\cdot': '·', '\\log': 'log', '\\sin': 'sin', '\\cos': 'cos',
    '\\tan': 'tan', '\\alpha': 'α', '\\beta': 'β', '\\theta': 'θ', '\\lambda': 'λ',
    '\\mu': 'μ', '\\Delta': 'Δ', '\\circ': '°', '\\Rightarrow': '⇒', '\\rightarrow': '→',
    '\\to': '→', '\\varnothing': '∅', '\\emptyset': '∅', '\\mathbb{R}': 'R',
    '\\mathbb{N}': 'N', '\\mathbb{Z}': 'Z', '\\quad': ' ', '\\qquad': ' ', '\\;': ' ',
    '\\,': ' ', '\\!': '', '\\%': '%', '\\rightleftharpoons': '⇌', '\\leftrightharpoons': '⇌',
}


def plain_text(value):
    """Convert the light LaTeX used by the Konkur dataset into readable text."""
    text = str(value or '').replace('$', '')
    text = re.sub(r'\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}', r'(\1)/(\2)', text)
    text = re.sub(r'\\sqrt\s*\{([^{}]*)\}', r'√(\1)', text)
    text = re.sub(r'\\text\s*\{([^{}]*)\}', r'\1', text)
    for symbol in sorted(LATEX_SYMBOLS, key=len, reverse=True):
        text = text.replace(symbol, LATEX_SYMBOLS[symbol])
    text = re.sub(
        r'\^\s*\{?([0-9n+\-]+)\}?',
        lambda match: match.group(1).translate(SUPERSCRIPT), text,
    )
    text = text.replace('^', '').replace('_', '').replace('{', '').replace('}', '').replace('~', ' ')
    return re.sub(r'\s+', ' ', text).strip()


def _choices(row):
    value = row.get('choices')
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _latin_language(text):
    if re.search('[А-Яа-яЁё]', text):
        return 'other'
    if not re.search('[A-Za-z]', text):
        return 'other'
    words = re.findall(r'[A-Za-zÀ-ÿ]+', text.lower())
    scores = {
        language: sum(word in markers for word in words)
        for language, markers in LANGUAGE_MARKERS.items()
    }
    best = max(scores, key=scores.get)
    if scores[best] == 0 or scores[best] == scores['english']:
        return 'english'
    return 'english' if best == 'english' else 'other'


def _latin_language(text):
    if re.search('[А-Яа-яЁё]', text):
        return 'other'
    if not re.search('[A-Za-z]', text):
        return 'other'
    words = re.findall(r"[A-Za-zÀ-ÿ']+", text.lower())
    scores = {
        language: sum(word in markers for word in words)
        for language, markers in LANGUAGE_MARKERS.items()
    }
    best = max(scores, key=scores.get)
    if best == 'english' and scores['english'] >= 2 and scores['english'] > max(
        (score for language, score in scores.items() if language != 'english'), default=0,
    ):
        return 'english'
    if scores['english'] >= 3 and scores['english'] > scores[best]:
        return 'english'
    return 'other'


def _keyword_score(text, tokens, words):
    score = 0
    for word in words:
        if ' ' in word or '\u200c' in word:
            if word in text:
                score += 2
        elif any(token.startswith(word) for token in tokens):
            score += 2 if len(word) >= 5 else 1
    return score


def _has_arabic_marker(text):
    if re.search('[\u064B-\u0652]', text):
        return True
    return any(marker in text for marker in ARABIC_MARKERS)


def classify_subject(text, exam_name):
    group = exam_name.split('_')[0]
    if group == 'zaban':
        return _latin_language(text)
    allowed = GROUP_SUBJECTS.get(group, ())
    tokens = re.findall(r'[^\W_]+', text)
    scores = {}
    for subject, words in SUBJECT_KEYWORDS.items():
        if allowed and subject not in allowed:
            continue
        if subject == 'arabic' and not _has_arabic_marker(text):
            continue
        score = _keyword_score(text, tokens, words)
        if score >= MIN_SCORE.get(subject, 1):
            scores[subject] = score
    if not scores:
        return GROUP_PRIOR.get(group, 'other')
    best = max(scores.values())
    top = [subject for subject, score in scores.items() if score == best]
    if GROUP_PRIOR.get(group) in top:
        return GROUP_PRIOR[group]
    if len(top) > 1:
        for preferred in GROUP_PREFERENCE.get(group, ()):
            if preferred in top:
                return preferred
    return top[0]


def course_subjects(course_name):
    name = normalize(course_name)
    for keywords, subjects in COURSE_SUBJECTS:
        if any(keyword in name for keyword in keywords):
            return subjects
    return ()


def _build_question(row):
    if row.get('figure'):
        return None
    exam = str(row.get('exam_name') or '')
    if not exam:
        return None
    raw_choices = _choices(row)
    choices = [plain_text(item) for item in raw_choices]
    if len(choices) != 4 or any(not item for item in choices):
        return None
    prompt = plain_text(row.get('question'))
    if not prompt or '\\' in prompt or any('\\' in item for item in choices):
        return None
    try:
        answer = int(str(row.get('answer_key')).translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹', '0123456789')))
    except (TypeError, ValueError):
        return None
    if not 1 <= answer <= 4:
        return None
    if len(set(choices)) != 4:
        return None
    return {
        'id': str(row.get('id') or ''), 'exam': exam,
        'subject': classify_subject(prompt + ' ' + ' '.join(choices), exam),
        'prompt': prompt, 'choices': choices, 'answer': answer - 1,
    }


def _http_json(url, *, timeout=15, data=None, headers=None):
    request_headers = {'User-Agent': USER_AGENT}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=request_headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8', 'replace'))


def _fetch_konkur_rows():
    from concurrent.futures import ThreadPoolExecutor

    base = (
        'https://datasets-server.huggingface.co/rows?dataset='
        + urllib.parse.quote(KONKUR_DATASET, safe='')
        + '&config=default&split=train'
    )
    first = _http_json(base + '&offset=0&length=100', timeout=25)
    rows = [item.get('row', {}) for item in (first.get('rows') or [])]
    total = int(first.get('num_rows_total') or len(rows))
    offsets = list(range(len(rows), total, 100))

    def fetch(offset):
        payload = _http_json(base + f'&offset={offset}&length=100', timeout=25)
        return [item.get('row', {}) for item in (payload.get('rows') or [])]

    if offsets:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for batch in pool.map(fetch, offsets):
                rows.extend(batch)
    return rows


def _read_cached_bank(cache, *, require_fresh):
    if not cache.exists():
        return None
    try:
        if require_fresh and time.time() - cache.stat().st_mtime >= KONKUR_CACHE_MAX_AGE:
            return None
        cached = json.loads(cache.read_text(encoding='utf-8'))
        if isinstance(cached, list) and cached:
            return cached
    except (OSError, ValueError):
        pass
    return None


def _load_konkur_bank_locked(cache, refresh):
    if not refresh:
        cached = _read_cached_bank(cache, require_fresh=True)
        if cached is not None:
            return cached
    try:
        rows = _fetch_konkur_rows()
        bank = [item for item in (_build_question(row) for row in rows) if item]
        if not bank:
            raise SourceUnavailable('بانک سؤال کنکور خالی بود.')
        try:
            _atomic_write_json(cache, bank)
        except OSError:
            pass
        return bank
    except SourceUnavailable:
        raise
    except Exception as exc:
        cached = _read_cached_bank(cache, require_fresh=False)
        if cached is not None:
            return cached
        raise SourceUnavailable('دریافت بانک سؤال کنکور ممکن نشد؛ اتصال اینترنت را بررسی کن.') from exc


def load_konkur_bank(cache_path, *, refresh=False):
    """Return the cleaned question bank, downloading it once and caching locally."""
    cache = Path(cache_path)
    try:
        with cache_lock(cache):
            return _load_konkur_bank_locked(cache, refresh)
    except (OSError, TimeoutError) as exc:
        cached = _read_cached_bank(cache, require_fresh=False)
        if cached is not None:
            return cached
        raise SourceUnavailable('فایل بانک سؤال کنکور در دسترس نیست؛ کمی بعد دوباره تلاش کن.') from exc


def _exam_label(exam_name):
    group, _, round_name = exam_name.partition('_')
    parts = ['کنکور ۱۴۰۴', EXAM_LABELS.get(group, ''), ROUND_LABELS.get(round_name, '')]
    return ' · '.join(part for part in parts if part)


def konkur_questions(cache_path, course_name, topic_name, grade, minutes, rng):
    bank = load_konkur_bank(cache_path)
    subjects = course_subjects(course_name)
    if subjects:
        candidates = [item for item in bank if item['subject'] in subjects]
    else:
        words = [word for word in re.findall(r'[^\W\d_]{3,}', normalize(course_name)) if word]
        candidates = [
            item for item in bank
            if words and any(word in normalize(item['prompt']) for word in words)
        ]
    if not candidates:
        raise SourceUnavailable(f'در بانک کنکور ۱۴۰۴ برای درس «{course_name}» سؤالی پیدا نشد.')
    level = grade or 12
    count = max(2, min(10, minutes // (4 if level >= 10 else 3)))
    focused = []
    if topic_name:
        tokens = _topic_tokens(topic_name)
        focused = [item for item in candidates if tokens and _matches_topic(item['prompt'], tokens)]
    picked = []
    if focused:
        rng.shuffle(focused)
        picked = focused[:count]
    taken = {item['id'] for item in picked}
    rest = [item for item in candidates if item['id'] not in taken]
    rng.shuffle(rest)
    picked += rest[:max(0, count - len(picked))]
    questions = []
    for item in picked:
        answer = item['choices'][item['answer']]
        entry = question(
            item['prompt'], answer,
            f'پاسخ درست گزینهٔ «{answer}» است. منبع: {_exam_label(item["exam"])}.',
            choices=item['choices'], kind='choice',
        )
        entry['source'] = 'بانک سؤال واقعی · ' + _exam_label(item['exam'])
        questions.append(entry)
    return questions


COURSE_WIKI_TERMS = (
    (('ریاضی', 'حساب', 'هندسه', 'آمار', 'ریاضیات', 'جبر', 'مثلثات'), 'ریاضی'),
    (('فیزیک',), 'فیزیک'),
    (('شیمی',), 'شیمی'),
    (('زیست',), 'زیست‌شناسی'),
    (('علوم',), 'علم'),
    (('انگلیسی', 'english', 'زبان'), 'زبان انگلیسی'),
    (('ادبیات', 'فارسی'), 'ادبیات فارسی'),
    (('عربی',), 'زبان عربی'),
    (('دین', 'دینی', 'قرآن', 'معارف'), 'دین'),
    (('تاریخ',), 'تاریخ ایران'),
    (('جغراف',), 'جغرافیا'),
    (('روان',), 'روان‌شناسی'),
    (('هنر',), 'هنر'),
)


def _wiki_term(course_name):
    name = normalize(course_name)
    for keywords, term in COURSE_WIKI_TERMS:
        if any(keyword in name for keyword in keywords):
            return term
    cleaned = re.sub(r'(پایه|مقطع|درس|دهم|یازدهم|دوازدهم|نهم|هشتم|هفتم|ششم|پنجم|چهارم|سوم|دوم|اول|کنکور)', ' ', name)
    cleaned = ' '.join(cleaned.split())
    return cleaned or course_name.strip()


def _wiki_search(query, limit=5):
    params = urllib.parse.urlencode({
        'action': 'query', 'list': 'search', 'srsearch': query, 'format': 'json', 'srlimit': limit,
    })
    payload = _http_json('https://fa.wikipedia.org/w/api.php?' + params, timeout=12)
    return [hit.get('title', '') for hit in payload.get('query', {}).get('search', []) if hit.get('title')]


def _wiki_extract(title):
    params = urllib.parse.urlencode({
        'action': 'query', 'prop': 'extracts', 'explaintext': '1', 'exsectionformat': 'plain',
        'titles': title, 'format': 'json', 'redirects': '1',
    })
    payload = _http_json('https://fa.wikipedia.org/w/api.php?' + params, timeout=12)
    pages = payload.get('query', {}).get('pages', {})
    page = next(iter(pages.values()), {})
    return str(page.get('extract') or '')


def _topic_tokens(topic_name):
    tokens = re.findall(r'[^\W\d_]{2,}', normalize(topic_name))
    stop = {'درس', 'فصل', 'مبحث', 'پایه', 'دهم', 'یازدهم', 'دوازدهم', 'نهم', 'هشتم', 'هفتم', 'ششم'}
    return [token for token in tokens if token not in stop]


def _matches_topic(text, tokens):
    normalized = normalize(text)
    for token in tokens:
        if len(token) >= 3 and token in normalized:
            return True
        if len(token) == 2 and re.search(r'(?<!\w)' + re.escape(token) + r'(?!\w)', normalized):
            return True
    return False


def _best_title(titles, query):
    words = set(re.findall(r'[^\W\d_]{3,}', normalize(query)))
    best, best_score = '', -1
    for index, title in enumerate(titles):
        title_words = set(re.findall(r'[^\W\d_]{3,}', normalize(title)))
        score = len(words & title_words) * 10 - index
        if score > best_score:
            best, best_score = title, score
    return best


def _is_disambiguation(title, extract):
    if 'ابهام‌زدایی' in title or 'ابهام زدایی' in title:
        return True
    head = extract[:300]
    markers = ('ممکن است به یکی از موارد زیر اشاره', 'می‌تواند به یکی از معانی زیر', 'صفحهٔ ابهام‌زدایی', 'صفحه ابهام‌زدایی')
    return any(marker in head for marker in markers)


def _find_wiki_text(course_name, topic_name):
    term = _wiki_term(course_name)
    queries = []
    if topic_name:
        queries.append(f'{topic_name} {term}')
        queries.append(topic_name)
    if term not in queries:
        queries.append(term)
    for query in queries:
        try:
            titles = _wiki_search(query)
        except Exception:
            continue
        words = set(re.findall(r'[^\W\d_]{3,}', normalize(query)))
        ranked = sorted(
            enumerate(titles),
            key=lambda pair: -(len(words & set(re.findall(r'[^\W\d_]{3,}', normalize(pair[1])))) * 10 - pair[0]),
        )
        for _, title in ranked[:3]:
            try:
                extract = _wiki_extract(title).strip()
            except Exception:
                continue
            if len(extract) >= 250 and not _is_disambiguation(title, extract):
                return title, extract
    raise SourceUnavailable('در ویکی‌پدیا مطلب مناسبی برای این درس یا مبحث پیدا نشد؛ کمی بعد دوباره تلاش کن.')


def _ask_model(prompt):
    url = os.environ.get('YAR_AI_URL', DEFAULT_AI_URL)
    model = os.environ.get('YAR_AI_MODEL', DEFAULT_AI_MODEL)
    key = os.environ.get('YAR_AI_KEY', '')
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    payload = json.dumps({
        'model': model,
        'messages': [{'role': 'user', 'content': prompt}],
        'temperature': 0.5,
    }).encode('utf-8')
    last_error = None
    for attempt in range(2):
        try:
            data = _http_json(url, timeout=60, data=payload, headers=headers)
            content = data['choices'][0]['message']['content']
            if content and str(content).strip():
                return str(content)
            last_error = ValueError('Empty model response')
        except urllib.error.HTTPError as exc:
            body = ''
            try:
                body = exc.read().decode('utf-8', 'replace')
            except Exception:
                pass
            if exc.code == 402 or 'FREE_LIMIT' in body:
                match = re.search(r'Retry after (\d+)s', body)
                raise RateLimited(int(match.group(1)) if match else 45) from exc
            last_error = exc
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except Exception as exc:  # network, timeout, unexpected payload
            last_error = exc
        if attempt == 0:
            time.sleep(2)
    if isinstance(last_error, urllib.error.HTTPError) and last_error.code == 503:
        raise SourceUnavailable('سرویس رایگان هوش مصنوعی الان شلوغ است؛ کمی بعد دوباره تلاش کن.') from last_error
    raise SourceUnavailable('ارتباط با سرویس هوش مصنوعی برقرار نشد؛ اتصال اینترنت را بررسی کن.') from last_error


def _parse_generated(content, count):
    text = content.strip()
    text = re.sub(r'^```[a-zA-Z]*\s*|\s*```$', '', text)
    start, end = text.find('['), text.rfind(']')
    if start == -1 or end <= start:
        raise ValueError('No JSON array in model response')
    items = json.loads(text[start:end + 1])
    if not isinstance(items, list):
        raise ValueError('Model response is not a list')
    questions = []
    for item in items:
        if not isinstance(item, dict):
            continue
        prompt = str(item.get('prompt') or '').strip()
        choices = item.get('choices')
        explanation = str(item.get('explanation') or '').strip()
        if not prompt or not isinstance(choices, list) or len(choices) != 4:
            continue
        choices = [str(choice).strip() for choice in choices]
        if any(not choice for choice in choices) or len(set(choices)) != 4:
            continue
        try:
            answer = int(str(item.get('answer')).translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹', '0123456789')))
        except (TypeError, ValueError):
            continue
        if not 1 <= answer <= 4:
            continue
        questions.append(question(
            prompt, choices[answer - 1], explanation or f'پاسخ درست گزینهٔ «{choices[answer - 1]}» است.',
            choices=choices, kind='choice',
        ))
        if len(questions) == count:
            break
    if len(questions) < 2:
        raise ValueError('Not enough valid generated questions')
    return questions


WEB_CACHE_MAX_AGE = 6 * 3600
WEB_COOLDOWN_SECONDS = 45


def _read_web_cache(cache_path):
    if not cache_path:
        return {'entries': {}, 'last_call': 0}
    try:
        data = json.loads(Path(cache_path).read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('entries'), dict):
            return {'entries': data['entries'], 'last_call': float(data.get('last_call') or 0)}
    except (OSError, ValueError, TypeError):
        pass
    return {'entries': {}, 'last_call': 0}


def _write_web_cache(cache_path, data):
    if not cache_path:
        return
    try:
        with cache_lock(cache_path):
            _atomic_write_json(cache_path, data)
    except (OSError, TimeoutError):
        pass


def _cached_web_questions(cache, key):
    entry = cache['entries'].get(key)
    if not isinstance(entry, dict) or not isinstance(entry.get('questions'), list):
        return None
    if not entry['questions']:
        return None
    try:
        created = float(entry.get('created') or 0)
    except (TypeError, ValueError):
        return None
    if time.time() - created < WEB_CACHE_MAX_AGE:
        return [dict(item) for item in entry['questions']]
    return None


def _peek_web_cache(cache_path, key):
    if not cache_path:
        return None
    try:
        cache = _read_web_cache(cache_path)
    except OSError:
        return None
    cached = _cached_web_questions(cache, key)
    if cached is not None:
        return cached
    remaining = WEB_COOLDOWN_SECONDS - (time.time() - cache['last_call'])
    if cache['last_call'] and remaining > 0:
        raise RateLimited(remaining)
    return None


def _reserve_web_call(cache_path, key):
    """Return cached questions or atomically reserve the next model call."""
    if not cache_path:
        return None, time.time()
    try:
        with cache_lock(cache_path):
            cache = _read_web_cache(cache_path)
            cached = _cached_web_questions(cache, key)
            if cached is not None:
                return cached, cache['last_call']
            remaining = WEB_COOLDOWN_SECONDS - (time.time() - cache['last_call'])
            if cache['last_call'] and remaining > 0:
                raise RateLimited(remaining)
            reserved = time.time()
            cache['last_call'] = reserved
            try:
                _atomic_write_json(cache_path, cache)
            except OSError:
                pass
            return None, reserved
    except (OSError, TimeoutError) as exc:
        raise SourceUnavailable('فایل کش سؤال‌های وب در دسترس نیست؛ کمی بعد دوباره تلاش کن.') from exc


def _store_web_questions(cache_path, key, questions, reserved):
    if not cache_path:
        return
    try:
        with cache_lock(cache_path):
            cache = _read_web_cache(cache_path)
            cache['last_call'] = max(cache['last_call'], reserved)
            cache['entries'][key] = {'created': time.time(), 'questions': questions}
            try:
                _atomic_write_json(cache_path, cache)
            except OSError:
                pass
    except (OSError, TimeoutError):
        pass


def web_questions(course_name, topic_name, grade, minutes, rng, cache_path=None):
    count = max(3, min(5, minutes // 5))
    key = f'{normalize(course_name)}|{normalize(topic_name or "")}|{grade or 0}|{count}'
    cached = _peek_web_cache(cache_path, key)
    if cached is not None:
        return cached
    title, extract = _find_wiki_text(course_name, topic_name)
    cached, reserved = _reserve_web_call(cache_path, key)
    if cached is not None:
        return cached
    subject = topic_name or course_name
    prompt = (
        f'از متن زیر دربارهٔ «{title}» دقیقاً {count} سؤال چهارگزینه‌ای برای درس «{subject}» بساز.\n'
        'فقط یک آرایهٔ JSON برگردان و هیچ توضیح یا Markdown اضافه ننویس. قالب هر عضو:\n'
        '[{"prompt":"متن سؤال","choices":["گزینه ۱","گزینه ۲","گزینه ۳","گزینه ۴"],'
        '"answer":1,"explanation":"توضیح کوتاه پاسخ"}]\n'
        'قواعد: answer شمارهٔ گزینهٔ درست از ۱ تا ۴ است؛ هر چهار گزینه کوتاه و متفاوت باشند؛ '
        'سؤال‌ها فارسی و در سطح پایهٔ تحصیلی انتخاب‌شده باشند؛ فقط بر اساس اطلاعات متن زیر بساز '
        'و پاسخ‌ها از متن قابل استنباط باشند.\n\nمتن:\n' + extract[:2400]
    )
    try:
        content = _ask_model(prompt)
        questions = _parse_generated(content, count)
    except SourceUnavailable:
        raise
    except Exception as exc:
        raise SourceUnavailable('پاسخ سرویس هوش مصنوعی قابل استفاده نبود؛ دوباره تلاش کن.') from exc
    for item in questions:
        item['source'] = f'جستجوی وب · ویکی‌پدیا: «{title}»'
    _store_web_questions(cache_path, key, questions, reserved)
    return questions
