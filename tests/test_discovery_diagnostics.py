from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from pipeline.config import load
from pipeline.sources import discover
from pipeline.sources.canadian import parse
from pipeline.filters import filter_jobs

FIXTURE = Path(__file__).parent / 'fixtures' / 'canadian.md'

def test_canadian_parse_and_funnel():
    jobs = parse(FIXTURE.read_text(), 'canadian')
    assert len(jobs) == 10
    assert jobs[3].company == 'Birdseye Security Solutions'
    assert jobs[7].company == 'Shopify'
    assert jobs[5].url == '' and not jobs[5].active
    assert jobs[9].company == 'Intelcom | Dragonfly' and not jobs[9].active
    selected, funnel = filter_jobs(jobs, load(), now=datetime(2026, 11, 21, tzinfo=timezone.utc))
    assert not selected
    assert funnel == {'active':8, 'internship':8, 'title':8, 'term':7, 'term_length':7, 'jobright_term':7, 'degree':7,
        'citizenship':7, 'location':7, 'sponsorship':7, 'us_company':7, 'category':7, 'jobright_data':7, 'freshness':0}
    # Try to disprove a parser/filter problem: the same rows are eligible when fresh.
    selected, _ = filter_jobs(jobs, load(), now=datetime(2026, 11, 18, 12, tzinfo=timezone.utc))
    assert len(selected) == 4
    assert selected[-1].category == 'AI/ML'
    assert len(filter_jobs(jobs, load(), fresh=False)[0]) == 7

def test_discovery_pre_filter_and_error_counts():
    config = load()
    config['sources'] = [{'name':'canadian', 'parser':'canadian', 'url':'https://example.com/readme'}]
    config['watchlist'] = {}
    class Http:
        def get(self, url):
            return SimpleNamespace(headers={}, text=FIXTURE.read_text(), url=url, status_code=200, raise_for_status=lambda: None)
    counts, errors = {}, []
    _, inventory = discover(config, Http(), errors, counts, fresh=False)
    assert counts['pre_filter']['canadian'] == 10
    assert counts['canadian'] == 7
    assert len(inventory) == 10
    assert not errors
    class BrokenHttp:
        def get(self, url):
            raise ValueError('bad feed')
    counts, errors = {}, []
    jobs, _ = discover(config, BrokenHttp(), errors, counts)
    assert not jobs and counts['pre_filter']['canadian'] == 0
    assert errors == ['canadian: ValueError: bad feed']

def test_empty_funnel():
    selected, funnel = filter_jobs([], load())
    assert not selected and all(n == 0 for n in funnel.values())
