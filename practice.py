import re
import unicodedata
from fractions import Fraction


GRADE_NAMES = (
    'اول', 'دوم', 'سوم', 'چهارم', 'پنجم', 'ششم', 'هفتم', 'هشتم', 'نهم', 'دهم', 'یازدهم', 'دوازدهم', 'دانشگاه',
)
DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫−⁄', '01234567890123456789.-/')
TOPICS = {
    'arithmetic': ('ریاضی · چهار عمل', 1, 7, ('جمع', 'تفریق', 'ضرب', 'تقسیم', 'اعداد')),
    'fraction': ('ریاضی · کسرها', 3, 10, ('کسر', 'اعداد گویا', 'اعشار')),
    'geometry': ('ریاضی · مساحت و هندسه', 3, 12, ('مساحت', 'هندسه', 'مثلث')),
    'equation': ('ریاضی · معادلهٔ خطی', 7, 13, ('معادله', 'جبر')),
    'quadratic': ('ریاضی · معادلهٔ درجهٔ دوم', 9, 13, ('درجه دوم', 'درجهٔ دوم', 'سهمی')),
    'limit': ('ریاضی · حد', 11, 13, ('حد', 'پیوستگی')),
    'derivative': ('ریاضی · مشتق', 11, 13, ('مشتق', 'نرخ تغییر')),
    'motion': ('فیزیک · حرکت', 7, 13, ('حرکت', 'حرکت شناسی', 'سرعت', 'شتاب')),
    'force': ('فیزیک · نیرو', 8, 13, ('نیرو', 'نیوتن', 'دینامیک')),
    'density': ('علوم · چگالی', 6, 12, ('چگالی', 'جرم حجمی')),
    'electricity': ('فیزیک · قانون اهم', 8, 13, ('برق', 'اهم', 'الکتریسیته', 'مدار')),
    'mole': ('شیمی · مول و جرم مولی', 10, 13, ('مول', 'استوکیومتری')),
    'english': ('انگلیسی · زمان فعل', 7, 13, ('فعل', 'گرامر', 'حال ساده', 'گذشته ساده')),
}
FAMILIES = {
    'ریاضی': ('arithmetic', 'fraction', 'geometry', 'equation', 'quadratic', 'limit', 'derivative'),
    'فیزیک': ('density', 'motion', 'force', 'electricity'),
    'علوم': ('density', 'motion', 'force', 'electricity'),
    'شیمی': ('mole',),
    'انگلیسی': ('english',),
    'حسابان': ('quadratic', 'limit', 'derivative'),
    'هندسه': ('geometry',),
    'ریاضیات': ('arithmetic', 'fraction', 'geometry', 'equation', 'quadratic', 'limit', 'derivative'),
    'حساب دیفرانسیل': ('limit', 'derivative'),
    'english': ('english',),
}


def normalize(value):
    letters = str.maketrans('يكۀة\u200c\u200f\u200e', 'یکهه   ')
    normalized = unicodedata.normalize('NFKC', value).translate(letters).translate(DIGITS)
    return ' '.join(''.join(char for char in normalized if unicodedata.category(char) != 'Mn').casefold().split())


def detect_grade(*values):
    for value in values:
        normalized = normalize(value)
        if normalized.isascii() and normalized.isdecimal() and 1 <= int(normalized) <= 13:
            return int(normalized)
        words = re.findall(r'\w+', normalized)
        if {'دانشگاه', 'دانشگاهی'} & set(words):
            return 13
        for index, name in enumerate(GRADE_NAMES[:-1], 1):
            if name in words:
                return index
    return None


def recommend_topic(course, topic, grade):
    course = normalize(course)
    topic = ' ' + ' '.join(re.findall(r'\w+', normalize(topic))) + ' '
    family = next((items for name, items in FAMILIES.items() if name in course), ())
    hits = [
        (len(alias), key) for key, (_, minimum, maximum, aliases) in TOPICS.items()
        if (not family or key in family) and (grade is None or minimum <= grade <= maximum)
        for alias in aliases if f' {normalize(alias)} ' in topic
    ]
    if hits:
        return max(hits)[1]
    if topic.strip():
        return None
    available = [key for key in family if grade is None or TOPICS[key][1] <= grade <= TOPICS[key][2]]
    if not available:
        return None
    if grade is None:
        return available[0]
    return max(available, key=lambda key: TOPICS[key][1])


def question(prompt, answer, explanation, *, expression='', choices=(), kind='number'):
    return {
        'prompt': prompt, 'answer': str(answer), 'explanation': explanation,
        'expression': expression, 'choices': list(choices), 'kind': kind,
    }


