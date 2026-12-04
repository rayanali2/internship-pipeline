from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from pipeline import clock, once
from pipeline.config import load
from pipeline.digest import render
from pipeline.filters import region, keep
from pipeline.gmail import Gmail
from pipeline.healthcheck import check_deadline, run as health_run
from pipeline.models import Job
from pipeline.outreach import run as outreach_run
from pipeline.reports import report_today, toronto_today
from pipeline.run import empty_report, execute, proposed
from pipeline.sources.common import date as parse_date

NOW = datetime(2026, 11, 22, 2, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    monkeypatch.setattr(clock, 'now', lambda:NOW.astimezone(clock.TORONTO))
    monkeypatch.setattr(once, 'pace', lambda *args:None)


def report(dry_run=False, **values):
    return dict(empty_report(), dry_run=dry_run, **values)


def history(reports, started='2026-11-22T01:00:00Z'):
    return [{'databaseId':i, 'startedAt':started, 'conclusion':'success'} for i in reports]


def runner_for(runs, reports):
    def runner(command, **kwargs):
        if 'list' in command:
            assert command[command.index('--status') + 1] == 'success'
            return SimpleNamespace(stdout=json.dumps(runs))
        target = Path(command[command.index('--dir') + 1])
        target.joinpath('run-report.json').write_text(json.dumps(reports[int(command[3])]))
        return SimpleNamespace(stdout='')
    return runner


def test_schedules_dispatch_permissions_and_serialization():
    for filename, expected, group in [('pipeline.yml', ['17 10 * * *', '47 12 * * *', '17 19 * * *', '17 20 * * *'], 'internship-notion-writes'),
                                       ('digest.yml', ['3 13 * * *', '33 15 * * *'], 'internship-digest')]:
        config = yaml.safe_load((ROOT / '.github/workflows' / filename).read_text())
        trigger = config.get('on', config.get(True))
        assert [item['cron'] for item in trigger['schedule']] == expected
        assert 'workflow_dispatch' in trigger
        assert config['concurrency'] == {'group':group, 'cancel-in-progress':False}
        if filename == 'pipeline.yml':
            assert trigger['workflow_dispatch']['inputs']['dry_run']['type'] == 'boolean'
            assert trigger['workflow_dispatch']['inputs']['dry_run']['default'] is False
            assert config['permissions']['actions'] == 'read'
            assert config['jobs']['pipeline']['env']['GH_TOKEN'] == '${{ github.token }}'
            assert '--dry-run' in config['jobs']['pipeline']['steps'][3]['run']


def test_pipeline_guard_finds_real_run_behind_newer_dry_runs(tmp_path):
    reports = {3:report(True), 2:report(True), 1:report(False)}
    result = once.pipeline_report_today('owner/repo', tmp_path, NOW, runner_for(history(reports), reports))
    assert result['dry_run'] is False and result['completed_pipeline_run_id'] == 1


@pytest.mark.parametrize('reports', [{}, {1:report(True)}, {1:report(False, counts={'discovery':'FAILED'})}])
def test_no_successful_real_run_does_not_block(tmp_path, reports):
    assert once.pipeline_report_today('owner/repo', tmp_path, NOW, runner_for(history(reports), reports)) is None


@pytest.mark.parametrize('started,conclusion', [('2026-11-21T04:59:59Z', 'success'),
    ('2026-11-22T01:00:00Z', 'failure'), ('2026-11-22T01:00:00Z', 'cancelled')])
def test_stale_or_failed_history_is_not_a_daily_success(tmp_path, started, conclusion):
    runs = [{'databaseId':1, 'startedAt':started, 'conclusion':conclusion}]
    assert once.pipeline_report_today('owner/repo', tmp_path, NOW, runner_for(runs, {})) is None


@pytest.mark.parametrize('failure', ['api', 'download', 'invalid', 'missing-dry-run', 'stale-report'])
def test_pipeline_history_failures_never_claim_a_verified_run(tmp_path, failure):
    candidate = report(False)
    if failure == 'missing-dry-run':
        candidate.pop('dry_run')
    if failure == 'stale-report':
        candidate['started_at'] = '2026-11-20T12:00:00Z'
    base = runner_for(history({1:candidate}), {1:[] if failure == 'invalid' else candidate})
    def runner(command, **kwargs):
        if failure == 'api' or failure == 'download' and 'download' in command:
            raise subprocess.CalledProcessError(1, command)
        return base(command, **kwargs)
    if failure == 'stale-report':
        assert once.pipeline_report_today('owner/repo', tmp_path, NOW, runner) is None
    else:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            once.pipeline_report_today('owner/repo', tmp_path, NOW, runner)


def test_duplicate_pipeline_exits_before_clients_and_preserves_original_report(monkeypatch, tmp_path, capsys):
    prior = report(False)
    monkeypatch.setattr(once, 'pipeline_report_today', lambda *args:deepcopy(prior))
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:pytest.fail('Duplicate run opened Notion'))
    monkeypatch.setattr('pipeline.run.gmail.Gmail', lambda:pytest.fail('Duplicate run opened Gmail'))
    target = tmp_path / 'run-report.json'
    result = execute('run', report_path=str(target))
    assert result['idempotent_skip'] and result['started_at'] == prior['started_at']
    assert json.loads(target.read_text()) == result
    assert 'successful non-dry-run already ran today' in capsys.readouterr().out


