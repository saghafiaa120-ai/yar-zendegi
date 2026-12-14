import json
import unicodedata
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


SOURCES = (
    ('ریاضی', 'دهم', '', 'بانک سؤال فصل‌به‌فصل ریاضی دهم با پاسخ', 'https://1xai.ir/nemoone-soal/riazi-dahom', False),
    ('ریاضی', 'دهم', '', 'نمونه آزمون جامع نوبت دوم ریاضی دهم', 'https://1xai.ir/nemoone-soal/riazi-dahom/nobat-dovom', True),
    ('ریاضی', 'نهم', 'مجموعه', 'تمرین فصل مجموعه‌ها با پاسخ', 'https://www.mamoallemim.com/wp-content/uploads/2024/10/%D9%86%D9%85%D9%88%D9%86%D9%87-%D8%B3%D9%88%D8%A7%D9%84-%D9%81%D8%B5%D9%84-%D8%A7%D9%88%D9%84-%D8%B1%DB%8C%D8%A7%D8%B6%DB%8C-%D9%86%D9%87%D9%85-%D8%A8%D8%A7-%D9%BE%D8%A7%D8%B3%D8%AE%D9%86%D8%A7%D9%85%D9%87.pdf', False),
    ('علوم', 'نهم', '', 'مجموعهٔ نمونه برگه‌های علوم نهم', 'https://yasujiq.ir/uploads/files/courses/nohom/rezapoor/olom%202.pdf#page=164', True),
    ('زبان انگلیسی', 'دوازدهم', '', 'نمونه امتحان نهایی زبان دوازدهم', 'https://farcoland.com/wp-content/uploads/2023/06/%DA%A9%D8%AA%D8%A7%D8%A8-%D9%85%D8%A7%D8%AC%D8%B1%D8%A7%D9%87%D8%A7%DB%8C-%D9%85%D9%86-%D9%88-%D8%AF%D8%B1%D8%B3%D8%A7%D9%85-%D8%B2%D8%A8%D8%A7%D9%86-%D8%A7%D9%86%DA%AF%D9%84%DB%8C%D8%B3%DB%8C-%D8%AF%D9%88%D8%A7%D8%B2%D8%AF%D9%87%D9%85-%D8%AE%DB%8C%D9%84%DB%8C-%D8%B3%D8%A8%D8%B2-min.pdf#page=32', True),
    ('ریاضی', 'دانشگاه', 'حد', 'تمرین حد و پیوستگی Khan Academy (انگلیسی)', 'https://www.khanacademy.org/math/calculus-1/cs1-limits-intro', False),
)


def normalize(value):
    substitutions = str.maketrans('يك\u200c۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', 'یک 01234567890123456789')
    return ' '.join(unicodedata.normalize('NFKC', value).translate(substitutions).split()).casefold()


def practice_context(course, level, topic, minutes):
    comprehensive = minutes >= 45
    if comprehensive:
        suggested = 'یک نمونه‌آزمون کامل را زمان‌دار حل کن و بخشی از وقت را برای بررسی پاسخ‌ها نگه دار.'
        keyword = 'نمونه آزمون جامع با پاسخ تشریحی'
    else:
        suggested = 'با چند سؤال کوتاه از همین مبحث شروع کن و بعد پاسخ‌ها را بررسی کن.'
        keyword = 'چند نمونه سوال مبحثی با پاسخ تشریحی'
    query = ' '.join(part for part in (keyword, course, level, topic) if part)
    aliases = {'دهم': {'دهم', '10'}, 'نهم': {'نهم', '9'}, 'دوازدهم': {'دوازدهم', '12'}, 'دانشگاه': {'دانشگاه', 'دانشگاهی'}}
    level_terms = set(normalize(level).split())
    matched = [
        (title, url, full, matched_topic)
        for subject, grade, matched_topic, title, url, full in SOURCES
        if normalize(subject) in normalize(course) and level_terms & aliases[grade]
    ]
    matched.sort(key=lambda result: (
        not bool(topic and result[3] and normalize(result[3]) in normalize(topic)),
        result[2] != comprehensive,
    ))
    return {
        'query': query, 'suggested': suggested, 'minutes': minutes,
        'resources': [(title, url, urlsplit(url).hostname) for title, url, _, _ in matched],
        'search_url': 'https://search.brave.com/search?' + urlencode({'q': query}),
    }


def web_practice(key, query, course, level, topic):
    params = urlencode({'q': query, 'country': 'ALL', 'search_lang': 'fa', 'count': 12, 'safesearch': 'strict'})
    request = Request(
        'https://api.search.brave.com/res/v1/web/search?' + params,
        headers={'Accept': 'application/json', 'X-Subscription-Token': key},
    )
    try:
        with urlopen(request, timeout=5) as response:
            results = json.loads(response.read(750_000)).get('web', {}).get('results', [])
    except (URLError, OSError, ValueError):
        return None
    terms = [normalize(value) for value in (course, level, topic) if value]
    ranked = []
    seen_hosts = {}
    for result in results:
        title, url = result.get('title', ''), result.get('url', '')
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or not title:
            continue
        description = normalize(title + ' ' + result.get('description', ''))
        if not any(term in description for term in ('سوال', 'سؤال', 'آزمون', 'تمرین', 'practice', 'exam')):
            continue
        score = sum(3 for term in terms if term in description) + ('پاسخ' in description)
        ranked.append((-score, title, url, parsed.hostname))
    selected = []
    for _, title, url, host in sorted(ranked):
        if seen_hosts.get(host, 0) >= 2 or any(result[1] == url for result in selected):
            continue
        seen_hosts[host] = seen_hosts.get(host, 0) + 1
        selected.append((title, url, host))
        if len(selected) == 5:
            break
    return selected
