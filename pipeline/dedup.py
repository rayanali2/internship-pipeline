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
    return tuple(sorted('intern' if token == 'internship' else token for token in tokens if token != 'student'))

def same_title(left, right):
    return normalize(left) == normalize(right) or bool(title_signature(left)) and title_signature(left) == title_signature(right)

def direct_apply_url(company, title, inventory):
    if not normalize(company) or not title_signature(title):
        return None
    urls = {clean_url(j.url) for j in inventory if j.active and normalize(j.company) == normalize(company)
            and same_title(j.title, title) and not aggregator(j.url) and urlsplit(j.url).scheme == 'https'
            and urlsplit(j.url).path.strip('/')}
    return next(iter(urls)) if len(urls) == 1 else None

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
        index = next((i for i, old in enumerate(found) if normalize(old.company) == normalize(job.company)
                      and normalize(old.location) == normalize(job.location) and same_title(old.title, job.title)), None)
        if index is None:
            found.append(job)
        elif (is_jobright(found[index].url) and not is_jobright(job.url)) or (aggregator(found[index].url) and not aggregator(job.url)):
            found[index] = job
    seen, result = set(), []
    for job in found:
        key = clean_url(job.url)
        if key not in seen:
            seen.add(key)
            result.append(job)
    return result

def workday_requisition(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    if not (host.endswith('.myworkdayjobs.com') or (host == 'zapply.jobs' and parsed.path.startswith('/l/d/workday-'))):
        return None
    match = re.search(r'(?:_|-)(JR\d+|REQ\d+)(?:/|$)', parsed.path, re.I)
    return match[1].upper() if match else None

def match_existing(job, rows):
    exact = [r for r in rows if (r.get('Job ID') and r['Job ID'] == job.job_id) or (r.get('Website') and clean_url(r['Website']) == clean_url(job.url))]
    if exact:
        return exact
    requisition = workday_requisition(job.url)
    return [r for r in rows if normalize(r.get('Company Name', '')) == normalize(job.company)
            and (same_title(r.get('Position', ''), job.title)
                 or requisition is not None and requisition == workday_requisition(r.get('Website', '')))]
