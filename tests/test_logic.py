from datetime import datetime, timezone, date
import pytest
from pipeline.config import load
from pipeline.models import Job
from pipeline.dedup import clean_url, normalize, unique, match_existing, identify
from pipeline.filters import keep, term_status
from pipeline.healthcheck import deadline_from_text, workday_api
from pipeline.digest import subject, render

NOW = datetime(2026, 11, 21, tzinfo=timezone.utc)

def job(**kwargs):
    values = dict(company='Lyft', title='Software Intern', location='Toronto, Canada', url='https://employer.example/job', source='test', posted=NOW, body='Summer 2027')
    values.update(kwargs)
    return Job(**values)

def test_clean_normalize():
    assert clean_url('https://EXAMPLE.com/jobs/1/?utm_source=x&ref=y&id=2#top') == 'https://example.com/jobs/1?id=2'
    assert normalize('Software Engineer (Summer 2027)') == normalize('Software Engineer')
    assert identify('https://jobs.ashbyhq.com/notion/abc/application') == 'ashby:notion:abc'

def test_dedup_direct_preferred():
    a = job(url='https://jobright.ai/jobs/info/1')
    b = job(url='https://company.example/job')
    assert unique([a, b]) == [b]
    assert unique([]) == []
    row = {'Company Name': 'LYFT', 'Position': 'Software Intern (Summer 2027)'}
    assert match_existing(b, [row]) == [row]

def test_dedup_reordered_student_intern_title():
    new = job(company='Celestica', title='Salesforce Developer 1 Intern')
    existing = {'Company Name':'Celestica', 'Position':'Student Intern, Salesforce Developer 1', 'Website':'https://jobright.ai/jobs/info/existing'}
    assert match_existing(new, [existing]) == [existing]
    assert not match_existing(new, [dict(existing, Position='Student Intern, Salesforce Developer 2')])
    assert not match_existing(new, [dict(existing, **{'Company Name':'Other Company'})])
    assert match_existing(job(title=''), [{'Company Name':'Other', 'Position':''}]) == []
    assert unique([new, job(company='Celestica', title='Student Intern, Salesforce Developer 1')]) == [new]
    first = job(title='Full-stack Intern')
    assert unique([first, job(title='Fullstack Intern')]) == [first]

@pytest.mark.parametrize('value,expected', [('Summer 2027', True), ('May 2027 start', True), ('2027 May - September', True), ('Winter 2027', False), ('Fall 2026', False), ('Fall 2027 only', False), ('Summer 2026', False), ('Unclear', None), ('Summer 2027 or Fall 2027', True)])
def test_terms(value, expected):
    assert term_status(value) is expected

@pytest.mark.parametrize('kwargs,expected', [({}, True), ({'location':'London, UK'}, False), ({'title':'Mechanical Engineering Intern'}, False), ({'title':'Software Intern 🔒'}, False), ({'title':'Software Intern 🎓'}, False), ({'body':'Winter 2027'}, False), ({'body':'Summer 2027 US citizens only'}, False), ({'body':'Summer 2027 security clearance required'}, True), ({'location':'Seattle, WA', 'body':'Summer 2027 security clearance required'}, False), ({'body':'Summer 2027 US security clearance required'}, False), ({'body':'Summer 2027 12-month co-op'}, False), ({'company':'Tiny Unknown LLC', 'body':'Summer 2027 8-month co-op'}, False), ({'company':'Shopify', 'body':'Summer 2027 8-month co-op'}, True), ({'company':'Palantir', 'title':'Year at Palantir - Software Engineer, Internship'}, False), ({'body':'Summer 2027 4-month co-op'}, True), ({'title':'Business Systems Analyst Co-op'}, True), ({'title':'Cybersecurity Analyst Intern'}, True), ({'title':'Audit Intern'}, False), ({'title':'Growth Marketing Intern'}, False), ({'title':'GTM Engineer Intern'}, True), ({'location':'Seattle, WA', 'company':'Tiny Unknown LLC'}, True), ({'location':'Seattle, WA', 'company':'Lyft'}, True), ({'location':'Seattle, WA', 'body':'Summer 2027 no sponsorship'}, False), ({'body':'Must be pursuing a PhD Summer 2027'}, False), ({'body':'Summer 2027 Bachelor or MS student'}, True), ({'body':'', 'source':'test'}, True), ({'body':'', 'source':'jobright_swe'}, True), ({'posted':None}, False)])
def test_filters(kwargs, expected):
    assert keep(job(**kwargs), load(), now=NOW) is expected

