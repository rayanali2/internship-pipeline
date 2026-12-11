from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest
import requests
import yaml

from pipeline.config import load
from pipeline.dedup import direct_apply_url, identify, prefer_direct_links
from pipeline.digest import render
from pipeline.healthcheck import run as health_run
from pipeline.http import BROWSER_USER_AGENT, USER_AGENT, PoliteSession, hop_detail
from pipeline.models import Job
from pipeline.reports import report_today, retrieve, started_today
from pipeline.run import add_jobs, backfill, empty_report, execute
from pipeline.sources import discover

WORKDAY = 'https://acme.wd5.myworkdayjobs.com/Careers/job/Toronto/Intern_JR123'
CXS = 'https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers/job/Toronto/Intern_JR123'
NOW = datetime(2026, 11, 22, 2, tzinfo=timezone.utc)

def response(url, status=200, body='{}', location=None):
    result = requests.Response()
    result.url, result.status_code, result._content = url, status, body.encode()
    if location:
        result.headers['Location'] = location
    return result

def health_row(website=WORKDAY):
    return {'id':'row', 'Company Name':'Acme', 'Position':'Software Intern', 'Status':'Wishlist',
            'Website':website, 'Apply Lane':'Auto', 'Flags':[]}

def fake_http(monkeypatch, responses):
    calls, pacing = [], []
    client = PoliteSession()
    monkeypatch.setattr('pipeline.http.pace', lambda host, *args:pacing.append(host))
    def request(method, url, **kwargs):
        calls.append((url, kwargs.get('headers', {})))
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(client.session, 'request', request)
    return client, calls, pacing

def test_browser_headers_are_workday_endpoint_only_and_every_hop_is_paced(monkeypatch):
    landing = 'https://acme.wd5.myworkdayjobs.com/maintenance-page'
    client, calls, pacing = fake_http(monkeypatch, [response(CXS, 302, location=landing), response(landing, 503)])
    final = client.get(CXS)
    assert calls[0][1] == {'Accept':'application/json', 'User-Agent':BROWSER_USER_AGENT}
    assert not calls[1][1] and client.session.headers['User-Agent'] == USER_AGENT
    assert pacing == ['acme.wd5.myworkdayjobs.com'] * 2
    assert 'HTTP 302, Location=' + landing in hop_detail(final)
    assert 'HTTP 503, Location=(none)' in hop_detail(final)

@pytest.mark.parametrize('url', ['https://example.com/wday/cxs/acme/Careers/job/1', WORKDAY])
def test_browser_headers_not_used_for_other_hosts_or_workday_html(monkeypatch, url):
    client, calls, _ = fake_http(monkeypatch, [response(url)])
    client.get(url)
    assert calls == [(url, {})] and client.session.headers['User-Agent'] == USER_AGENT

@pytest.mark.parametrize('failure', [response(CXS, 404), response(CXS, 503), response(CXS, 200, '<html>error</html>'),
                                   response(CXS, 200, '{}'), requests.Timeout('timed out')])
def test_workday_failures_are_unknown_unchanged_and_aggregated(monkeypatch, failure):
    client, _, _ = fake_http(monkeypatch, [failure])
    row = health_row()
    before, report = deepcopy(row), empty_report()
    notion = SimpleNamespace(update=lambda *args:pytest.fail('Unknown row was modified'))
    assert health_run([row], notion, client, [], report['errors'], report) == 0
    assert row == before and report['errors'] == []
    assert report['counts']['workday_checks_skipped'] == 1
    assert len(report['health_diagnostics']) == 1
    assert 'HTTP' in report['health_diagnostics'][0]['detail']
    _, html = render([row], report)
    assert 'Workday checks skipped: 1' in html and 'Run errors' not in html

def test_workday_redirect_failure_preserves_each_hop_in_diagnostics(monkeypatch):
    landing = 'https://acme.wd5.myworkdayjobs.com/maintenance-page'
    client, _, _ = fake_http(monkeypatch, [response(CXS, 302, location=landing), response(landing, 200, 'Maintenance')])
    report = empty_report()
    health_run([health_row()], SimpleNamespace(), client, [], report['errors'], report)
    detail = report['health_diagnostics'][0]['detail']
    assert 'HTTP 302, Location=' + landing in detail and 'HTTP 200, Location=(none)' in detail

@pytest.mark.parametrize('body,closed', [('{"jobPostingInfo":{"jobDescription":"Open"}}', False),
                                      ('{"postingAvailable":false}', True)])
def test_successful_workday_results_still_update_or_close(body, closed):
    row, updates, report = health_row(), [], empty_report()
    notion = SimpleNamespace(update=lambda row, values:updates.append(values))
    http = SimpleNamespace(get=lambda url:response(url, body=body))
    assert health_run([row], notion, http, [], report['errors'], report) == 1
    assert (updates[0].get('Deadline Type') == 'Closed') is closed
    assert ('Apply Lane' in updates[0]) is closed
    assert not report['errors'] and report['counts']['workday_checks_skipped'] == 0

