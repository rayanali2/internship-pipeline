import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from pipeline import clock
from pipeline.clock import TORONTO

DEFAULT_REPO = 'rayanali2/internship-pipeline'
ENCRYPTED_REPORT = 'run-report.json.enc'
OPENSSL = ['openssl', 'enc', '-aes-256-cbc', '-pbkdf2', '-iter', '200000', '-md', 'sha256']

def report_key():
    # Artifacts on a public repo are downloadable by anyone, so the report travels encrypted.
    # A dedicated REPORT_KEY secret is preferred; NOTION_TOKEN is the existing-secret fallback.
    key = os.getenv('REPORT_KEY') or os.getenv('NOTION_TOKEN')
    if not key:
        raise ValueError('REPORT_KEY or NOTION_TOKEN required to encrypt/decrypt the pipeline report')
    return key

def encrypt_report(source, target):
    env = dict(os.environ, PIPELINE_REPORT_PASS=report_key())
    subprocess.run(OPENSSL + ['-salt', '-pass', 'env:PIPELINE_REPORT_PASS', '-in', str(source), '-out', str(target)],
                   check=True, capture_output=True, env=env)

def read_report(directory):
    directory = Path(directory)
    encrypted = directory / ENCRYPTED_REPORT
    if encrypted.exists():
        env = dict(os.environ, PIPELINE_REPORT_PASS=report_key())
        result = subprocess.run(OPENSSL + ['-d', '-pass', 'env:PIPELINE_REPORT_PASS', '-in', str(encrypted)],
                                check=True, capture_output=True, env=env)
        return json.loads(result.stdout)
    return json.loads((directory / 'run-report.json').read_text())

def toronto_today(now=None):
    return clock.today(now)

def started_today(started_at, now=None):
    try:
        started = datetime.fromisoformat(started_at.replace('Z', '+00:00'))
        return started.tzinfo is not None and toronto_today(started) == toronto_today(now)
    except (AttributeError, TypeError, ValueError):
        return False

def report_today(report, now=None):
    started = report.get('pipeline_run_started_at') or report.get('started_at')
    return started_today(started, now) if started else report.get('date') == toronto_today(now).isoformat()

def slot(at=None):
    """The pipeline runs once per half-day: an AM slot (before noon Toronto) and a PM slot."""
    local = clock.local(at or clock.now())
    return local.date(), local.hour < 12

def started_same_slot(started_at, now=None):
    try:
        started = datetime.fromisoformat(started_at.replace('Z', '+00:00'))
        return started.tzinfo is not None and slot(started) == slot(now)
    except (AttributeError, TypeError, ValueError):
        return False

def report_same_slot(report, now=None):
    started = report.get('pipeline_run_started_at') or report.get('started_at')
    return started_same_slot(started, now) if started else report_today(report, now) and slot(now)[1]

def actions_url(repo=None):
    repo = repo or os.getenv('GITHUB_REPOSITORY', DEFAULT_REPO)
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo):
        raise ValueError('Invalid repository name')
    return f'https://github.com/{repo}/actions'

def retrieve(repo, target, now=None, runner=None):
    runner = runner or subprocess.run
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    report = {'date':toronto_today(now).isoformat(), 'pipeline_incomplete':True,
              'pipeline_actions_url':actions_url(repo), 'errors':[], 'counts':{},
              'actions':[], 'confirmations':[], 'new_ids':[]}
    try:
        result = runner(['gh', 'run', 'list', '--repo', repo, '--workflow', 'pipeline.yml', '--branch', 'main',
                         '--limit', '1', '--json', 'databaseId,startedAt,status,url'], check=True, capture_output=True, text=True)
        runs = json.loads(result.stdout)
        run = runs[0] if runs else None
        if run and run.get('status') == 'completed' and started_today(run.get('startedAt'), now):
            with TemporaryDirectory(prefix='pipeline-report-', dir=target.parent) as directory:
                runner(['gh', 'run', 'download', str(run['databaseId']), '--repo', repo, '--name', 'pipeline-report',
                        '--dir', directory], check=True, capture_output=True, text=True)
                candidate = read_report(directory)
            if not isinstance(candidate, dict) or not isinstance(candidate.get('counts'), dict) or not isinstance(candidate.get('errors'), list):
                raise ValueError('Invalid pipeline report')
            candidate['pipeline_run_started_at'] = run['startedAt']
            candidate['pipeline_run_url'] = run['url']
            candidate['pipeline_incomplete'] = False
            report = candidate
            print(f'Pipeline report: run {run["databaseId"]}, started {run["startedAt"]}, dry_run={report.get("dry_run", False)}')
        else:
            print("Today's pipeline run didn't complete")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        report['pipeline_report_note'] = f'Report unavailable: {type(exc).__name__}'
        print("Today's pipeline run didn't complete: " + type(exc).__name__)
    target.write_text(json.dumps(report, indent=2))
    return report

if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--encrypt', metavar='REPORT', help='Encrypt REPORT to REPORT.enc for upload and exit')
    cli.add_argument('--repo', default=os.getenv('GITHUB_REPOSITORY', DEFAULT_REPO))
    cli.add_argument('--output', default='artifacts/run-report.json')
    args = cli.parse_args()
    if args.encrypt:
        if Path(args.encrypt).exists():
            encrypt_report(args.encrypt, args.encrypt + '.enc')
    else:
        retrieve(args.repo, args.output)
