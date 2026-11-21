from pipeline.models import Job
from pipeline.dedup import identify, clean_url
from .common import date, tables

def parse(payload, source='simplify', now=None):
    if isinstance(payload, str):
        return tables(payload, source, now)
    return [Job(j['company_name'], j['title'], ', '.join(j.get('locations', [])), clean_url(j['url']), source,
                body=' '.join(j.get('degrees', [])) + ' ' + j.get('sponsorship', ''),
                posted=date(j.get('date_posted'), now), job_id=identify(j['url']),
                active=j.get('active', True) and j.get('is_visible', True) and not (j.get('degrees') and all(d in ("Master's", 'PhD', 'MBA', 'JD', 'MD', 'PharmD') for d in j['degrees'])),
                term=' '.join(j.get('terms', [])), category=j.get('category', '')) for j in payload]
