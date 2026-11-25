import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from pipeline.http import is_jobright

def clean_url(url):
    p = urlsplit(url)
    query = sorted((k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() != 'ref')
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip('/'), urlencode(query), ''))

def normalize(value):
    value = re.sub(r'\(?summer\s+2027\)?\s*$', '', value, flags=re.I)
    return re.sub(r'[^a-z0-9]', '', unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode().lower())

def company_title(company, title):
    return normalize(company), normalize(title)

def title_signature(title):
    title = re.sub(r'\(?summer\s+2027\)?\s*$', '', title, flags=re.I)
    title = unicodedata.normalize('NFKD', title).encode('ascii', 'ignore').decode().lower()
    tokens = re.findall(r'[a-z0-9]+', title)
    aliases = {'internship':'intern', 'engineering':'engineer'}
    return tuple(sorted(aliases.get(token, token) for token in tokens if token != 'student'))

def same_title(left, right):
    return normalize(left) == normalize(right) or bool(title_signature(left)) and title_signature(left) == title_signature(right)

def direct_apply_url(company, title, inventory):
    if not normalize(company) or not title_signature(title):
        return None
    urls = {}
    for job in inventory:
        if (job.active and normalize(job.company) == normalize(company) and same_title(job.title, title)
                and not aggregator(job.url) and urlsplit(job.url).scheme == 'https' and urlsplit(job.url).path.strip('/')):
            key = canonical_requisition(job.url, job.job_id) or ('url', clean_url(job.url))
            urls.setdefault(key, clean_url(job.url))
    return next(iter(urls.values())) if len(urls) == 1 else None

def prefer_direct_links(jobs, inventory=None):
    inventory = list(jobs) if inventory is None else inventory
    replacements = [(job, direct_apply_url(job.company, job.title, inventory)) for job in jobs if is_jobright(job.url)]
    for job, url in replacements:
        if url:
            job.url, job.job_id = url, identify(url)

def aggregator(url):
    host = urlsplit(url).hostname or ''
    return any(host == h or host.endswith('.' + h) for h in ('jobright.ai', 'go.vansh.nyc', 'zapply.jobs', 'simplify.jobs'))

def identify(url):
    p = urlsplit(url)
    parts = p.path.strip('/').split('/')
    if 'greenhouse.io' in p.netloc and len(parts) >= 3 and 'jobs' in parts:
        return f'greenhouse:{parts[0]}:{parts[parts.index("jobs") + 1]}'
    if 'ashbyhq.com' in p.netloc and len(parts) >= 2:
        return f'ashby:{parts[0]}:{parts[1]}'
    if 'lever.co' in p.netloc and len(parts) >= 2:
        return f'lever:{parts[0]}:{parts[1]}'
    return 'url:' + clean_url(url)

def unique(jobs):
    found = []
    for job in jobs:
        requisition = canonical_requisition(job.url, job.job_id)
        def matches(old):
            if normalize(old.company) != normalize(job.company):
                return False
            previous = canonical_requisition(old.url, old.job_id)
            if requisition and previous:
                return requisition == previous
            return normalize(old.location) == normalize(job.location) and same_title(old.title, job.title)
        index = next((i for i, old in enumerate(found) if matches(old)), None)
        if index is None:
            found.append(job)
        elif (is_jobright(found[index].url) and not is_jobright(job.url)) or (aggregator(found[index].url) and not aggregator(job.url)):
            found[index] = job
    seen, result = set(), []
    for job in found:
        key = clean_url(job.url), canonical_requisition(job.url, job.job_id)
        if key not in seen:
            seen.add(key)
            result.append(job)
    return result

def workday_requisition(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    if not (host.endswith('.myworkdayjobs.com') or (host == 'zapply.jobs' and parsed.path.startswith('/l/d/workday-'))):
        return None
    match = re.search(r'(?:/|_|-)(JR\d+|REQ\d+|R\d+|J-\d+)(?:/|$)', parsed.path, re.I)
    return match[1].upper() if match else None

def canonical_requisition(url, job_id=''):
    try:
        parsed = urlsplit(url or '')
    except ValueError:
        return None
    host = parsed.hostname or ''
    if url and (parsed.scheme not in ('http', 'https') or not host):
        return None
    greenhouse = host == 'greenhouse.io' or host.endswith('.greenhouse.io')
    ids = {value for key, value in parse_qsl(parsed.query) if key == 'gh_jid' or greenhouse and key == 'token'}
    if ids:
        return ('greenhouse', next(iter(ids))) if len(ids) == 1 and all(re.fullmatch(r'\d+', value) for value in ids) else None
    if greenhouse:
        match = re.search(r'/jobs/(\d+)(?:/|$)', parsed.path)
        if match:
            return 'greenhouse', match[1]
    parts = parsed.path.strip('/').split('/')
    for provider, domain in (('ashby', 'ashbyhq.com'), ('lever', 'lever.co')):
        if (host == domain or host.endswith('.' + domain)) and len(parts) >= 2:
            return provider, parts[1].casefold()
    requisition = workday_requisition(url or '')
    if requisition:
        return 'workday', requisition
    if job_id.startswith('url:'):
        return canonical_requisition(job_id[4:])
    parts = job_id.split(':')
    if len(parts) == 3 and parts[0] in ('greenhouse', 'ashby', 'lever', 'workday') and parts[1] and parts[2]:
        return parts[0], parts[2].upper() if parts[0] == 'workday' else parts[2].casefold()
    return None

def match_existing(job, rows):
    requisition = canonical_requisition(job.url, job.job_id)
    def matches(row, exact=False):
        previous = canonical_requisition(row.get('Website', ''), row.get('Job ID') or '')
        if requisition and previous and requisition != previous:
            return False
        if exact:
            return (row.get('Job ID') and row['Job ID'] == job.job_id) or (row.get('Website') and clean_url(row['Website']) == clean_url(job.url))
        return normalize(row.get('Company Name', '')) == normalize(job.company) and (
            requisition is not None and requisition == previous or same_title(row.get('Position', ''), job.title))
    exact = [row for row in rows if matches(row, exact=True)]
    if exact:
        return exact
    return [row for row in rows if matches(row)]
