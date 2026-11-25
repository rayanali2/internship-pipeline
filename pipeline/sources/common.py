import re
from html import unescape
from datetime import datetime, timedelta, timezone
from bs4 import BeautifulSoup
from dateutil import parser
from pipeline.models import Job
from pipeline.dedup import identify, clean_url, aggregator
from pipeline.http import is_jobright
from pipeline import clock

def closing(value, start, left, right):
    depth, i = 1, start + 1
    while i < len(value):
        if value[i] == '\\':
            i += 2
            continue
        if value[i] == left:
            depth += 1
        elif value[i] == right:
            depth -= 1
            if not depth:
                return i
        i += 1
    return None

def markdown_links(value):
    i = 0
    while i < len(value):
        if value[i] == '\\':
            i += 2
            continue
        if value[i] == '[':
            label_end = closing(value, i, '[', ']')
            if label_end is not None and value[label_end + 1:label_end + 2] == '(':
                end = closing(value, label_end + 1, '(', ')')
                if end is not None:
                    destination = value[label_end + 2:end].strip()
                    match = re.match(r'<([^<>]*)>|([^\s]+)', destination)
                    if match:
                        yield i, end + 1, value[i + 1:label_end], match[1] if match[1] is not None else match[2]
                        i = end + 1
                        continue
        i += 1

def markdown_text(value):
    result, start = [], 0
    for left, right, label, _ in markdown_links(value):
        result.extend((value[start:left], markdown_text(label)))
        start = right
    return ''.join(result) + value[start:]

def text(value):
    value = markdown_text(str(value).replace(r'\|', '|'))
    return BeautifulSoup(value, 'html.parser').get_text(' ', strip=True).strip('* ')

def date(value, now=None):
    now = clock.local(now or clock.now())
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, clock.TORONTO)
    value = str(value).strip()
    age = re.fullmatch(r'(\d+)\s*(h|d|mo)', value)
    if age:
        return (now.astimezone(timezone.utc) - timedelta(hours=int(age[1]) * {'h': 1, 'd': 24, 'mo': 720}[age[2]])).astimezone(clock.TORONTO)
    try:
        result = parser.parse(value, default=now.replace(hour=0, minute=0, second=0, microsecond=0))
        result = clock.local(result)
        if not re.search(r'20\d\d', value) and result > now + timedelta(days=2):
            result = result.replace(year=result.year - 1)
        return result
    except (ValueError, OverflowError):
        return None

def links(cell):
    cell = unescape(cell)
    urls, start = [], 0
    for left, right, _, url in markdown_links(cell):
        urls.extend(re.findall(r'https?://[^\s<>"\)]+', cell[start:left]))
        urls.append(url)
        start = right
    urls.extend(re.findall(r'https?://[^\s<>"\)]+', cell[start:]))
    return list(dict.fromkeys(u for u in urls if re.match(r'https?://', u) and not re.search(r'\.(png|svg|jpg)(\?|$)', u) and 'img.shields.io' not in u))

def tables(content, source, now=None):
    rows = []
    soup = BeautifulSoup(content, 'html.parser')
    for table in soup.find_all('table'):
        rows.extend([[str(c) for c in r.find_all(['td', 'th'])] for r in table.find_all('tr')])
    rows.extend([re.split(r'(?<!\\)\|', line.strip().strip('|')) for line in content.splitlines() if line.strip().startswith('|')])
    header, company, jobs = [], '', []
    for cells in rows:
        values = [text(c) for c in cells]
        if not values:
            continue
        if values[0].lower() == 'company':
            header = [v.lower() for v in values]
            continue
        if not header or len(cells) != len(header) or set(values[0]) <= {'-', ':'}:
            continue
        fields = dict(zip(header, values))
        if values[0] not in ('↳', '↪', ''):
            company = values[0]
        title = next((fields[k] for k in ('role', 'position', 'job title') if k in fields), '')
        urls = []
        for h, cell in zip(header, cells):
            if h != 'company':
                urls.extend(links(cell))
            else:
                urls.extend(u for u in links(cell) if re.search(r'/(?:jobs?|careers)/.+', u))
        if not title or (not urls and '🔒' not in ' '.join(values)):
            continue
        url = next((u for u in urls if not aggregator(u)), next((u for u in urls if not is_jobright(u)), urls[0] if urls else ''))
        age = next((fields[k] for k in ('age', 'date posted', 'posted') if k in fields), '')
        age_match = re.fullmatch(r'(\d+)\s*(h|d|mo)', age)
        age_days = int(age_match[1]) * {'h': 1/24, 'd': 1, 'mo': 30}[age_match[2]] if age_match else None
        jobs.append(Job(company, title, fields.get('location', ''), clean_url(url), source,
                        body=' '.join(values), posted=date(age, now), job_id=identify(url) if url else '',
                        active='🔒' not in ' '.join(values), age_days=age_days))
    return jobs
