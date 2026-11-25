import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline import clock
from pipeline.config import load
from pipeline.dedup import aggregator, canonical_requisition, direct_apply_url, identify, match_existing, same_title, unique
from pipeline.models import Job
from pipeline.run import add_jobs, empty_report


def job(url, **kwargs):
    values = dict(company='Example', title='Software Engineer Intern', location='NYC',
                  url=url, source='test', posted=clock.now(), job_id=identify(url))
    values.update(kwargs)
    return Job(**values)


def row(item):
    return {'Company Name':item.company, 'Position':item.title, 'Location':item.location,
            'Website':item.url, 'Job ID':item.job_id}


def oscar_jobs():
    fixture = json.loads((Path(__file__).parent / 'fixtures/oscar-proposals.json').read_text())
    return [job(item['Website'], company=item['Company Name'], title=item['Position'],
                location=item['Location'], job_id=item['Job ID']) for item in fixture['proposals']]


def test_exact_oscar_proposals_share_requisition_despite_url_title_and_location_variants():
    first, second = oscar_jobs()
    assert canonical_requisition(first.url) == canonical_requisition(second.url) == ('greenhouse', '8407472')
    assert unique([first, second]) == [first]
    assert match_existing(second, [row(first)]) == [row(first)]
    assert match_existing(first, [row(second)]) == [row(second)]
    assert identify(first.url).startswith('url:')


def test_oscar_proposals_create_only_one_row(monkeypatch):
    creates = []
    def create(values):
        creates.append(values)
        return dict(values, id='dry-oscar')
    monkeypatch.setattr('pipeline.run.postings.body', lambda *args: None)
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline', lambda *args: ({}, False))
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [None] * len(batch))
    report = empty_report()
    assert add_jobs(oscar_jobs(), [], SimpleNamespace(create=create), None, load(), report) == 1
    assert len(creates) == 1 and report['new_ids'] == ['dry-oscar'] and not report['errors']


@pytest.mark.parametrize('left,right,expected', [
    ('https://careers.example.com/jobs?gh_jid=123', 'https://job-boards.greenhouse.io/example/jobs/123?gh_src=abc', ('greenhouse','123')),
    ('https://boards.greenhouse.io/embed/job_app?for=example&token=123', 'https://boards.eu.greenhouse.io/example/jobs/123', ('greenhouse','123')),
    ('https://jobs.ashbyhq.com/example/abc-123', 'https://jobs.ashbyhq.com/example/abc-123/application?embed=true', ('ashby','abc-123')),
    ('https://jobs.lever.co/example/abc-123', 'https://jobs.eu.lever.co/example/abc-123/apply?lever-source=feed', ('lever','abc-123')),
    ('https://acme.wd1.myworkdayjobs.com/Careers/job/NY/Intern_JR123', 'https://acme.wd1.myworkdayjobs.com/en-US/Students/job/Remote/Engineer_JR123?source=feed', ('workday','JR123')),
    ('https://zapply.jobs/l/d/workday-acme-careers-REQ123', 'https://acme.wd3.myworkdayjobs.com/Careers/job/NY/Intern_REQ123', ('workday','REQ123')),
    ('https://acme.wd3.myworkdayjobs.com/Careers/job/NY/Intern_R123', 'https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers/job/NY/Intern_R123', ('workday','R123')),
    ('https://acme.wd3.myworkdayjobs.com/Careers/job/JR123', 'https://acme.wd3.myworkdayjobs.com/Careers/job/NY/Intern_JR123', ('workday','JR123')),
    ('https://zapply.jobs/l/d/workday-asml-asmlext1-J-00355346', 'https://asml.wd3.myworkdayjobs.com/Students/job/San-Jose/AI_J-00355346', ('workday','J-00355346')),
])
def test_provider_requisitions_across_url_variants(left, right, expected):
    assert canonical_requisition(left) == canonical_requisition(right) == expected
    first, second = job(left), job(right, title='Software Engineering Intern', location='New York, NY')
    assert unique([first, second]) == [second if aggregator(left) else first]
    assert match_existing(second, [row(first)]) == [row(first)]
    stored = {'Company Name':'Example', 'Position':'Alternate public title',
              'Website':'https://careers.example.com/legacy', 'Job ID':':'.join((expected[0], 'example', expected[1]))}
    assert match_existing(second, [stored]) == [stored]


