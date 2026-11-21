import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

def clean_url(url):
    p = urlsplit(url)
    query = sorted((k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() != 'ref')
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip('/'), urlencode(query), ''))

def normalize(value):
    value = re.sub(r'\(?summer\s+2027\)?\s*$', '', value, flags=re.I)
    return re.sub(r'[^a-z0-9]', '', unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode().lower())

def company_title(company, title):
    return normalize(company), normalize(title)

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
    found = {}
    for job in jobs:
        key = (*company_title(job.company, job.title), normalize(job.location))
        if key not in found or (aggregator(found[key].url) and not aggregator(job.url)):
            found[key] = job
    seen, result = set(), []
    for job in found.values():
        key = clean_url(job.url)
        if key not in seen:
            seen.add(key)
            result.append(job)
    return result

def match_existing(job, rows):
    exact = [r for r in rows if (r.get('Job ID') and r['Job ID'] == job.job_id) or (r.get('Website') and clean_url(r['Website']) == clean_url(job.url))]
    if exact:
        return exact
    return [r for r in rows if company_title(r.get('Company Name', ''), r.get('Position', '')) == company_title(job.company, job.title)]
