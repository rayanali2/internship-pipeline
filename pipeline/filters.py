import re
from datetime import datetime, timezone, timedelta
from pipeline.dedup import normalize

def term_status(value):
    target = bool(re.search(r'summer\s*2027|(?:may|june|july|august|sep\w*)\s*(?:\d{1,2},?\s*)?2027|2027.{0,30}(?:may|june|july|august|sep\w*)', value, re.I))
    other = bool(re.search(r'(?:fall|autumn|winter|spring)\s*20\d\d|summer\s*(?!2027)20\d\d|(?:may|june|july|august)\s*202[0-689]', value, re.I))
    return True if target else False if other else None

def region(location, config):
    f = config['filters']
    if re.search(f['canada'], location, re.I):
        return 'Canada'
    if re.search(f['us'], location, re.I):
        return 'US'
    if re.search(f['foreign_only'], location, re.I):
        return None
    return 'Remote/Other' if re.search('remote|anywhere|worldwide', location, re.I) else None

def keep(job, config, fresh=True, now=None):
    now = now or datetime.now(timezone.utc)
    f = config['filters']
    body = job.title + ' ' + job.body + ' ' + job.term
    if not job.active or any(x in body for x in ('🔒', '🎓')):
        return False
    if not re.search(f['internship'], body, re.I) or re.search(f['excluded_titles'], job.title, re.I):
        return False
    term = term_status(body)
    if term is False:
        return False
    job.term_unclear = term is None
    if job.source.startswith('jobright') and term is not True:
        return False
    if re.search(r'(?:Ph\.?D|master\W?s|MS|MSc)[ -]*(?:only|required)|(?:must|require\w*|pursu\w*).{0,30}(?:Ph\.?D|master\W?s)|^(?:PhD|Master\W?s)(?:\s+PhD)?\s*$', job.body, re.I) and not re.search(r'bachelor|undergrad', job.body, re.I):
        return False
    if re.search(r'(?:security\s+clearance|citizenship)\s+(?:is\s+)?required|US citizens? only|U\.?S\.? citizenship|must.{0,25}(?:citizen|clearance)', body, re.I):
        return False
    r = region(job.location, config)
    if r is None:
        return False
    if r == 'US':
        if any(x in body for x in ('🛂', '🇺🇸')) or re.search(r'no sponsorship|not.{0,25}sponsor|unable.{0,20}sponsor', body, re.I):
            return False
        if normalize(job.company) not in {normalize(c) for c in f['us_eligible_companies']}:
            return False
    job.category = next((k for k, pattern in f['categories'].items() if re.search(pattern, job.title, re.I)), '')
    if not job.category:
        return False
    if job.source == 'jobright_data' and not re.search(r'data engineer|\bAI\b|\bML\b|machine learning|data scien|artificial intelligence', body, re.I):
        return False
    new_by_age = job.age_days is not None and 0 <= job.age_days <= 2
    new_by_date = job.posted is not None and timedelta(0) <= now - job.posted <= timedelta(hours=48)
    if fresh and not (new_by_age or new_by_date):
        return False
    return True
