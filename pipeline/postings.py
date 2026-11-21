import json
import re
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup
from pipeline.dedup import aggregator, clean_url
from pipeline.http import invalid_destination, is_jobright
from pipeline.sources.common import text

def shortlink(url):
    return urlsplit(url).hostname in ('zapply.jobs', 'go.vansh.nyc')

def decoded(response):
    apparent = response.apparent_encoding
    if response.encoding != apparent:
        for encoding in ('utf-8', apparent):
            if encoding:
                try:
                    return response.content.decode(encoding)
                except (UnicodeDecodeError, LookupError):
                    pass
    return response.text

def resolve(url, http):
    for _ in range(5):
        response = http.get(url)
        response.raise_for_status()
        if invalid_destination(response.url):
            raise ValueError('Maintenance, error or login destination; keeping source link')
        if not aggregator(response.url):
            return clean_url(response.url)
        soup = BeautifulSoup(response.text, 'html.parser')
        target = None
        meta = soup.find('meta', attrs={'http-equiv':re.compile('^refresh$', re.I)})
        if meta:
            match = re.search(r'url\s*=\s*[\x27"]?([^\x27"]+)', meta.get('content', ''), re.I)
            target = match[1].strip() if match else None
        if not target:
            match = re.search(r'(?:window\.)?location(?:\.href)?\s*=\s*[\x27"]([^\x27"]+)[\x27"]|(?:window\.)?location\.(?:replace|assign)\(\s*[\x27"]([^\x27"]+)[\x27"]\s*\)', response.text)
            target = next((v for v in match.groups() if v), None) if match else None
        if not target:
            raise ValueError('No public application redirect; keeping source link')
        url = urljoin(response.url, target)
        if is_jobright(url):
            raise ValueError('Refusing Jobright redirect; keeping source link')
    raise ValueError('Too many application redirects')

def body(url, http):
    if aggregator(url):
        return None
    response = http.get(url)
    response.raise_for_status()
    if invalid_destination(response.url):
        raise ValueError('Maintenance, error or login destination')
    soup = BeautifulSoup(decoded(response), 'html.parser')
    descriptions = []
    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key.lower() in ('description', 'jobdescription', 'descriptionhtml', 'qualifications') and isinstance(child, str):
                    descriptions.append(text(child))
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    for script in soup.find_all('script', type=re.compile(r'application/(?:ld\+)?json')):
        try:
            walk(json.loads(script.string or script.get_text()))
        except (ValueError, TypeError):
            pass
    return '\n'.join(descriptions + [text(str(soup.find('main') or soup))]).strip() or None
