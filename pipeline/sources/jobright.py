from .common import tables
from bs4 import BeautifulSoup
import json
import re
from urllib.parse import urljoin, urlsplit
from pipeline.dedup import aggregator, clean_url

def parse(payload, source='jobright', now=None):
    return tables(payload, source, now)

def direct_link(content, base):
    soup = BeautifulSoup(content, 'html.parser')
    candidates = []
    for anchor in soup.find_all('a', href=True):
        url = urljoin(base, anchor['href'])
        if re.search(r'apply|application|company (?:site|website)', anchor.get_text(' ', strip=True), re.I):
            candidates.append(url)
        elif re.search(r'greenhouse\.io|ashbyhq\.com|lever\.co|myworkdayjobs\.com|smartrecruiters\.com', urlsplit(url).hostname or ''):
            candidates.append(url)
    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key.lower() in ('applyurl', 'applicationurl', 'applylink', 'externalurl', 'originalurl', 'joburl') and isinstance(child, str):
                    candidates.append(child)
                elif key == '@type' and child == 'JobPosting' and isinstance(value.get('url'), str):
                    candidates.append(value['url'])
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    for script in soup.find_all('script', type=re.compile(r'application/(?:ld\+)?json')):
        try:
            walk(json.loads(script.string or script.get_text()))
        except (ValueError, TypeError):
            continue
    return next((clean_url(url) for url in candidates if urlsplit(url).scheme == 'https' and urlsplit(url).hostname and not aggregator(url)), None)

def resolve(url, http):
    if not http.jobright_page_allowed(url):
        return None
    response = http.get(url)
    response.raise_for_status()
    return direct_link(response.text, response.url)
