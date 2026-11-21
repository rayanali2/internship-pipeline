from datetime import datetime, timezone
from pathlib import Path
import json
import pytest
from pipeline.sources import simplify, canadian, vanshb03, speedyapply, zapply, jobright, greenhouse, ashby, lever

FIX = Path(__file__).parent / 'fixtures'
NOW = datetime(2026, 11, 21, tzinfo=timezone.utc)

@pytest.mark.parametrize('module', [canadian, vanshb03, speedyapply, zapply, jobright])
def test_markdown_formats(module):
    jobs = module.parse((FIX / 'feeds.md').read_text(), now=NOW)
    assert len(jobs) == 6
    assert jobs[0].company == 'Jabil'
    assert jobs[1].company == 'Jabil'
    assert jobs[1].url == 'https://employer.example/jobs/2'
    assert jobs[2].url == 'https://angelhost.bamboohr.com/careers/123'
    assert jobs[3].posted.date().isoformat() == '2026-11-20'
    assert jobs[5].company == 'ByteDance'
    assert 'jobright.ai/jobs/info/' in jobs[5].url

def test_simplify_html():
    jobs = simplify.parse((FIX / 'simplify.html').read_text(), now=NOW)
    assert len(jobs) == 2
    assert jobs[0].url.startswith('https://recruiting.ultipro.ca/')
    assert jobs[1].company == 'Pason Systems'
    assert not jobs[1].active
    assert (NOW - jobs[1].posted).days == 30

def test_simplify_json():
    jobs = simplify.parse(json.loads((FIX / 'simplify.json').read_text()))
    assert len(jobs) == 2
    assert not any(j.active for j in jobs)
    assert jobs[0].term == 'Summer 2026 Fall 2026'
    assert not simplify.parse([{'company_name':'A','title':'ML Intern','url':'https://example.com','active':True,'degrees':["Master's",'PhD']}])[0].active

@pytest.mark.parametrize('module,board', [(greenhouse, 'lyft'), (ashby, 'cohere'), (lever, 'palantir')])
def test_ats(module, board):
    payload = json.loads((FIX / 'ats.json').read_text())[module.__name__.split('.')[-1]]
    job = module.parse(payload, board)[0]
    assert job.posted is not None
    assert job.job_id.startswith(module.__name__.split('.')[-1] + ':' + board + ':')
    assert '<p>' not in job.body
    assert job.url.startswith('https://')

@pytest.mark.parametrize('module', [canadian, vanshb03, speedyapply, zapply, jobright, simplify])
def test_empty_tables(module):
    assert module.parse('format changed, no table') == []

def test_bad_ats_payload():
    with pytest.raises(KeyError):
        greenhouse.parse({}, 'lyft')