def mock_clients(monkeypatch, mailbox=None):
    client = SimpleNamespace(rows=lambda:[], proposals=[], print_proposals=lambda:None)
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:client)
    monkeypatch.setattr('pipeline.run.gmail.Gmail', lambda:mailbox)
    monkeypatch.setattr('pipeline.run.discover', lambda *args:([], []))
    return client


def test_pipeline_dry_run_bypasses_guard_and_still_uploads_marked_report(monkeypatch, tmp_path):
    monkeypatch.setattr(once, 'pipeline_report_today', lambda *args:pytest.fail('Dry run consulted the daily guard'))
    mock_clients(monkeypatch)
    target = tmp_path / 'run-report.json'
    result = execute('run', dry_run=True, report_path=str(target))
    assert result['dry_run'] is True and not result.get('idempotent_skip')
    assert json.loads(target.read_text())['dry_run'] is True


def test_pipeline_guard_failure_stops_before_any_writes(monkeypatch, tmp_path):
    def fail(*args):
        raise RuntimeError('history unavailable')
    monkeypatch.setattr(once, 'pipeline_report_today', fail)
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:pytest.fail('Unverified run opened Notion'))
    with pytest.raises(RuntimeError, match='history unavailable'):
        execute('run', report_path=str(tmp_path / 'report.json'))


def test_digest_already_sent_exits_before_notion_and_send(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr('pipeline.run.gmail.Gmail', lambda:SimpleNamespace(digest_sent_today=lambda:True))
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:pytest.fail('Duplicate digest opened Notion'))
    result = execute('digest', report_path=str(tmp_path / 'report.json'))
    assert result['counts']['digest_skipped'] == 1
    assert "today's digest was already sent" in capsys.readouterr().out


@pytest.mark.parametrize('mode', ['dry-run', 'preview'])
def test_readonly_digest_bypasses_sent_check(monkeypatch, tmp_path, mode):
    sent = []
    mailbox = SimpleNamespace(digest_sent_today=lambda:pytest.fail('Read-only digest consulted sent mail'),
        search=lambda query:[], send_digest=lambda *args:sent.append(args))
    mock_clients(monkeypatch, mailbox)
    result = execute('digest', dry_run=mode == 'dry-run', preview=str(tmp_path / 'preview.html') if mode == 'preview' else None,
                     report_path=str(tmp_path / 'report.json'))
    assert not result['counts'].get('digest_skipped')
    assert not sent if mode == 'preview' else sent[0][-1] is True


def test_digest_sent_check_failure_prevents_sending(monkeypatch, tmp_path):
    def fail():
        raise RuntimeError('Gmail unavailable')
    monkeypatch.setattr('pipeline.run.gmail.Gmail', lambda:SimpleNamespace(digest_sent_today=fail))
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:pytest.fail('Unverified digest continued'))
    with pytest.raises(RuntimeError, match='Gmail unavailable'):
        execute('digest', report_path=str(tmp_path / 'report.json'))


def sent_mailbox(records, pages=None):
    queries = []
    api = SimpleNamespace(list=lambda **kw:('list', kw), get=lambda **kw:('get', kw))
    mailbox = Gmail.__new__(Gmail)
    mailbox.service = SimpleNamespace(users=lambda:SimpleNamespace(messages=lambda:api))
    def execute(request):
        kind, values = request
        if kind == 'list':
            queries.append(values)
            if pages is not None:
                return pages[1 if values.get('pageToken') else 0]
            return {'messages':[{'id':key} for key in records]}
        return records[values['id']]
    mailbox.execute = execute
    return mailbox, queries


def sent_record(at=NOW, subject='Internship digest · Nov 21 · 0 new', recipient='me@example.com', labels=None):
    return {'internalDate':str(int(at.timestamp() * 1000)), 'labelIds':['SENT'] if labels is None else labels,
        'payload':{'headers':[{'name':'Subject', 'value':subject}, {'name':'To', 'value':recipient}]}}


