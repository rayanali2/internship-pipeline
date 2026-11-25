from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
import requests
from pipeline.config import load
from pipeline.filters import keep, region
from pipeline.models import Job
from pipeline.run import add_jobs, backfill, empty_report, proposed
from pipeline.healthcheck import run as health_run
from pipeline.dedup import match_existing

NOW = datetime.now(timezone.utc)

def job(**kwargs):
    values = dict(company='Microsoft', title='Software Intern', location='Canada',
                  url='https://example.com/job', source='test', posted=NOW, body='Summer 2027')
    values.update(kwargs)
    return Job(**values)

@pytest.mark.parametrize('title', ['Software Engineer I', 'Senior Developer'])
def test_body_internship_does_not_qualify(title):
    assert not keep(job(title=title, body='Internship opportunities available Summer 2027'), load())

@pytest.mark.parametrize('title', ['Software Intern', 'Software Co-op', 'Software Coop', 'Software Stagiaire', 'Software Student'])
def test_title_internship_forms(title):
    assert keep(job(title=title), load())

@pytest.mark.parametrize('title', ['Software MBA Intern', 'Software PhD Intern', 'Software Ph.D. Intern', "Software Master’s Intern", "Software Master's Intern", 'Software MS Intern'])
def test_advanced_degree_titles(title):
    assert not keep(job(title=title), load())

def test_bachelors_and_masters_not_only():
    assert keep(job(title="Software Bachelor's or Master's Intern"), load())

def test_workday_requisition_matches_shortlink_despite_title_change():
    candidate = job(company='Salesforce', title='Summer 2027 Intern - Product Management',
                    url='https://zapply.jobs/l/d/workday-salesforce-external-career-site-JR367659?s=gh')
    row = {'Company Name':'Salesforce', 'Position':'Futureforce Product Management Intern',
           'Website':'https://salesforce.wd12.myworkdayjobs.com/Futureforce_Internships/job/California/PM_JR367659'}
    assert match_existing(candidate, [row]) == [row]
    assert not match_existing(candidate, [dict(row, Website=row['Website'].replace('JR367659','JR999999'))])
    assert not match_existing(candidate, [dict(row, **{'Company Name':'Other'})])

@pytest.mark.parametrize('location,expected', [
    ('Des Moines, IA, Waterloo, IA, Moline, IL', 'US'), ('Waterloo, Ontario', 'Canada'),
    ('Waterloo, ON', 'Canada'), ('Waterloo', 'Canada'), ('Toronto', 'Canada'),
    ('Portland, Maine', 'US'), ('Remote Canada / New Mexico', 'US'), ('Remote Canada', 'Canada')])
def test_region_province_country_and_us_priority(location, expected):
    assert region(location, load()) == expected

@pytest.mark.parametrize('location,tier', [('Canada','T1'), ('California','T2')])
def test_live_tier_options(location, tier):
    assert proposed(job(location=location), None, load())['Tier'] == tier

class NotionRecorder:
    def __init__(self):
        self.creates, self.updates = [], []
    def create(self, values):
        self.creates.append(values)
        return dict(values, id='dry-test')
    def update(self, row, values):
        self.updates.append(values)
        row.update(values)

@pytest.mark.parametrize('advanced,expected', [(True,0), (False,1)])
def test_classifier_advanced_degree_gate(monkeypatch, advanced, expected):
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [dict(advanced_degree_only=advanced, term_ok=True,
        category='SWE', resume_variant='Backend', flags=[], fit_note='Fit')])
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline', lambda *a: ({},False))
    notion = NotionRecorder()
    assert add_jobs([job()], [], notion, None, load(), empty_report()) == expected
    assert len(notion.creates) == expected

def test_additions_deduplicated_across_location_spellings(monkeypatch):
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [None]*len(batch))
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline', lambda *a: ({},False))
    notion = NotionRecorder()
    jobs = [job(url='https://example.com/job/1', location='San Jose, CA'),
            job(url='https://example.com/job/2', location='San Jose, California, US')]
    assert add_jobs(jobs, [], notion, None, load(), empty_report()) == 1
    assert len(notion.creates) == 1