def test_403_rows_unchanged_with_one_summary_and_no_per_row_errors():
    rows = [health_row('https://example.com/job/1'), health_row('https://example.com/job/2')]
    before, report = deepcopy(rows), empty_report()
    http = SimpleNamespace(get=lambda url:response(url, 403))
    assert health_run(rows, SimpleNamespace(), http, [], report['errors'], report) == 0
    assert rows == before and report['errors'] == []
    assert report['counts']['forbidden_checks_skipped'] == 2
    _, html = render(rows, report)
    assert html.count('403 checks skipped: 2') == 1 and 'Run errors' not in html

def test_empty_health_has_zero_skip_counts():
    report = empty_report()
    assert health_run([], None, None, [], report['errors'], report) == 0
    assert report['counts'] == {'workday_checks_skipped':0, 'forbidden_checks_skipped':0}

@pytest.mark.parametrize('started,expected', [('2026-11-21T23:00:00Z', True), ('2026-11-22T01:00:00Z', True),
                                           ('2026-11-21T04:59:59Z', False), ('2026-11-22T05:00:00Z', False),
                                           ('bad', False), (None, False), ('2026-11-21T12:00:00', False)])
def test_toronto_calendar_day_not_utc(started, expected):
    assert started_today(started, NOW) is expected

@pytest.mark.parametrize('runs', [[], [{'databaseId':1, 'status':'completed', 'startedAt':'2026-11-20T12:00:00Z'}],
                                [{'databaseId':1, 'status':'in_progress', 'startedAt':'2026-11-21T12:00:00Z'}]])
def test_missing_stale_or_incomplete_run_never_downloads_artifact(tmp_path, runs):
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=json.dumps(runs))
    report = retrieve('rayanali2/internship-pipeline', tmp_path / 'report.json', NOW, runner)
    assert len(calls) == 1 and report['pipeline_incomplete']
    _, html = render([], report)
    assert 'Today&#x27;s pipeline run didn&#x27;t complete' in html
    assert 'https://github.com/rayanali2/internship-pipeline/actions' in html

def test_today_dry_run_artifact_is_downloaded_and_labeled(tmp_path):
    def runner(command, **kwargs):
        if 'list' in command:
            return SimpleNamespace(stdout=json.dumps([{'databaseId':1, 'status':'completed', 'startedAt':'2026-11-22T01:00:00Z', 'url':'https://github.com/rayanali2/internship-pipeline/actions/runs/1'}]))
        directory = Path(command[command.index('--dir') + 1])
        (directory / 'run-report.json').write_text(json.dumps({'dry_run':True, 'counts':{}, 'errors':[]}))
        return SimpleNamespace(stdout='')
    report = retrieve('rayanali2/internship-pipeline', tmp_path / 'report.json', NOW, runner)
    assert report['dry_run'] and not report['pipeline_incomplete'] and report_today(report, NOW)
    assert not report_today(report, NOW + timedelta(days=1))
    _, html = render([], report)
    assert 'Dry-run report' in html and 'no Notion writes' in html

@pytest.mark.parametrize('failure', ['api', 'download', 'invalid-report'])
def test_report_retrieval_errors_show_incomplete_warning(tmp_path, failure):
    def runner(command, **kwargs):
        if failure == 'api' or ('download' in command and failure == 'download'):
            raise subprocess.CalledProcessError(1, command)
        if 'list' in command:
            return SimpleNamespace(stdout=json.dumps([{'databaseId':1, 'status':'completed', 'startedAt':'2026-11-21T12:00:00Z', 'url':'https://example.com'}]))
        (Path(command[-1]) / 'run-report.json').write_text('[]')
        return SimpleNamespace(stdout='')
    report = retrieve('rayanali2/internship-pipeline', tmp_path / 'report.json', NOW, runner)
    assert report['pipeline_incomplete'] and report['counts'] == {}

def test_pipeline_dry_run_writes_marked_report_without_writes(monkeypatch, tmp_path):
    client = SimpleNamespace(rows=lambda:[], proposals=[], print_proposals=lambda:None)
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:client)
    monkeypatch.setattr('pipeline.run.gmail.Gmail', lambda:None)
    monkeypatch.setattr('pipeline.run.discover', lambda *args:([], []))
    target = tmp_path / 'run-report.json'
    report = execute('run', dry_run=True, report_path=str(target))
    assert json.loads(target.read_text()) == report and report['dry_run'] is True
    assert report['proposals'] == []

