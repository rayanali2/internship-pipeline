import re
from datetime import date, timedelta
from urllib.parse import urlsplit
from dateutil import parser
from pipeline.dedup import aggregator, company_title, identify
from pipeline.sources import greenhouse, ashby, lever
from pipeline.sources.common import text
from pipeline.http import is_jobright, invalid_destination

CLOSED = r'no longer accepting|position has been filled|job not found|no longer available'
RESTRICTED = r'US citizens? only|U\.?S\.? citizenship|(?:security\s+clearance|citizenship)\s+(?:is\s+)?required|must.{0,25}(?:citizen|clearance)'

def deadline_from_text(content):
    content = text(content)
    match = re.search(r'(?:application deadline|closing date|applications? (?:close|due)|apply by)\s*[:\-]?\s*((?:[A-Za-z]+\s+\d{1,2},?\s+20\d{2})|(?:20\d{2}-\d{2}-\d{2})|(?:\d{1,2}\s+[A-Za-z]+\s+20\d{2}))', content, re.I)
    if not match:
        return None
    result = parser.parse(match[1]).date()
    if re.search(r'accepted until 11:59\s*PM on the day prior', content, re.I):
        result -= timedelta(days=1)
    return result.isoformat()

def check_deadline(job, http, errors=None):
    if aggregator(job.url) and not (is_jobright(job.url) and http.jobright_page_allowed(job.url)):
        return {'Deadline Type': 'Not checked'}, False
    try:
        response = http.get(job.url)
        if invalid_destination(response.url):
            raise ValueError('Maintenance, error or login destination')
        if response.status_code in (404, 410):
            return {}, True
        response.raise_for_status()
        content = text(response.text)
        if re.search(CLOSED + '|' + RESTRICTED, content, re.I):
            return {}, True
        deadline = deadline_from_text(content)
        result = {'Deadline Type': 'Fixed date' if deadline else 'Rolling / none posted', 'Last Checked': date.today().isoformat()}
        if deadline:
            result['Application Deadline'] = deadline
        return result, bool(deadline and deadline < date.today().isoformat())
    except Exception as exc:
        if errors is not None:
            errors.append(f'Deadline {job.company}: {type(exc).__name__}: {exc}')
        return {'Deadline Type': 'Not checked'}, False

def workday_api(url):
    p = urlsplit(url)
    if not re.search(r'\.wd\d+\.myworkdayjobs\.com$', p.hostname or ''):
        return None
    parts = p.path.strip('/').split('/')
    if parts and re.fullmatch(r'[a-z]{2}-[A-Z]{2}', parts[0]):
        parts = parts[1:]
    if len(parts) < 3 or parts[1] != 'job':
        return None
    tenant = p.hostname.split('.')[0]
    return f'https://{p.hostname}/wday/cxs/{tenant}/{parts[0]}/job/' + '/'.join(parts[2:])

def live(row, http):
    url = row.get('Website', '')
    job_id = row.get('Job ID') or identify(url)
    if job_id.split(':')[0] in ('greenhouse', 'ashby', 'lever'):
        kind, board, key = job_id.split(':', 2)
        module = {'greenhouse': greenhouse, 'ashby': ashby, 'lever': lever}[kind]
        response = http.get(module.URL.format(board))
        response.raise_for_status()
        return any(j.job_id == job_id and j.active for j in module.parse(response.json(), board))
    api = workday_api(url)
    smart = re.search(r'smartrecruiters\.com/([^/]+)/(\d+)', url)
    if smart:
        api = f'https://api.smartrecruiters.com/v1/companies/{smart[1]}/postings/{smart[2]}'
    response = http.get(api or url)
    if invalid_destination(response.url):
        raise ValueError('Maintenance, error or login destination')
    if response.status_code in (404, 410):
        return False
    response.raise_for_status()
    if api and 'myworkdayjobs' in api and response.json().get('postingAvailable') is False:
        return False
    return not bool(re.search(CLOSED, text(response.text), re.I))

def run(rows, notion, http, inventory, errors):
    count = 0
    for row in rows:
        if row.get('Status') not in ('Wishlist', 'Preparing') or row.get('Deadline Type') == 'Closed':
            continue
        try:
            flags = row.get('Flags', [])
            if row.get('Application Deadline', '9999')[:10] < date.today().isoformat() and row.get('Application Deadline'):
                update = {'Deadline Type': 'Closed', 'Flags': list(dict.fromkeys(flags + ['Closed?']))}
            elif aggregator(row.get('Website', '')):
                matches = [j for j in inventory if company_title(j.company, j.title) == company_title(row.get('Company Name', ''), row.get('Position', ''))]
                if not matches or any(j.active for j in matches):
                    continue
                update = {'Flags': list(dict.fromkeys(flags + ['Closed?']))}
            elif row.get('Website'):
                update = {'Last Checked': date.today().isoformat()} if live(row, http) else {'Deadline Type': 'Closed', 'Flags': list(dict.fromkeys(flags + ['Closed?']))}
            else:
                continue
            if update.get('Deadline Type') == 'Closed' or 'Closed?' in update.get('Flags', []):
                update['Apply Lane'] = None
            notion.update(row, update)
            count += 1
        except Exception as exc:
            errors.append(f'Health {row.get("Company Name")}: {type(exc).__name__}: {exc}')
    return count