@pytest.mark.parametrize('path', ['maintenance-page.html', 'error', 'login', 'sign-in'])
def test_bad_redirect_preserves_original_and_no_closed(monkeypatch, path):
    original = 'https://go.vansh.nyc/source'
    response = SimpleNamespace(url='https://static.community.workday.com/'+path,
                               status_code=200, text='job not found', raise_for_status=lambda: None)
    http = SimpleNamespace(get=lambda url: response)
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [None])
    notion, report = NotionRecorder(), empty_report()
    candidate = job(url=original)
    assert add_jobs([candidate], [], notion, http, load(), report) == 1
    assert candidate.url == original
    assert notion.creates[0]['Website'] == original
    assert 'Closed?' not in notion.creates[0]['Flags']
    assert report['errors']
    row = dict(notion.creates[0], Status='Wishlist')
    before = deepcopy(row)
    assert health_run([row], notion, http, [], report['errors']) == 0
    assert row == before and not notion.updates

@pytest.mark.parametrize('failure', ['json', '503', 'timeout', 'board404'])
def test_health_failure_does_not_mutate(failure):
    row = {'Company Name':'Example', 'Status':'Wishlist', 'Website':'https://example.com/job', 'Flags':[]}
    response = requests.Response()
    response.status_code, response.url = 200, row['Website']
    response._content = b'not JSON'
    if failure in ('json', 'board404'):
        row['Job ID'] = 'ashby:example:123'
    if failure == '503':
        response.status_code = 503
    if failure == 'board404':
        response.status_code = 404
    def get(url):
        if failure == 'timeout':
            raise requests.Timeout('timed out')
        return response
    notion, errors, before = NotionRecorder(), [], deepcopy(row)
    assert health_run([row], notion, SimpleNamespace(get=get), [], errors) == 0
    assert row == before and not notion.updates
    assert len(errors) == 1

def test_health_empty_rows():
    notion = NotionRecorder()
    assert health_run([], notion, None, [], []) == 0

@pytest.mark.parametrize('website,expected', [('https://careers.example.com/',0), ('https://example.com/jobs/123',1)])
def test_homepage_is_not_confident_job_id_backfill(website, expected):
    candidate = job(company='Example', url='https://example.com/jobs/123', job_id='ashby:example:123')
    row = {'Company Name':'Example', 'Position':candidate.title, 'Website':website}
    notion, errors = NotionRecorder(), []
    assert backfill([row], [candidate], notion, errors) == expected
    assert len(notion.updates) == expected and not errors

def test_health_redirect_is_not_closure():
    response = requests.Response()
    response.status_code, response.url = 200, 'https://careers.example.com/job/123'
    response._content = b'Open role'
    row = {'Company Name':'Example', 'Status':'Wishlist', 'Website':'https://example.eightfold.ai/careers/job/123', 'Flags':[]}
    notion, errors = NotionRecorder(), []
    assert health_run([row], notion, SimpleNamespace(get=lambda url: response), [], errors) == 1
    assert 'Closed?' not in row['Flags'] and row.get('Deadline Type') != 'Closed'
    assert not errors

def test_health_bad_destination_unchanged():
    response = requests.Response()
    response.status_code, response.url = 404, 'https://example.com/maintenance-page'
    row = {'Company Name':'Example', 'Status':'Wishlist', 'Website':'https://example.com/job/123', 'Flags':[]}
    notion, errors, before = NotionRecorder(), [], deepcopy(row)
    assert health_run([row], notion, SimpleNamespace(get=lambda url: response), [], errors) == 0
    assert row == before and not notion.updates and errors

@pytest.mark.parametrize('status', [404, 410])
def test_health_confirmed_http_closure(status):
    response = requests.Response()
    response.status_code, response.url = status, 'https://example.com/job/123'
    notion, errors = NotionRecorder(), []
    row = {'Company Name':'Example', 'Status':'Wishlist', 'Website':response.url, 'Flags':[]}
    assert health_run([row], notion, SimpleNamespace(get=lambda url: response), [], errors) == 1
    assert row['Deadline Type'] == 'Closed' and row['Flags'] == ['Closed?']
    assert not errors