def test_workflows_upload_dry_reports_and_retrieve_date_checked_reports():
    root = Path(__file__).resolve().parents[1]
    digest = yaml.safe_load((root / '.github/workflows/digest.yml').read_text())
    steps = digest['jobs']['digest']['steps']
    assert any('python -m pipeline.reports' in step.get('run', '') for step in steps)
    # Artifacts are public on a public repo: the digest HTML is not uploaded and the report is encrypted.
    assert not any(step.get('with', {}).get('name') == 'digest-html' for step in steps)
    pipeline = yaml.safe_load((root / '.github/workflows/pipeline.yml').read_text())
    upload = next(step for step in pipeline['jobs']['pipeline']['steps'] if step.get('with', {}).get('name') == 'pipeline-report')
    assert upload['if'] == 'always()' and upload['with']['path'] == 'artifacts/run-report.json.enc'
    assert any('pipeline.reports --encrypt artifacts/run-report.json' in step.get('run', '') for step in pipeline['jobs']['pipeline']['steps'])
    assert pipeline['jobs']['pipeline']['timeout-minutes'] <= 35

def job(url, **values):
    return Job(**dict({'company':'Amazon', 'title':'Data Center Infrastructure Engineer Intern', 'location':'California',
                      'url':url, 'source':'test', 'body':'Summer 2027', 'posted':datetime.now(timezone.utc)}, **values))

DIRECT = 'https://amazon.jobs/en/jobs/123/data-center-infrastructure-engineer-intern'
JOBRIGHT = 'https://jobright.ai/jobs/info/123'

def test_direct_source_link_preferred_across_locations_without_http():
    jr = job(JOBRIGHT)
    direct = job(DIRECT, location='Texas')
    prefer_direct_links([jr, direct])
    assert jr.url == DIRECT and jr.job_id == identify(DIRECT)

@pytest.mark.parametrize('inventory', [[], [job(DIRECT, company='Other')], [job(DIRECT, title='Different Intern')],
                                    [job(DIRECT, active=False)], [job('https://amazon.jobs')],
                                    [job(DIRECT), job(DIRECT + '-other')]])
def test_absent_inactive_homepage_or_ambiguous_direct_links_not_guessed(inventory):
    assert direct_apply_url('Amazon', 'Data Center Infrastructure Engineer Intern', inventory) is None

@pytest.mark.parametrize('status,expected', [('Wishlist', 1), ('Preparing', 1), ('Applied', 0), ('Rejected', 0)])
def test_existing_jobright_website_and_id_backfilled_only_before_application(status, expected):
    row = {'id':'amazon', 'Company Name':'Amazon', 'Position':'Data Center Infrastructure Engineer Intern',
           'Status':status, 'Website':JOBRIGHT, 'Job ID':identify(JOBRIGHT)}
    updates = []
    notion = SimpleNamespace(update=lambda row, values:updates.append(values))
    errors = []
    assert backfill([row], [job(DIRECT)], notion, errors) == expected
    assert not errors
    assert updates == ([{'Website':DIRECT, 'Job ID':identify(DIRECT)}] if expected else [])

def test_new_jobright_candidate_uses_direct_url_for_body_id_and_website(monkeypatch):
    jr, direct, fetched, created = job(JOBRIGHT), job(DIRECT), [], []
    monkeypatch.setattr('pipeline.run.postings.body', lambda url, http:fetched.append(url) or 'Summer 2027')
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline', lambda *args:({}, False))
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch:[None] * len(batch))
    notion = SimpleNamespace(create=lambda values:created.append(values) or dict(values, id='new'))
    assert add_jobs([jr, direct], [], notion, None, load(), empty_report()) == 1
    assert fetched == [DIRECT] and created[0]['Website'] == DIRECT and created[0]['Job ID'] == identify(DIRECT)

def test_stale_source_direct_link_can_improve_fresh_jobright_candidate(monkeypatch):
    jr, direct = job(JOBRIGHT), job(DIRECT, posted=datetime.now(timezone.utc) - timedelta(days=10))
    inventory = {'fresh':[jr], 'stale':[direct]}
    monkeypatch.setattr('pipeline.sources.import_module', lambda name:SimpleNamespace(parse=lambda payload, source:inventory[source]))
    config = load()
    config['sources'] = [{'name':name, 'parser':'test', 'url':'https://example.com/' + name} for name in inventory]
    config['watchlist'] = {}
    http = SimpleNamespace(get=lambda url:SimpleNamespace(headers={}, text='', status_code=200, url=url, raise_for_status=lambda:None))
    errors, counts = [], {}
    selected, _ = discover(config, http, errors, counts)
    assert not errors and selected == [jr] and selected[0].url == DIRECT

def test_us_company_allowlist_replaced():
    assert 'us_eligible_companies' not in load()['filters']
    assert 'BAE' in load()['filters']['us_blocked_companies']
