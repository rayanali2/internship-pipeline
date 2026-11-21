from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
import requests
from pipeline.config import load
from pipeline.models import Job
from pipeline.filters import keep, research_eligible
from pipeline.notion import Notion
from pipeline.postings import resolve, body
from pipeline.run import add_jobs, empty_report, proposed
from pipeline.sources.common import tables
from pipeline.dedup import identify, unique

def job(**kwargs):
    values = dict(company='Microsoft', title='Software Intern', location='Toronto, ON',
                  url='https://example.com/job/123', source='test', body='', posted=datetime.now(timezone.utc))
    values.update(kwargs)
    return Job(**values)

def response(url, content='', status=200):
    r = requests.Response()
    r.status_code, r.url, r._content = status, url, content.encode()
    return r

@pytest.mark.parametrize('markup', [
    '<meta http-equiv="refresh" content="0; URL=https://employer.example/jobs/123">',
    '<script>window.location.href="https://employer.example/jobs/123";</script>',
    '<script>location.replace("https://employer.example/jobs/123")</script>',
])
def test_html_redirects_resolve_to_final_ats(markup):
    calls = []
    def get(url):
        calls.append(url)
        return response(url, markup if len(calls)==1 else 'Job description')
    assert resolve('https://go.vansh.nyc/abc', SimpleNamespace(get=get)) == 'https://employer.example/jobs/123'
    assert len(calls) == 2

def test_http_redirect_final_url():
    assert resolve('https://zapply.jobs/l/1', SimpleNamespace(get=lambda url: response('https://employer.example/jobs/123'))) == 'https://employer.example/jobs/123'

@pytest.mark.parametrize('destination', ['https://example.com/login','https://static.community.workday.com/maintenance-page.html'])
def test_resolution_failure_does_not_return_bad_url(destination):
    with pytest.raises(ValueError):
        resolve('https://go.vansh.nyc/abc', SimpleNamespace(get=lambda url: response(destination)))

def test_empty_redirect_page_and_jobright_target_blocked():
    for markup in ['', '<meta http-equiv="refresh" content="0;url=https://jobright.ai/jobs/info/1">']:
        calls = []
        def get(url):
            calls.append(url)
            return response(url, markup)
        with pytest.raises(ValueError):
            resolve('https://zapply.jobs/l/1', SimpleNamespace(get=get))
        assert calls == ['https://zapply.jobs/l/1']

def test_parser_prefers_any_non_jobright_apply_link():
    for link in ['https://amazon.jobs/en/jobs/123', 'https://go.vansh.nyc/123']:
        content = '| Company | Role | Location |\n| Amazon | [Software Intern Summer 2027](https://jobright.ai/jobs/info/1) [Apply]('+link+') | Seattle, WA |'
        assert tables(content, 'test')[0].url == link

def test_parser_company_job_link_is_not_ignored():
    content = '| Company | Role | Location |\n| [Amazon](https://amazon.jobs/en/jobs/123) | [Software Intern Summer 2027](https://jobright.ai/jobs/info/1) | Seattle, WA |'
    assert tables(content, 'test')[0].url == 'https://amazon.jobs/en/jobs/123'

def test_default_jobright_body_not_fetched():
    assert body('https://jobright.ai/jobs/info/1', SimpleNamespace(get=lambda u: pytest.fail('Jobright fetched'))) is None

def test_resolved_url_used_for_website_and_id(monkeypatch):
    final = 'https://employer.example/jobs/123'
    http = SimpleNamespace(get=lambda u: response(final,'Responsibilities: Software engineering internship.'))
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [None]*len(batch))
    created = []
    def create(values):
        created.append(values)
        return dict(values,id='dry-new')
    notion = SimpleNamespace(create=create)
    candidate = job(url='https://go.vansh.nyc/abc')
    assert add_jobs([candidate],[],notion,http,load(),empty_report()) == 1
    assert created[0]['Website'] == final and created[0]['Job ID'] == identify(final)

