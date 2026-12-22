from datetime import timedelta
from types import SimpleNamespace

from pipeline import classify, clock, healthcheck
from pipeline.config import load
from pipeline.models import Job
from pipeline.run import Budget, UNLIMITED, add_jobs, empty_report


def job(i, location='Seattle, WA', hours_old=0):
    return Job(company=f'Company{i}', title='Software Engineering Intern', location=location,
               url=f'https://employer.example/jobs/{i}', source='test', posted=clock.now() - timedelta(hours=hours_old))


class StepBudget:
    """Reports the posting-fetch share as spent once `limit` fetch checks have passed."""
    def __init__(self, limit):
        self.calls, self.limit = 0, limit

    def past(self, fraction):
        if fraction != 0.45:
            return False
        self.calls += 1
        return self.calls > self.limit


def test_budget_disabled_without_minutes():
    assert not UNLIMITED.past(0)
    assert not Budget(None).past(1)
    assert Budget(0.0001).past(0)


def test_classification_timeout_is_configured(monkeypatch):
    assert 0 < classify.LLM_TIMEOUT_SECONDS <= 120


def test_fetch_stops_at_budget_and_prefers_canada(monkeypatch):
    fetched = []
    monkeypatch.setattr('pipeline.run.postings.body', lambda url, http: fetched.append(url) or '')
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline', lambda *a: ({}, False))
    monkeypatch.setattr('pipeline.run.classify.classify', lambda batch: [classify.rule_based(j) for j in batch])
    created = []
    notion = SimpleNamespace(create=lambda values: created.append(values) or dict(values, id=str(len(created))))
    items = [job(1, hours_old=1), job(2, 'Toronto, ON', hours_old=30), job(3, hours_old=5), job(4, 'Toronto, ON', hours_old=2)]
    report = empty_report()
    added = add_jobs(items, [], notion, None, load(), report, StepBudget(2))
    assert fetched == ['https://employer.example/jobs/4', 'https://employer.example/jobs/2']
    assert report['counts']['deferred_by_time_budget']['posting_fetch'] == 2
    assert added == 2


def test_healthcheck_stops_and_rotates_oldest_first(monkeypatch):
    today = clock.today().isoformat()
    checked = []
    monkeypatch.setattr(healthcheck, 'live', lambda row, http: checked.append(row['id']) or True)
    rows = [dict(id=i, Status='Wishlist', Website=f'https://employer.example/{i}', **({'Last Checked': lc} if lc else {}))
            for i, lc in [(1, today), (2, '2026-01-05'), (3, None), (4, '2026-01-01')]]
    notion = SimpleNamespace(update=lambda row, values: None)
    calls = iter([False, False, True])
    report = {'counts': {}}
    healthcheck.run(rows, notion, None, [], [], report, stop=lambda: next(calls))
    assert checked == [3, 4]
    assert report['counts']['deferred_by_time_budget']['healthcheck'] == 2


def test_healthcheck_skips_rows_checked_today(monkeypatch):
    today = clock.today().isoformat()
    checked = []
    monkeypatch.setattr(healthcheck, 'live', lambda row, http: checked.append(row['id']) or True)
    rows = [dict(id=1, Status='Wishlist', Website='https://employer.example/1', **{'Last Checked': today}),
            dict(id=2, Status='Preparing', Website='https://employer.example/2')]
    healthcheck.run(rows, SimpleNamespace(update=lambda row, values: None), None, [], [])
    assert checked == [2]


def test_report_encryption_round_trip(tmp_path, monkeypatch):
    import json, subprocess
    import pytest
    from pipeline import reports
    monkeypatch.setenv('REPORT_KEY', 'test-key')
    plain = tmp_path / 'run-report.json'
    plain.write_text(json.dumps({'counts': {}, 'errors': [], 'secret': 'gmail subject'}))
    download = tmp_path / 'download'
    download.mkdir()
    reports.encrypt_report(plain, download / reports.ENCRYPTED_REPORT)
    assert b'gmail subject' not in (download / reports.ENCRYPTED_REPORT).read_bytes()
    assert reports.read_report(download)['secret'] == 'gmail subject'
    monkeypatch.setenv('REPORT_KEY', 'wrong-key')
    with pytest.raises(subprocess.CalledProcessError):
        reports.read_report(download)
