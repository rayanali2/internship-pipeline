from pathlib import Path
from types import SimpleNamespace
import pytest
import requests
from pipeline.http import PoliteSession, pace, _LAST
from pipeline.models import Job
from pipeline.healthcheck import check_deadline
from pipeline.sources.jobright import direct_link, resolve

PAGE = 'https://jobright.ai/jobs/info/abc123'
HTML = (Path(__file__).parent / 'fixtures' / 'jobright.html').read_text()

def response(url, text=HTML, status=200, headers=None):
    return SimpleNamespace(url=url, text=text, status_code=status, headers=headers or {}, raise_for_status=lambda: None)

@pytest.mark.parametrize('mode', ['github_only', 'pages_ok'])
@pytest.mark.parametrize('url', ['https://jobright.ai/swan/jobs', 'https://jobright.ai/api/jobs', 'https://jobright.ai/jobs/info', 'https://api.jobright.ai/jobs/info/a', 'https://www.jobright.ai/jobs/info/a', 'https://jobright.ai/jobs/info/a/../../swan', 'https://jobright.ai/jobs/info/%2e%2e', 'https://jobright.ai/jobs/info/a%2fswan', 'https://jobright.ai:8443/jobs/info/a', 'https://user:pass@jobright.ai/jobs/info/a', 'http://jobright.ai/jobs/info/a'])
def test_non_public_routes_always_blocked(mode, url):
    with pytest.raises(ValueError):
        PoliteSession(mode).get(url)

@pytest.mark.parametrize('method,kwargs', [('POST',{}), ('HEAD',{}), ('GET',{'headers':{'Authorization':'Bearer test'}}), ('GET',{'cookies':{'session':'test'}}), ('GET',{'auth':('a','b')}), ('GET',{'json':{}}), ('GET',{'params':{'private':'true'}})])
def test_pages_ok_is_plain_get_only(method, kwargs):
    with pytest.raises(ValueError):
        PoliteSession('pages_ok').request(method, PAGE, **kwargs)

def test_modes_cache_and_no_ambient_auth(monkeypatch):
    calls, intervals = [], []
    def request(session, method, url, **kwargs):
        calls.append(url)
        assert method == 'GET'
        assert not session.trust_env and session.auth is None and not session.cookies
        assert kwargs['headers']['User-Agent'].startswith('InternshipPipeline/')
        assert not kwargs['allow_redirects']
        return response(url)
    monkeypatch.setattr(requests.sessions.Session, 'request', request)
    monkeypatch.setattr('pipeline.http.pace', lambda host, interval=1.05: intervals.append((host, interval)))
    default = PoliteSession()
    assert resolve(PAGE, default) is None
    with pytest.raises(ValueError):
        default.get(PAGE)
    assert not calls
    allowed = PoliteSession('pages_ok')
    assert resolve(PAGE, allowed) == 'https://boards.greenhouse.io/example/jobs/123'
    assert allowed.get(PAGE).text == HTML
    assert calls == [PAGE]
    assert intervals == [('jobright.ai', 5.05)]
    allowed.jobright_mode = 'github_only'
    with pytest.raises(ValueError):
        allowed.get(PAGE)

def test_five_second_pacing(monkeypatch):
    clock = [100.0]
    sleeps = []
    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
    monkeypatch.setattr('pipeline.http.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('pipeline.http.time.sleep', sleep)
    monkeypatch.setitem(_LAST, 'jobright.ai', 0)
    pace('jobright.ai', 5.05)
    pace('jobright.ai', 5.05)
    assert sleeps[1] == pytest.approx(5.05)

def test_redirect_to_private_route_blocked(monkeypatch):
    calls = []
    def request(session, method, url, **kwargs):
        calls.append(url)
        return response(url, status=302, headers={'Location':'/swan/jobs'})
    monkeypatch.setattr(requests.sessions.Session, 'request', request)
    monkeypatch.setattr('pipeline.http.pace', lambda *args: None)
    with pytest.raises(ValueError):
        PoliteSession('pages_ok').get(PAGE)
    assert calls == [PAGE]

def test_json_link_and_empty_page():
    assert direct_link('<script type="application/json">{"props":{"applyUrl":"https://jobs.lever.co/example/123?ref=jr"}}</script>', PAGE) == 'https://jobs.lever.co/example/123'
    assert direct_link('<a href="/swan/jobs">Apply</a>', PAGE) is None
    assert direct_link('<script type="application/json">broken</script>', PAGE) is None
    assert direct_link('', PAGE) is None

def test_deadline_only_opt_in(monkeypatch):
    calls = []
    def request(session, method, url, **kwargs):
        calls.append(url)
        return response(url)
    monkeypatch.setattr(requests.sessions.Session, 'request', request)
    monkeypatch.setattr('pipeline.http.pace', lambda *args: None)
    job = Job('A', 'Software Intern', 'Canada', PAGE, 'jobright_swe')
    assert check_deadline(job, PoliteSession())[0] == {'Deadline Type':'Not checked'}
    assert not calls
    values, _ = check_deadline(job, PoliteSession('pages_ok'))
    assert values['Application Deadline'] == '2026-11-30'
    assert values['Deadline Type'] == 'Fixed date'
    assert calls == [PAGE]

def test_page_failure_is_not_checked(monkeypatch):
    def request(*args, **kwargs):
        raise requests.Timeout('page timed out')
    monkeypatch.setattr(requests.sessions.Session, 'request', request)
    monkeypatch.setattr('pipeline.http.pace', lambda *args: None)
    values, skip = check_deadline(Job('A','Software Intern','Canada',PAGE,'jobright_swe'), PoliteSession('pages_ok'))
    assert values == {'Deadline Type':'Not checked'} and not skip