def test_non_jobright_link_deduplicates_without_jobright_fetch():
    content = '| Company | Role | Location |\n| Amazon | [Software Intern Summer 2027](https://jobright.ai/jobs/info/1) [Apply](https://amazon.jobs/en/jobs/123) | Seattle, WA |'
    candidate = tables(content,'test')[0]
    row = {'Website':candidate.url,'Job ID':identify(candidate.url)}
    assert add_jobs([candidate],[row],None,None,load(),empty_report()) == 0
    short = job(url='https://go.vansh.nyc/123')
    jr = job(url='https://jobright.ai/jobs/info/1')
    assert unique([jr,short]) == [short]

def test_structured_posting_body():
    markup = '<script type="application/ld+json">{"@type":"JobPosting","description":"Currently enrolled in a PhD program"}</script>'
    assert 'PhD program' in body('https://example.com/job', SimpleNamespace(get=lambda u: response(u,markup)))

@pytest.mark.parametrize('title', ['Research Intern - AI', 'AI Researcher II (Intern)', 'Intern - Microsoft Research'])
@pytest.mark.parametrize('content', [None, '', 'Please enable JavaScript', 'Qualifications: Currently pursuing a PhD program.', "Requirements: enrolled in a Master's degree.", 'Qualifications: MS students currently enrolled.'])
def test_research_requires_undergrad_compatible_fetched_body(title,content):
    assert not research_eligible(title,content)

def test_research_undergrad_body_and_nonresearch():
    assert research_eligible('Research Intern', 'Qualifications: Currently enrolled in a bachelor degree.')
    assert research_eligible('Software Intern', None)

@pytest.mark.parametrize('location,expected', [('Remote in USA',False),('Remote US',False),('US / Remote',False),('Remote Canada',True)])
def test_remote_us_dropped(location,expected):
    assert keep(job(location=location),load()) == expected

@pytest.mark.parametrize('title', ['VLSI CAD Timing Intern, Applied AI', 'ASIC Software Intern','RTL Software Intern','FPGA Software Intern','Silicon Software Intern','Physical Design Software Intern','Verification Engineer Intern (Hardware)','Product Designer Co-op - Software','UX/UI Designer Software Intern'])
def test_hardware_and_design_exclusions(title):
    assert not keep(job(title=title),load())

@pytest.mark.parametrize('status', ['Applied','OA','Interview','Offer','Rejected','Accepted',''])
@pytest.mark.parametrize('values', [{'Deadline Type':'Closed'},{'Flags':['Closed?']}])
def test_write_layer_closure_guard(status,values):
    notion = Notion.__new__(Notion)
    row = {'id':'test','Status':status}
    before = deepcopy(row)
    with pytest.raises(ValueError,match='Wishlist or Preparing'):
        notion.update(row,values)
    with pytest.raises(ValueError,match='Wishlist or Preparing'):
        notion.create(dict(values,Status=status))
    assert row == before

@pytest.mark.parametrize('status', ['Wishlist','Preparing'])
def test_write_layer_allows_protected_statuses(status):
    notion = Notion.__new__(Notion)
    notion.schema = {'Deadline Type':{'type':'select','select':{'options':[{'name':'Closed'}]}}}
    notion.dry_run,notion.proposals = True,[]
    row = {'id':'test','Status':status}
    notion.update(row,{'Deadline Type':'Closed'})
    assert row['Deadline Type']=='Closed'

def test_same_write_status_cannot_bypass_guard():
    notion = Notion.__new__(Notion)
    with pytest.raises(ValueError):
        notion.update({'Status':'Applied'}, {'Status':'Wishlist','Deadline Type':'Closed'})
    with pytest.raises(ValueError):
        notion.update({'Status':'Wishlist'}, {'Status':'Applied','Flags':['Closed?']})

def test_unstated_term_claim_removed_from_fit_note():
    candidate = job(term_unclear=True)
    result = dict(category='SWE',resume_variant='Backend',flags=[],fit_note='Strong backend fit for Summer 2027; available in May 2027.')
    notes = proposed(candidate,result,load())['Notes']
    assert 'Summer' not in notes and '2027' not in notes and 'May' not in notes
    assert '⚠️ term not stated' in notes
    candidate.term_unclear=False
    assert 'Summer 2027' in proposed(candidate,result,load())['Notes']
