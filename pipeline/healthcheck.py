import re
from datetime import timedelta
from urllib.parse import urlsplit
from dateutil import parser
from pipeline.dedup import aggregator, company_title, identify
from pipeline.sources import greenhouse, ashby, lever
from pipeline.sources.common import text
from pipeline.http import is_jobright, invalid_destination, hop_detail
from pipeline import clock

CLOSED = r'no longer accepting|position has been filled|job not found|no longer available'
RESTRICTED = r'US citizens? only|U\.?S\.? citizenship|(?:security\s+clearance|citizenship)\s+(?:is\s+)?required|must.{0,25}(?:citizen|clearance)'

class UnknownCheck(Exception):
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category

def failure_detail(exc, response=None):
    if response is None:
        response = getattr(exc, 'response', None)
    hops = hop_detail(response if response is not None else exc)
    return f'{type(exc).__name__}: {exc}' + ('; ' + hops if hops else '')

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
        result = {'Deadline Type': 'Fixed date' if deadline else 'Rolling / none posted', 'Last Checked': clock.today().isoformat()}
        if deadline:
            result['Application Deadline'] = deadline
        return result, bool(deadline and deadline < clock.today().isoformat())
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
    response = None
    workday = workday_api(row.get('Website', ''))
    try:
        return check_live(row, http)
    except Exception as exc:
        response = getattr(exc, 'health_response', None)
        if response is None:
            response = getattr(exc, 'response', None)
        category = 'workday' if workday else 'forbidden' if response is not None and response.status_code == 403 else None
        if category:
            raise UnknownCheck(category, failure_detail(exc, response)) from exc
        raise

def check_live(row, http):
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
    try:
        if invalid_destination(response.url):
            raise ValueError('Maintenance, error or login destination')
        workday = workday_api(url)
        if response.status_code in (404, 410) and not workday:
            return False
        response.raise_for_status()
        if workday:
            payload = response.json()
            if not isinstance(payload, dict) or not (isinstance(payload.get('jobPostingInfo'), dict) or isinstance(payload.get('postingAvailable'), bool)):
                raise ValueError('Unexpected Workday JSON response')
            return payload.get('postingAvailable') is not False
        return not bool(re.search(CLOSED, text(response.text), re.I))
    except Exception as exc:
        exc.health_response = response
        raise

def run(rows, notion, http, inventory, errors, report=None, stop=None):
    count = 0
    report = report if report is not None else {'counts':{}}
    for key in ('workday_checks_skipped', 'forbidden_checks_skipped'):
        report['counts'].setdefault(key, 0)
    today = clock.today().isoformat()
    # Rows in an apply lane first (those are the ones about to be applied to), then least recently checked,
    # so a time-budget cut rotates coverage across days without spending it on skipped rows.
    pending = sorted((row for row in rows if row.get('Status') in ('Wishlist', 'Preparing') and row.get('Deadline Type') != 'Closed'),
                     key=lambda row: (not row.get('Apply Lane'), row.get('Last Checked') or ''))
    for index, row in enumerate(pending):
        if stop and stop():
            deferred = report['counts'].setdefault('deferred_by_time_budget', {})
            deferred['healthcheck'] = deferred.get('healthcheck', 0) + len(pending) - index
            break
        if row.get('Last Checked') == today and not (row.get('Application Deadline') and row['Application Deadline'][:10] < today):
            continue
        try:
            flags = row.get('Flags', [])
            if row.get('Application Deadline', '9999')[:10] < clock.today().isoformat() and row.get('Application Deadline'):
                update = {'Deadline Type': 'Closed', 'Flags': list(dict.fromkeys(flags + ['Closed?']))}
            elif aggregator(row.get('Website', '')):
                matches = [j for j in inventory if company_title(j.company, j.title) == company_title(row.get('Company Name', ''), row.get('Position', ''))]
                if not matches or any(j.active for j in matches):
                    continue
                update = {'Flags': list(dict.fromkeys(flags + ['Closed?']))}
            elif row.get('Website'):
                update = {'Last Checked': clock.today().isoformat()} if live(row, http) else {'Deadline Type': 'Closed', 'Flags': list(dict.fromkeys(flags + ['Closed?']))}
            else:
                continue
            if update.get('Deadline Type') == 'Closed' or 'Closed?' in update.get('Flags', []):
                update['Apply Lane'] = None
            notion.update(row, update)
            count += 1
        except UnknownCheck as exc:
            report['counts'][exc.category + '_checks_skipped'] += 1
            report.setdefault('health_diagnostics', []).append({'company':row.get('Company Name'), 'row_id':row.get('id'), 'category':exc.category, 'detail':str(exc)})
        except Exception as exc:
            errors.append(f'Health {row.get("Company Name")}: {failure_detail(exc, getattr(exc, "health_response", None))}')
    return count
