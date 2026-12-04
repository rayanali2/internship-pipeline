from datetime import datetime
from importlib import import_module
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from pipeline import classify, clock, digest, once
from pipeline.config import load
from pipeline.filters import keep, rejection_reason, term_status
from pipeline.models import Job
from pipeline.run import add_jobs, empty_report, proposed
from pipeline.sources import discover

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/freeze-part2.json').read_text())
NOW = datetime.fromisoformat(FIXTURE['captured_at'])

def job(**kwargs):
    return Job(**dict(dict(company='Example', title='Software Engineering Intern', location='Seattle, WA',
                          url='https://employer.example/jobs/1', source='test', posted=clock.now()), **kwargs))

@pytest.mark.parametrize('company', load()['filters']['us_blocked_companies'] + [
    'BAE Systems, Inc.', 'Booz Allen Hamilton', 'Raytheon Technologies', 'RTX Corporation',
    'Lockheed Martin', 'Northrop Grumman', 'Draper Laboratory', 'The Aerospace Corporation'])
def test_defense_blocklist(company):
    assert rejection_reason(job(company=company), load()) == 'us_company'

def test_boeing_defense_not_all_commercial_and_company_boundaries():
    assert rejection_reason(job(company='Boeing', body='Defense and space systems'), load()) == 'us_company'
    assert keep(job(company='Boeing', body='Commercial aircraft software'), load())
    assert keep(job(company='BAER Software'), load())
    assert keep(job(company='Tiny Unknown LLC'), load())
    assert not keep(job(body='US citizenship required'), load())
    assert not keep(job(body='no sponsorship'), load())

@pytest.mark.parametrize('value,expected', [("Winter'27 Co-Op",False), ('Winter’27',False),
    ('2027 Internship, Spring - Data Science',False), ('2027 Summer Software Engineer Intern',True),
    ("Summer'27",True), ('Summer 2027 or Fall 2027',True)])
def test_abbreviated_and_reversed_explicit_terms(value, expected):
    assert term_status(value) is expected

def test_clearance_obtain_requirement_from_live_qinetiq_posting():
    item = job(company='QinetiQ', body='Must be able to obtain a DoD security clearance.')
    assert rejection_reason(item, load()) == 'citizenship'

@pytest.mark.parametrize('source', ['jobright_swe', 'jobright_pm', 'jobright_data', 'test'])
@pytest.mark.parametrize('term,expected', [('', True), ('Summer 2027', True), ('Winter 2027', False), ('Summer 2026', False)])
def test_unstated_jobright_term_is_source_independent(source, term, expected):
    item = job(source=source, term=term, title='AI Software Engineering Intern')
    assert keep(item, load()) is expected
    if not term:
        assert '⚠️ term not stated' in proposed(item, None, load())['Notes']

@pytest.mark.parametrize('category,title,resume', [
    ('SWE','Software Engineer Intern','Backend'), ('AI/ML','AI Engineer Intern','AI_ML'),
    ('Data','Data Engineer Intern','AI_ML'), ('PM','Product Manager Intern','Product_Engineering'),
    ('iOS/Mobile','iOS Engineer Intern','Custom')])
def test_rule_based_values(category, title, resume):
    result = classify.rule_based(job(title=title))
    assert result['category'] == category and result['resume_variant'] == resume
    assert result['fit_note'] == 'auto-classified' and result['established'] is None
    assert 'J-1 needed' in result['flags']
    classify.Classification.model_validate(result)

@pytest.mark.parametrize('failure', ['full', 'all', 'none'])
def test_split_retry_is_once_ordered_and_logs_underlying_error(monkeypatch, caplog, failure):
    calls = []
    batch = [job(company=str(i)) for i in range(5)]
    def once(items):
        calls.append(len(items))
        if failure == 'all' or failure == 'full' and len(items) == 5:
            raise RuntimeError('upstream response detail')
        return [dict(classify.rule_based(item), fit_note=item.company) for item in items]
    monkeypatch.setattr(classify, 'classify_once', once)
    results = classify.classify(batch)
    assert calls == ([5] if failure == 'none' else [5, 2, 3])
    assert [r['fit_note'] for r in results] == (['auto-classified'] * 5 if failure == 'all' else list(map(str, range(5))))
    assert ('upstream response detail' in caplog.text) is (failure != 'none')
    assert classify.classify([]) == []

def test_singleton_retry_and_strict_established(monkeypatch):
    calls = []
    def once(items):
        calls.append(len(items))
        raise ValueError('invalid response')
    monkeypatch.setattr(classify, 'classify_once', once)
    assert classify.classify([job()])[0]['fit_note'] == 'auto-classified'
    assert calls == [1, 1]
    schema = classify.Classification.model_json_schema()
    assert 'established' in schema['required']
    with pytest.raises(ValidationError):
        classify.Classification.model_validate(dict(classify.rule_based(job()), established='false'))

def test_error_text_redacts_configured_keys(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'fake-provider-key')
    assert classify.error_text(ValueError('bad fake-provider-key response')) == 'ValueError: bad [REDACTED] response'