@pytest.mark.parametrize('left,right', [
    ('https://example.com/job?gh_jid=123', 'https://example.com/job?gh_jid=124'),
    ('https://jobs.ashbyhq.com/example/abc-123', 'https://jobs.ashbyhq.com/example/abc-124'),
    ('https://jobs.lever.co/example/abc-123', 'https://jobs.lever.co/example/abc-124'),
    ('https://acme.wd1.myworkdayjobs.com/Careers/job/NY/Intern_JR123', 'https://acme.wd1.myworkdayjobs.com/Careers/job/NY/Intern_JR124'),
    ('https://example.com/job?gh_jid=123', 'https://jobs.ashbyhq.com/example/123'),
])
def test_distinct_known_requisitions_are_not_merged_by_near_titles(left, right):
    first, second = job(left), job(right, title='Software Engineering Intern')
    assert unique([first, second]) == [first, second]
    assert match_existing(second, [row(first)]) == []
    assert direct_apply_url('Example', first.title, [first, second]) is None


def test_canonical_matching_stays_company_scoped():
    first, second = oscar_jobs()
    second.company = 'Other Company'
    assert unique([first, second]) == [first, second]
    assert match_existing(second, [row(first)]) == []


def test_distinct_stored_requisitions_are_not_merged_by_shared_careers_url():
    first = job('https://careers.example.com/jobs', job_id='greenhouse:example:123')
    second = job(first.url, job_id='greenhouse:example:124')
    assert unique([first, second]) == [first, second]
    assert match_existing(second, [row(first)]) == []


def test_near_title_fallback_without_ids_and_specializations_stay_distinct():
    first = job('https://example.com/one')
    second = job('https://example.com/two', title='Software Engineering Internship')
    assert same_title(first.title, second.title)
    assert unique([first, second]) == [first]
    assert match_existing(second, [row(first)]) == [row(first)]
    assert not same_title(first.title, 'Data Engineering Intern')
    assert direct_apply_url('Example', first.title, [first, second]) is None


def test_same_requisition_url_variants_are_not_ambiguous_direct_links():
    first, second = oscar_jobs()
    assert direct_apply_url(first.company, second.title, [first, second]) == first.url


@pytest.mark.parametrize('job_id,expected', [
    ('greenhouse:example:123', ('greenhouse','123')),
    ('ashby:example:abc-123', ('ashby','abc-123')),
    ('lever:example:abc-123', ('lever','abc-123')),
    ('workday:example:JR123', ('workday','JR123')),
    ('url:https://example.com/role?gh_jid=123', ('greenhouse','123')),
])
def test_stored_job_ids_remain_matchable(job_id, expected):
    assert canonical_requisition('', job_id) == expected


@pytest.mark.parametrize('url', ['', 'https://example.com/', 'https://example.com/jobs/123',
    'https://example.com/?gh_jid=bad', 'https://example.com/?gh_jid=123&gh_jid=124',
    'https:///jobs?gh_jid=123', 'ftp://example.com/?gh_jid=123',
    'https://notgreenhouse.io.example/company/jobs/123', 'http://[invalid'])
def test_unknown_empty_or_malformed_requisitions_are_not_invented(url):
    assert canonical_requisition(url) is None


def test_empty_collections_and_unknown_stored_id():
    assert unique([]) == []
    assert match_existing(job('https://example.com/jobs/one'), []) == []
    assert canonical_requisition('', 'url:') is None
    assert canonical_requisition('', 'other:example:123') is None
