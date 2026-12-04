import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from pipeline import reports
from pipeline.http import pace
from pipeline.gmail import Gmail

def pipeline_report_today(repo, directory, now=None, runner=None):
    runner = runner or subprocess.run
    reports.actions_url(repo)
    def run(command):
        pace('api.github.com')
        return runner(command, check=True, capture_output=True, text=True)
    result = run(['gh', 'run', 'list', '--repo', repo, '--workflow', 'pipeline.yml', '--status', 'success',
                  '--limit', '1000', '--json', 'databaseId,startedAt,conclusion'])
    runs = json.loads(result.stdout)
    if not isinstance(runs, list):
        raise ValueError('Invalid pipeline run history; refusing an unverified writing run')
    for run_info in runs:
        if run_info.get('conclusion') != 'success' or not reports.started_same_slot(run_info.get('startedAt'), now):
            continue
        with TemporaryDirectory(prefix='pipeline-once-', dir=directory) as target:
            run(['gh', 'run', 'download', str(run_info['databaseId']), '--repo', repo, '--name', 'pipeline-report', '--dir', target])
            report = json.loads((Path(target) / 'run-report.json').read_text())
        if (not isinstance(report, dict) or type(report.get('dry_run')) is not bool
                or not isinstance(report.get('counts'), dict) or not isinstance(report.get('errors'), list)):
            raise ValueError('Invalid pipeline report; refusing an unverified writing run')
        if report['dry_run'] or not reports.report_same_slot(report, now) or 'FAILED' in report['counts'].values():
            continue
        report['completed_pipeline_run_id'] = report.get('completed_pipeline_run_id', run_info['databaseId'])
        return report
    if len(runs) >= 1000 and reports.started_today(runs[-1].get('startedAt'), now):
        raise ValueError('Pipeline run history truncated; refusing an unverified writing run')
    return None

def guard_status(repo, directory):
    checks = {
        'pipeline': lambda: bool(pipeline_report_today(repo, directory)),
        'digest': lambda: Gmail().digest_sent_today(),
    }
    status = {}
    for name, check in checks.items():
        try:
            status[name] = {'would_skip':check()}
        except Exception as exc:
            status[name] = {'unverified':f'{type(exc).__name__}: {exc}'}
    return status

if __name__ == '__main__':
    directory = Path('artifacts')
    directory.mkdir(exist_ok=True)
    print('READ-ONLY DAILY GUARDS:', json.dumps(guard_status(os.getenv('GITHUB_REPOSITORY', reports.DEFAULT_REPO), directory)))