@pytest.mark.parametrize('record,expected', [(None, False), (sent_record(), True),
    (sent_record(at=NOW - timedelta(days=1)), False), (sent_record(subject='Internship digest · Nov 22 · 0 new'), False),
    (sent_record(recipient='other@example.com'), False), (sent_record(labels=['INBOX']), False)])
def test_sent_guard_checks_toronto_day_subject_and_recipient(monkeypatch, record, expected):
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    mailbox, queries = sent_mailbox({'mail':record} if record else {})
    assert mailbox.digest_sent_today(NOW) is expected
    assert '-subject:' not in queries[0]['q'] and 'in:sent' in queries[0]['q']
    assert 'after:1795237199' in queries[0]['q']


def test_sent_guard_paginates_without_gmail_scan_digest_exclusion(monkeypatch):
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    mailbox, queries = sent_mailbox({'mail':sent_record()}, [{'nextPageToken':'next'}, {'messages':[{'id':'mail'}]}])
    assert mailbox.digest_sent_today(NOW)
    assert queries[1]['pageToken'] == 'next'


@pytest.mark.parametrize('instant,hours', [('2027-03-14T16:00:00Z', 23), ('2027-11-07T17:00:00Z', 25)])
def test_sent_guard_day_boundaries_account_for_dst(monkeypatch, instant, hours):
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    mailbox, queries = sent_mailbox({})
    assert not mailbox.digest_sent_today(datetime.fromisoformat(instant))
    query = queries[0]['q'].split()
    start = int(next(v.split(':')[1] for v in query if v.startswith('after:'))) + 1
    end = int(next(v.split(':')[1] for v in query if v.startswith('before:')))
    assert end - start == hours * 3600


def test_send_method_itself_blocks_duplicate_but_not_dry_runs(monkeypatch, capsys):
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    mailbox = Gmail.__new__(Gmail)
    mailbox.digest_sent_today = lambda:True
    mailbox.send_digest('Internship digest', '<p>test</p>')
    mailbox.digest_sent_today = lambda:pytest.fail('Dry-run send consulted Sent')
    mailbox.send_digest('Internship digest', '<p>test</p>', dry_run=True)
    output = capsys.readouterr().out
    assert 'Skipping digest:' in output and 'Would send digest' in output


def test_send_method_sends_once_when_no_digest_exists(monkeypatch):
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    mailbox = Gmail.__new__(Gmail)
    sent = []
    mailbox.digest_sent_today = lambda:False
    mailbox.service = SimpleNamespace(users=lambda:SimpleNamespace(messages=lambda:SimpleNamespace(send=lambda **kw:kw)))
    mailbox.execute = lambda request:sent.append(request)
    mailbox.send_digest('Internship digest · Nov 21 · 0 new', '<p>test</p>')
    assert len(sent) == 1 and sent[0]['userId'] == 'me'


def test_gmail_message_dates_use_toronto_not_utc():
    mailbox, _ = sent_mailbox({'mail':sent_record(subject='Application confirmation')})
    assert mailbox.search('newer_than:2d')[0]['date'] == '2026-11-21'


def job(location='Toronto', source='test', **values):
    return Job(**dict({'company':'Adobe', 'title':'Software Intern', 'location':location, 'source':source,
        'url':'https://example.com/jobs/1', 'body':'Summer 2027', 'posted':NOW}, **values))


def test_all_today_fields_share_toronto_date_after_utc_midnight():
    assert clock.today().isoformat() == toronto_today().isoformat() == '2026-11-21'
    assert empty_report()['date'] == '2026-11-21' and report_today(empty_report())
    rows = [{'id':'new', 'Company Name':'Today', 'created_time':'2026-11-22T01:00:00Z'},
            {'id':'old', 'Company Name':'Yesterday', 'created_time':'2026-11-21T04:59:59Z'}]
    subject, html = render(rows, {})
    assert subject.startswith('Internship digest · Nov 21 · 1 new')
    assert 'November 21, 2026' in html
    values = proposed(job(posted=datetime(2026, 11, 21, 2, tzinfo=timezone.utc)), None, load())
    assert values['Date Posted'] == '2026-11-20' and 'posted 1d' in values['Notes']


@pytest.mark.parametrize('value,expected', [('2026-11-22T01:00:00Z', '2026-11-21'),
    ('2026-11-21', '2026-11-21'), ('Nov 21', '2026-11-21'), ('', None)])
def test_source_dates_are_toronto_local(value, expected):
    parsed = parse_date(value, NOW)
    assert (parsed.date().isoformat() if parsed else None) == expected