def arithmetic(rng, level):
    a, b = rng.randint(2, 6 + 2 * level), rng.randint(2, 10)
    operator = rng.choice(('+', '−') if level <= 2 else ('+', '−', '×', '÷'))
    if operator == '−':
        a, b = max(a, b), min(a, b)
    if operator == '÷':
        a *= b
    answer, step = {
        '+': (a + b, 'دو عدد را جمع می‌کنیم.'),
        '−': (a - b, 'عدد دوم را از عدد اول کم می‌کنیم.'),
        '×': (a * b, 'عدد اول را به تعداد عدد دوم با خودش جمع می‌کنیم.'),
        '÷': (a // b, 'عددی را پیدا می‌کنیم که ضرب آن در مقسوم‌علیه، مقسوم را بدهد.'),
    }[operator]
    return question('حاصل عبارت را به دست بیاور.', answer, step, expression=f'{a} {operator} {b}')


def fraction(rng, level):
    a, b = rng.randint(1, 8), rng.randint(2, 12)
    c, d = rng.randint(1, 8), b if level <= 4 else rng.randint(2, 12)
    subtract = level >= 7 and rng.choice((True, False))
    operation = '−' if subtract else '+'
    c = -c if subtract else c
    result = Fraction(a, b) + Fraction(c, d)
    return question(
        'حاصل را به صورت کسر یا اعشار دقیق بنویس.', result,
        f'با مخرج مشترک {b*d}، صورت کسر برابر {a*d+c*b} می‌شود. سپس کسر را ساده می‌کنیم.',
        expression=f'{a}/{b} {operation} {abs(c)}/{d}',
    )


def geometry(rng, level):
    a, b = rng.randint(2, 6 + level), rng.randint(2, 12)
    if level >= 5 and rng.choice((True, False)):
        return question(
            f'قاعدهٔ مثلث {a} و ارتفاع عمود بر آن {b} سانتی‌متر است. مساحت چند سانتی‌متر مربع است؟',
            Fraction(a*b, 2), f'مساحت مثلث نصف حاصل‌ضرب قاعده در ارتفاع است: ({a} × {b}) ÷ 2.',
        )
    return question(
        f'طول مستطیل {a} و عرض آن {b} سانتی‌متر است. مساحت چند سانتی‌متر مربع است؟',
        a*b, f'طول را در عرض ضرب می‌کنیم: {a} × {b}.',
    )


def equation(rng, level):
    x, a, b = rng.randint(-level, level), rng.randint(2, 10), rng.randint(1, 12)
    return question(
        'مقدار x را به دست بیاور.', x,
        f'با کم کردن {b} از دو طرف، سمت راست {a*x} می‌شود. آن را بر {a} تقسیم می‌کنیم.',
        expression=f'{a}x + {b} = {a*x+b}',
    )


def quadratic(rng, level):
    a, b = rng.sample(range(-level, level + 1), 2)
    product = rng.choice((True, False))
    target = 'حاصل‌ضرب' if product else 'مجموع'
    answer = a*b if product else a+b
    return question(
        f'{target} دو ریشهٔ معادله چقدر است؟', answer,
        f'دو عامل به شکل (x − ({a})) و (x − ({b})) هستند. ریشه‌ها {a} و {b} هستند؛ {target}شان را حساب می‌کنیم.',
        expression=f'x² + ({-a-b})x + ({a*b}) = 0',
    )


def limit(rng, level):
    a, k = rng.randint(1, level), rng.randint(1, 5)
    return question(
        f'حد عبارت را وقتی x به {a} میل می‌کند حساب کن.', 2*k*a,
        f'صورت را به شکل {k}(x − {a})(x + {a}) تجزیه می‌کنیم. پس از ساده‌کردن عامل مشترک، x را برابر {a} می‌گذاریم.',
        expression=f'{k}(x² − {a*a}) / (x − {a})',
    )


def derivative(rng, level):
    a, b, x = rng.randint(1, 10), rng.randint(1, 10), rng.randint(-level, level)
    return question(
        f'مقدار مشتق تابع در x = {x} چیست؟', 2*a*x+b,
        f'مشتق جملهٔ درجهٔ دوم برابر {2*a}x و مشتق جملهٔ خطی برابر {b} است. x را با {x} جایگزین می‌کنیم.',
        expression=f'f(x) = {a}x² + {b}x',
    )


def motion(rng, level):
    a, b = rng.randint(2, level), rng.randint(3, 25)
    if level >= 10 and rng.choice((True, False)):
        v = rng.randint(0, 15)
        return question(
            f'سرعت اولیه {v} متر بر ثانیه و شتاب ثابت {a} متر بر مجذور ثانیه است. سرعت پس از {b} ثانیه چند متر بر ثانیه است؟',
            v+a*b, f'سرعت نهایی برابر سرعت اولیه به‌علاوهٔ حاصل‌ضرب شتاب در زمان است: {v} + ({a} × {b}).',
        )
    return question(
        f'جسمی {a*b} متر را در {b} ثانیه طی می‌کند. تندی متوسط چند متر بر ثانیه است؟',
        a, f'مسافت را بر زمان تقسیم می‌کنیم: {a*b} ÷ {b}.',
    )


def force(rng, level):
    a, b = rng.randint(2, level), rng.randint(2, 12)
    return question(
        f'جسمی به جرم {a} کیلوگرم، شتاب {b} متر بر مجذور ثانیه دارد. نیروی خالص چند نیوتن است؟',
        a*b, f'طبق قانون دوم نیوتن، نیرو برابر جرم ضرب در شتاب است: {a} × {b}.',
    )


def density(rng, level):
    a, b = rng.randint(2, level), rng.randint(2, 20)
    return question(
        f'جرم جسم {a*b} گرم و حجم آن {b} سانتی‌متر مکعب است. چگالی چند گرم بر سانتی‌متر مکعب است؟',
        a, f'جرم را بر حجم تقسیم می‌کنیم: {a*b} ÷ {b}.',
    )


def electricity(rng, level):
    a, b = rng.randint(1, level), rng.randint(2, level + 4)
    return question(
        f'اختلاف پتانسیل دو سر مقاومت {a*b} ولت و مقاومت {b} اهم است. جریان چند آمپر است؟',
        a, f'طبق قانون اهم، جریان برابر ولتاژ تقسیم بر مقاومت است: {a*b} ÷ {b}.',
    )


def mole(rng, level):
    mass = rng.choice((18, 32, 44, 58))
    count = Fraction(rng.randint(1, level), rng.choice((1, 2, 4)))
    return question(
        f'جرم مولی ماده‌ای {mass} گرم بر مول است. {float(count*mass):g} گرم از آن چند مول است؟',
        count, 'تعداد مول برابر جرم نمونه تقسیم بر جرم مولی است.',
    )


def english(rng, level):
    base, third, past, participle, context = rng.choice((
        ('go', 'goes', 'went', 'going', 'to school'),
        ('eat', 'eats', 'ate', 'eating', 'lunch'),
        ('read', 'reads', 'read', 'reading', 'a book'),
        ('play', 'plays', 'played', 'playing', 'the piano'),
        ('write', 'writes', 'wrote', 'writing', 'an email'),
    ))
    subject = rng.choice(('Sara', 'My brother', 'They', 'We'))
    singular = subject in {'Sara', 'My brother'}
    use_past = level >= 8 and rng.choice((True, False))
    marker = 'yesterday' if use_past else 'every day'
    answer = past if use_past else third if singular else base
    options = list(dict.fromkeys((base, third, past, participle)))
    rng.shuffle(options)
    explanation = 'قید yesterday گذشتهٔ ساده را نشان می‌دهد.' if use_past else (
        'عبارت every day نشانهٔ عادت است. فعل برای فاعل سوم‌شخص مفرد در حال ساده صرف می‌شود.'
        if singular else 'عبارت every day نشانهٔ عادت است. با این فاعل در حال ساده از شکل پایهٔ فعل استفاده می‌کنیم.'
    )
    return question(
        'جمله را با شکل درست فعل کامل کن.', answer, explanation,
        expression=f'{subject} ___ {context} {marker}.', choices=options, kind='choice',
    )


GENERATORS = {
    'arithmetic': arithmetic, 'fraction': fraction, 'geometry': geometry, 'equation': equation,
    'quadratic': quadratic, 'limit': limit, 'derivative': derivative, 'motion': motion,
    'force': force, 'density': density, 'electricity': electricity, 'mole': mole, 'english': english,
}


def generated_questions(key, grade, minutes, rng):
    level = grade or TOPICS[key][1]
    count = max(2, min(10, minutes // (4 if level >= 10 else 3)))
    questions = []
    seen = set()
    for _ in range(count * 8):
        candidate = GENERATORS[key](rng, level)
        signature = candidate['prompt'], candidate['expression']
        if signature not in seen:
            seen.add(signature)
            questions.append(candidate)
        if len(questions) == count:
            break
    return questions


def text_questions(source, minutes, rng):
    questions = []
    seen = set()
    excerpts = re.split(r'[\r\n.!؟?!؛]+', source)
    for excerpt in excerpts:
        excerpt = ' '.join(excerpt.split())
        if len(excerpt) < 22 or len(excerpt) > 400:
            continue
        candidates = [
            item for item in re.finditer(r'[^\W\d_]+(?:\u200c[^\W\d_]+)*', excerpt)
            if len(item.group()) >= 5 and excerpt.count(item.group()) == 1
        ]
        if not candidates or excerpt in seen:
            continue
        seen.add(excerpt)
        picked = rng.choice(candidates)
        prompt = excerpt[:picked.start()] + 'ـــــــ' + excerpt[picked.end():]
        questions.append(question(prompt, picked.group(), 'جملهٔ اصلی: ' + excerpt, kind='text'))
    rng.shuffle(questions)
    return questions[:max(2, min(10, minutes // 2))]


def grade_answer(question_data, submitted):
    expected = question_data['answer']
    if not submitted.strip():
        return 'blank'
    if question_data['kind'] != 'number':
        return 'correct' if normalize(submitted) == normalize(expected) else 'wrong'
    submitted = submitted.translate(DIGITS).strip()
    if not re.fullmatch(r'[+-]?(?:\d{1,14}\s*/\s*[+-]?\d{1,14}|\d{1,14}(?:\.\d{1,12})?|\.\d{1,12})', submitted, re.ASCII):
        return 'format'
    try:
        if '/' in submitted:
            numerator, denominator = submitted.split('/')
            value = Fraction(int(numerator), int(denominator))
        else:
            value = Fraction(submitted)
    except (ValueError, ZeroDivisionError):
        return 'format'
    return 'correct' if value == Fraction(expected) else 'wrong'