def test_workday_quirk():
    assert deadline_from_text('<p>Application Deadline: November 30, 2026. Applications accepted until 11:59 PM on the day prior.</p>') == '2026-11-29'
    assert deadline_from_text('Application Deadline: 2026-11-30') == '2026-11-30'
    assert deadline_from_text('Rolling applications') is None
    assert workday_api('https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/US-CA-Santa-Clara/AI_JR2') == 'https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/nvidiaexternalcareersite/job/US-CA-Santa-Clara/AI_JR2'

def test_reported_age_inclusive_boundary():
    from datetime import timedelta
    assert keep(job(age_days=2, posted=NOW - timedelta(days=2, seconds=1)), load(), now=NOW)
    assert not keep(job(age_days=3, posted=NOW - timedelta(days=3)), load(), now=NOW)

def test_remote_foreign_location_and_degree_options():
    assert not keep(job(location='Remote in Germany'), load(), now=NOW)
    assert keep(job(body='Summer 2027 pursuing a bachelor or masters degree'), load(), now=NOW)
    assert keep(job(source='jobright_data', title='Data Analyst Intern'), load(), now=NOW)

def test_digest_subject_and_empty():
    assert subject(date(2026, 11, 21), 2, 3, 4) == 'Internship digest · Nov 21 · 2 new · 3 to apply · 4 follow-ups'
    title, html = render([], {}, date(2026, 11, 21))
    assert '0 new · 0 to apply · 0 follow-ups' in title
    assert 'Apply batch' not in html
    assert 'Pipeline counts' in html

def test_digest_order_and_escaping():
    row = {'id':'1', 'Company Name':'<script>x</script>', 'Position':'SWE', 'Status':'Wishlist', 'Apply Lane':'Auto', 'Website':'javascript:evil', 'Flags':[]}
    manual = dict(row, id='2', **{'Apply Lane':'Manual', 'Flags':['Custom resume']})
    _, html = render([row, manual], {'errors':['<oops>'], 'actions':[{'subject':'OA', 'url':'https://example.com'}]})
    assert '<script>' not in html and 'javascript:' not in html
    assert html.index('Action needed') < html.index('Apply batch') < html.index('Needs human') < html.index('Run errors')

def test_independently_authorized_sponsorship_kept_and_defense_blocked():
    body = 'Summer 2027. We do not provide immigration sponsorship for internship positions; however, candidates who are independently eligible for employment authorization, including F-1 students with CPT or OPT, may be considered.'
    assert keep(job(location='San Jose, CA', company='Illumio', body=body), load(), now=NOW)
    assert not keep(job(location='Seattle, WA', body='Summer 2027 no sponsorship'), load(), now=NOW)
    for company in ('Shield AI', 'Anduril Industries', 'Arete', 'Sierra Nevada Corporation', 'Leonardo DRS'):
        assert not keep(job(location='Dallas, TX', company=company), load(), now=NOW)
    assert not keep(job(location='Tempe, AZ', company='Viasat', title='Embedded SWE Intern - Viasat Government'), load(), now=NOW)
    assert keep(job(location='Carlsbad, CA', company='Viasat', title='Software Engineer Intern'), load(), now=NOW)

def test_itar_and_pursuing_ms_filtered():
    assert not keep(job(location='Los Angeles, CA', body='Summer 2027. This position requires access to ITAR-controlled data; applicants must be U.S. persons.'), load(), now=NOW)
    assert not keep(job(location='New York, NY', body='Summer 2027. Currently pursuing a MS degree in Computer Science.'), load(), now=NOW)
    assert keep(job(location='New York, NY', body='Summer 2027. Currently pursuing a BS or MS degree in Computer Science.'), load(), now=NOW)

def test_term_months_and_slots():
    from pipeline.filters import term_months
    from pipeline import reports
    from datetime import datetime, timezone
    assert term_months('This is a 12-month internship') == 12
    assert term_months('4, 8 or 12 month co-op terms available') == 4
    assert term_months('Year at Palantir') == 12
    assert term_months('requires 12 months of experience') is None
    assert term_months('Summer 2027 internship') is None
    am = datetime(2026, 12, 4, 10, 17, tzinfo=timezone.utc)   # 5:17 Toronto
    backup = datetime(2026, 12, 4, 12, 47, tzinfo=timezone.utc)  # 7:47 Toronto
    pm = datetime(2026, 12, 4, 19, 17, tzinfo=timezone.utc)   # 14:17 Toronto
    assert reports.started_same_slot(am.isoformat(), backup)
    assert not reports.started_same_slot(am.isoformat(), pm)