def test_health_deadlines_and_last_checked_use_toronto_day():
    response = SimpleNamespace(url='https://example.com/jobs/1', status_code=200,
        text='Application Deadline: November 21, 2026', raise_for_status=lambda:None)
    http = SimpleNamespace(get=lambda url:response)
    values, expired = check_deadline(job(), http)
    assert values['Last Checked'] == '2026-11-21' and not expired
    rows = [{'id':'role', 'Status':'Wishlist', 'Website':response.url, 'Flags':[], 'Application Deadline':'2026-11-21'}]
    updates = []
    assert health_run(rows, SimpleNamespace(update=lambda row, values:updates.append(values)), http, [], []) == 1
    assert updates[0] == {'Last Checked':'2026-11-21'}


def test_outreach_today_uses_toronto_application_date():
    updates = []
    row = {'id':'role', 'Status':'Applied', 'Date Applied':'2026-11-21'}
    count = outreach_run([row], SimpleNamespace(update=lambda *args:updates.append(args)), SimpleNamespace(search=lambda q:[]), {}, empty_report())
    assert count == 1 and updates[0][1]['Outreach Status'] == 'To find'


@pytest.mark.parametrize('instant', ['2027-03-15T04:30:00Z', '2027-11-08T05:30:00Z'])
def test_freshness_is_48_elapsed_hours_across_toronto_dst(instant):
    now = datetime.fromisoformat(instant)
    assert keep(job(posted=(now - timedelta(hours=48)).astimezone(clock.TORONTO)), load(), now=now.astimezone(clock.TORONTO))
    assert not keep(job(posted=(now - timedelta(hours=48, seconds=1)).astimezone(clock.TORONTO)), load(), now=now.astimezone(clock.TORONTO))
    assert not keep(job(posted=now + timedelta(seconds=1)), load(), now=now)


@pytest.mark.parametrize('location', ['Toronto', 'Waterloo', 'Kitchener', 'Mississauga', 'Markham', 'Ottawa', 'Montreal',
    'Montréal', 'Vancouver', 'Calgary', 'Edmonton', 'Burnaby', 'Richmond Hill', 'Oakville', 'Halifax', 'Winnipeg',
    'Quebec City', 'Victoria', 'Regina', 'Saskatoon', 'London ON', 'Hamilton', 'Remote in Canada'])
def test_canadian_city_forms(location):
    assert region(location, load()) == 'Canada'


@pytest.mark.parametrize('location', ['SF', 'NYC', 'LA', 'San Jose', 'Seattle', 'Austin', 'Boston', 'Denver', 'Chicago',
    'Sunnyvale', 'Mountain View', 'Palo Alto', 'Bellevue', 'Redmond', 'San Mateo', 'Santa Clara', 'Indianapolis'])
def test_us_city_forms(location):
    assert region(location, load()) == 'US'


@pytest.mark.parametrize('company,location,expected', [('Altera', 'Toronto', 'Canada'), ('Benchling', 'SF', 'US'), ('Adobe', 'San Jose', 'US')])
def test_audited_company_examples(company, location, expected):
    values = proposed(job(company=company, location=location), None, load())
    assert values['Region'] == expected and values['Tier'] == ('T1' if expected == 'Canada' else 'T2')


@pytest.mark.parametrize('source', ['canadian', 'zapply_canada'])
@pytest.mark.parametrize('location,expected', [('', 'Canada'), ('Unspecified', 'Canada'), ('Remote', 'Canada'),
    ('Waterloo, IA', 'US'), ('Vancouver, WA', 'US'), ('London, UK', None), ('Remote in Germany', None), ('San Jose', 'US')])
def test_source_fallback_never_overrides_explicit_locations(source, location, expected):
    assert region(location, load(), source) == expected
    if expected == 'Canada':
        assert keep(job(location, source), load(), now=NOW)
        assert proposed(job(location, source), None, load())['Region'] == 'Canada'


def test_unknown_ordinary_locations_are_not_assumed_canadian():
    assert region('', load()) is None
    assert region('Unspecified', load()) is None
    assert region('Remote', load()) == 'Remote/Other'
    assert region('London, UK', load()) is None


def test_no_unzoned_today_or_clock_calls_remain():
    import ast
    for path in list((ROOT / 'pipeline').rglob('*.py')) + list((ROOT / 'scripts').glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in ('today', 'utcnow') or not isinstance(node.func.value, ast.Name) or node.func.value.id not in ('date', 'datetime')
                if node.func.attr == 'now' and isinstance(node.func.value, ast.Name) and node.func.value.id == 'datetime':
                    assert node.args or any(k.arg == 'tz' for k in node.keywords), path