def prepare_adds(monkeypatch, result):
    monkeypatch.setattr('pipeline.run.postings.body', lambda *a: '')
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline', lambda *a: ({}, False))
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [result(item) for item in batch])
    created = []
    notion = SimpleNamespace(create=lambda values: created.append(values) or dict(values, id=str(len(created))))
    return notion, created

@pytest.mark.parametrize('location,established,expected', [('Seattle, WA',False,0), ('Toronto',False,1),
    ('Seattle, WA',True,1), ('Seattle, WA',None,1), ('Seattle, WA','missing',1), ('Seattle, WA','failed',1)])
def test_only_explicit_false_drops_us_classification(monkeypatch, location, established, expected):
    def result(item):
        values = classify.rule_based(item)
        if established == 'failed':
            return None
        if established == 'missing':
            values.pop('established')
        else:
            values['established'] = established
        return values
    notion, created = prepare_adds(monkeypatch, result)
    report = empty_report()
    assert add_jobs([job(location=location)], [], notion, None, load(), report) == expected
    if not expected:
        assert report['classification_skips'][0]['established'] is False
    assert all('unclassified' not in row['Notes'] for row in created)

@pytest.mark.parametrize('size,cap,expected', [(45,40,40), (45,7,7), (0,40,0)])
def test_configurable_max_new_above_25(monkeypatch, size, cap, expected):
    config = load()
    assert config['max_new'] == 50
    config['max_new'] = cap
    notion, created = prepare_adds(monkeypatch, classify.rule_based)
    items = [job(company=f'Company{i}', url=f'https://employer.example/jobs/{i}') for i in range(size)]
    report = empty_report()
    assert add_jobs(items, [], notion, None, config, report) == expected
    assert len(report['deferred_by_cap']) == max(0, size - cap)
    assert len(created) == expected

@pytest.mark.parametrize('case', FIXTURE['cases'], ids=lambda case: case['label'])
def test_real_feed_replay(case):
    jobs = import_module('pipeline.sources.' + case['parser']).parse(case['header'] + '\n' + case['line'], case['source'], now=NOW)
    assert len(jobs) == 1
    assert keep(jobs[0], load(), fresh=False, now=NOW) is case['keep']
    if case['keep']:
        assert keep(jobs[0], load(), now=NOW) is case['fresh']

def test_source_counts_include_zero_failures_and_escape_names(monkeypatch):
    config = load()
    config['sources'] = [dict(name=name, parser='test', url='https://example.com/' + name) for name in ['good', 'empty', '<broken>']]
    config['watchlist'] = {'greenhouse':['zero']}
    def parse(payload, source):
        return [job(), job(company='Old', posted=clock.now().replace(year=2025)), job(title='Mechanical Engineering Intern')] if source == 'good' else []
    monkeypatch.setattr('pipeline.sources.import_module', lambda *a: SimpleNamespace(parse=parse, URL='https://example.com/{}'))
    def get(url):
        if 'broken' in url:
            raise ValueError('source failed')
        return SimpleNamespace(status_code=200, url=url, headers={}, text='', json=lambda:[], raise_for_status=lambda:None)
    errors, counts = [], {}
    discover(config, SimpleNamespace(get=get), errors, counts)
    assert counts['source_counts'] == {'good':{'kept':1,'fresh48h':2}, 'empty':{'kept':0,'fresh48h':0},
                                     '<broken>':{'kept':0,'fresh48h':0}, 'greenhouse:zero':{'kept':0,'fresh48h':0}}
    assert any('source failed' in error for error in errors)
    _, html = digest.render([], {'counts':counts})
    assert 'good 1/2' in html and 'empty 0/0' in html and 'greenhouse:zero 0/0' in html
    assert '&lt;broken&gt; 0/0' in html and '<broken>' not in html
    assert digest.render([], {})

@pytest.mark.parametrize('pipeline,digest_sent', [(True,True), (False,False)])
def test_read_only_live_guard_diagnostics(monkeypatch, tmp_path, pipeline, digest_sent):
    monkeypatch.setattr(once, 'pipeline_report_today', lambda *a: {'dry_run':False} if pipeline else None)
    monkeypatch.setattr(once, 'Gmail', lambda: SimpleNamespace(digest_sent_today=lambda: digest_sent))
    assert once.guard_status('owner/repo', tmp_path) == {'pipeline':{'would_skip':pipeline}, 'digest':{'would_skip':digest_sent}}

def test_guard_diagnostics_never_block_dry_run_on_lookup_error(monkeypatch, tmp_path):
    def fail(*args):
        raise ValueError('read unavailable')
    monkeypatch.setattr(once, 'pipeline_report_today', fail)
    monkeypatch.setattr(once, 'Gmail', fail)
    assert once.guard_status('owner/repo', tmp_path) == {
        'pipeline':{'unverified':'ValueError: read unavailable'}, 'digest':{'unverified':'ValueError: read unavailable'}}
    workflow = (Path(__file__).parents[1] / '.github/workflows/pipeline.yml').read_text()
    assert 'if: ${{ inputs.dry_run == true }}' in workflow and 'run: python -m pipeline.once' in workflow
