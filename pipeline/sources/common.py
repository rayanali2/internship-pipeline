import re
from html import unescape
from datetime import datetime, timedelta, timezone
from bs4 import BeautifulSoup
from dateutil import parser
from pipeline.models import Job
from pipeline.dedup import identify, clean_url, aggregator
from pipeline.http import is_jobright

def text(value):
    value = str(value).replace(r'\|', '|')
    value = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', str(value))
    return BeautifulSoup(value, 'html.parser').get_text(' ', strip=True).strip('* ')

def date(value, now=None):
    now = now or datetime.now(timezone.utc)
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
    value = str(value).strip()
    age = re.fullmatch(r'(\d+)\s*(h|d|mo)', value)
    if age:
        return now - timedelta(hours=int(age[1]) * {'h': 1, 'd': 24, 'mo': 720}[age[2]])
    try:
        result = parser.parse(value, default=now.replace(hour=0, minute=0, second=0, microsecond=0))
        result = result.replace(tzinfo=result.tzinfo or timezone.utc)
        if not re.search(r'20\d\d', value) and result > now + timedelta(days=2):
            result = result.replace(year=result.year - 1)
        return result
    except (ValueError, OverflowError):
        return None

def links(cell):
    urls = re.findall(r'https?://[^\s<>"\)]+', unescape(cell))
    return [u for u in urls if not re.search(r'\.(png|svg|jpg)(\?|$)', u) and 'img.shields.io' not in u]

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
