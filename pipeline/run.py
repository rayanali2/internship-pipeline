import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit
from pipeline import classify, healthcheck, outreach, gmail, digest, postings, reports, clock, once
from pipeline.config import load
from pipeline.http import PoliteSession, is_jobright, invalid_destination
from pipeline.notion import Notion
from pipeline.sources import discover
from pipeline.sources.jobright import resolve as resolve_jobright
from pipeline.filters import region, keep, research_eligible, term_months, term_length_ok, off_focus
from pipeline.dedup import match_existing, clean_url, identify, unique, aggregator, direct_apply_url, prefer_direct_links

class Budget:
    """Wall-clock budget for one run so a slow source or stalled API can't burn Actions minutes."""
    def __init__(self, minutes=None):
        self.start = time.monotonic()
        self.seconds = float(minutes) * 60 if minutes else None

    def past(self, fraction):
        return self.seconds is not None and time.monotonic() - self.start >= self.seconds * fraction

UNLIMITED = Budget()

def defer(report, stage, count=1):
    deferred = report['counts'].setdefault('deferred_by_time_budget', {})
    deferred[stage] = deferred.get(stage, 0) + count

def empty_report():
    return {'date': clock.today().isoformat(), 'started_at':clock.now().isoformat(), 'errors': [], 'actions': [], 'confirmations': [], 'new_ids': [], 'counts': {}}

def proposed(job, result, config):
    r = region(job.location, config, job.source)
    tier = 'T1' if r == 'Canada' else 'T2'
    result = result or classify.rule_based(job, config)
    flags = [f for f in result['flags'] if f not in ('8-month', '12-month')]
    months = result.get('term_months') or term_months(job.title + ' ' + job.body)
    if months and 4 < months <= 8:
        flags.append('8-month')
    if any(host in job.url.lower() for host in ('myworkdayjobs', 'taleo', 'icims', 'successfactors', 'oracle')):
        flags.append('Account required')
    fit_note = classify.strip_sponsorship_caveats(result['fit_note'])
    if job.term_unclear:
        fit_note = re.sub(r'\b(?:summer|winter|spring|fall|autumn|may|june|july|august|september)(?:\s+20\d{2})?\b|\b20\d{2}\b', '', fit_note, flags=re.I)
        fit_note = re.sub(r'\s+', ' ', fit_note).strip()
    note = fit_note + (' · ⚠️ term not stated' if job.term_unclear else '')
    age = max(0, (clock.today() - clock.date_of(job.posted)).days) if job.posted else '?'
    values = {'Company Name': job.company, 'Position': job.title, 'Status': 'Wishlist',
        'Tier': tier, 'Category': result['category'], 'Region': r,
        'Location': job.location, 'Website': clean_url(job.url), 'Job ID': job.job_id, 'Source': job.source,
        'Resume Variant': result['resume_variant'], 'Flags': list(dict.fromkeys(flags)),
        'Notes': f'[{tier}] posted {age}d via {job.source} · {note}'}
    if job.posted:
        values['Date Posted'] = clock.date_of(job.posted).isoformat()
    return values

def add_jobs(jobs, rows, notion, http, config, report, budget=UNLIMITED):
    new, backfilled = [], 0
    prefer_direct_links(jobs)
    for job in jobs:
        if is_jobright(job.url) and http.jobright_page_allowed(job.url):
            try:
                direct = resolve_jobright(job.url, http)
                if direct:
                    job.url = direct
                    job.job_id = identify(direct)
            except Exception as exc:
                report['errors'].append(f'Jobright public page {job.company}: {type(exc).__name__}: {exc}')
        elif postings.shortlink(job.url):
            try:
                job.url = postings.resolve(job.url, http)
                job.job_id = identify(job.url)
            except Exception as exc:
                report['errors'].append(f'Redirect {job.company}: {type(exc).__name__}: {exc}')
    for job in unique(jobs):
        matches = match_existing(job, rows)
        if matches:
            if len(matches) == 1 and not matches[0].get('Job ID'):
                try:
                    notion.update(matches[0], {'Job ID': job.job_id})
                    backfilled += 1
                except Exception as exc:
                    report['errors'].append(f'Backfill {job.company}: {type(exc).__name__}: {exc}')
            continue
        new.append(job)
    # Highest-value postings first, so a time-budget cut only drops the least useful tail.
    new.sort(key=lambda j: (region(j.location, config, j.source) != 'Canada', -(j.posted.timestamp() if j.posted else 0)))
    candidates = []
    # Fetch deadlines before ranking; each candidate URL is fetched at most once (HTTP cache).
    for index, job in enumerate(new):
        if budget.past(0.45):
            defer(report, 'posting_fetch', len(new) - index)
            break
        fetched_body = None
        try:
            fetched_body = postings.body(job.url, http)
            if fetched_body:
                job.body = fetched_body
        except Exception as exc:
            report['errors'].append(f'Posting {job.company}: {type(exc).__name__}: {exc}')
        if not research_eligible(job.title, fetched_body):
            report['counts']['skipped_by_filters'] = report['counts'].get('skipped_by_filters', 0) + 1
            continue
        if not keep(job, config):
            report['counts']['skipped_by_filters'] = report['counts'].get('skipped_by_filters', 0) + 1
            continue
        values, skip = healthcheck.check_deadline(job, http, report['errors'])
        if not skip:
            candidates.append((job, values))
        else:
            report['counts']['skipped_by_filters'] = report['counts'].get('skipped_by_filters', 0) + 1
    candidates.sort(key=lambda pair: (region(pair[0].location, config, pair[0].source) != 'Canada', pair[1].get('Application Deadline', '9999'), aggregator(pair[0].url), -(pair[0].posted.timestamp() if pair[0].posted else 0)))
    report['deferred_by_cap'] = [{'company':j.company, 'title':j.title} for j, _ in candidates[config['max_new']:]]
    candidates = candidates[:config['max_new']]
    added = 0
    for start in range(0, len(candidates), 15):
        if budget.past(0.7):
            defer(report, 'classification', len(candidates) - start)
            break
        batch = candidates[start:start+15]
        results = classify.classify([j for j, _ in batch])
        for (job, deadlines), result in zip(batch, results):
            if match_existing(job, rows):
                continue
            months = (result or {}).get('term_months') or term_months(job.title + ' ' + job.body)
            if result and (not result['term_ok'] or result['advanced_degree_only'] or result.get('grad_excluded') or
                           not term_length_ok(months, job.company, config) or
                           off_focus(job, config, result.get('tech_company')) or
                           region(job.location, config, job.source) == 'US' and result.get('established') is False):
                report.setdefault('classification_skips', []).append({'company':job.company, 'title':job.title,
                    'term_ok':result['term_ok'], 'advanced_degree_only':result['advanced_degree_only'],
                    'grad_excluded':result.get('grad_excluded'), 'term_months':months,
                    'tech_company':result.get('tech_company'),
                    'established':result.get('established')})
                report['counts']['skipped_by_filters'] = report['counts'].get('skipped_by_filters', 0) + 1
                continue
            try:
                values = proposed(job, result, config)
                values.update(deadlines)
                row = notion.create(values)
                rows.append(row)
                report['new_ids'].append(row['id'])
                added += 1
            except Exception as exc:
                report['errors'].append(f'Create {job.company}: {type(exc).__name__}: {exc}')
    report['counts']['backfill'] = report['counts'].get('backfill', 0) + backfilled
    return added

def backfill(rows, inventory, notion, errors):
    count = 0
    for row in rows:
        if row.get('Status') in ('Wishlist', 'Preparing') and is_jobright(row.get('Website', '')):
            direct = direct_apply_url(row.get('Company Name', ''), row.get('Position', ''), inventory)
            if direct:
                try:
                    notion.update(row, {'Website':direct, 'Job ID':identify(direct)})
                    count += 1
                except Exception as exc:
                    errors.append(f'Backfill {row.get("Company Name")}: {type(exc).__name__}: {exc}')
                continue
        if row.get('Job ID'):
            continue
        matches = [j for j in inventory if match_existing(j, [row]) and len(match_existing(j, rows)) == 1]
        ids = {j.job_id for j in matches if j.job_id}
        url_matches = {j.job_id for j in matches if row.get('Website') and clean_url(row['Website']) == clean_url(j.url)}
        if row.get('Website') and not urlsplit(row['Website']).path.strip('/') and not url_matches:
            continue
        confident = url_matches if len(url_matches) == 1 else ids
        if len(confident) != 1:
            continue
        try:
            notion.update(row, {'Job ID': confident.pop()})
            count += 1
        except Exception as exc:
            errors.append(f'Backfill {row.get("Company Name")}: {type(exc).__name__}: {exc}')
    return count

def execute(command='run', dry_run=False, preview=None, report_path='artifacts/run-report.json', config_path=None):
    config = load(config_path)
    report = empty_report()
    path = Path(report_path)
    if command == 'run' and not dry_run and not preview:
        path.parent.mkdir(parents=True, exist_ok=True)
        previous = once.pipeline_report_today(os.getenv('GITHUB_REPOSITORY', reports.DEFAULT_REPO), path.parent)
        if previous:
            previous['idempotent_skip'] = True
            path.write_text(json.dumps(previous, indent=2))
            print('Skipping pipeline: successful non-dry-run already ran today (America/Toronto).')
            return previous
    if command == 'digest':
        if path.exists():
            try:
                stored = json.loads(path.read_text())
                if reports.report_today(stored):
                    report = stored
                else:
                    report['pipeline_incomplete'] = True
            except Exception as exc:
                report['errors'].append(f'Pipeline report unreadable: {type(exc).__name__}')
                report['pipeline_incomplete'] = True
        else:
            report['pipeline_incomplete'] = True
    if command == 'run':
        report['dry_run'] = bool(dry_run)
    errors, skipped = digest.errors_and_skips(report)
    report['errors'] = errors
    counts = report['counts']
    counts['skipped_by_filters'] = skipped
    def step(name, action, default=None):
        try:
            result = action()
            counts[name] = result if isinstance(result, int) else 'ok'
            return result
        except Exception as exc:
            report['errors'].append(f'{name}: {type(exc).__name__}: {exc}')
            counts[name] = 'FAILED'
            return default
    http = PoliteSession(jobright_mode=config.get('jobright_mode', 'github_only'))
    budget = Budget(config.get('run_budget_minutes')) if command == 'run' else UNLIMITED
    if command == 'discover-preview':
        jobs, _ = discover(config, http, report['errors'], counts)
        counts['unique_after_filters'] = len(jobs)
    else:
        mailbox = step('gmail_startup', gmail.Gmail) if command == 'digest' else None
        if command == 'digest' and mailbox and not dry_run and not preview and mailbox.digest_sent_today():
            print('Skipping digest: today\'s digest was already sent (America/Toronto).')
            report['counts']['digest_skipped'] = 1
            return report
        notion = step('notion_startup', lambda: Notion(config, dry_run or bool(preview), http))
        rows = step('notion_query', notion.rows, []) if notion else []
        if command != 'digest':
            mailbox = step('gmail_startup', gmail.Gmail)
        if command == 'run':
            jobs, inventory = step('discovery', lambda: discover(config, http, report['errors'], counts), ([], []))
            if notion and counts.get('notion_query') != 'FAILED':
                step('backfill', lambda: backfill(rows, inventory, notion, report['errors']))
                step('discover_and_classify', lambda: add_jobs(jobs, rows, notion, http, config, report, budget))
                step('healthcheck', lambda: healthcheck.run(rows, notion, http, inventory, report['errors'], report, stop=lambda: budget.past(0.92)))
                step('applications', lambda: gmail.detect(rows, notion, mailbox, report))
                step('outreach', lambda: outreach.run(rows, notion, mailbox, config, report))
        if command == 'digest' or preview:
            # Read Gmail signals without changing Notion in the digest-only workflow.
            if command == 'digest' and mailbox:
                messages = step('digest_email_scan', lambda: gmail.scan_messages(mailbox), [])
                report['actions'].extend(m for m in messages if gmail.message_kind(m, rows) == 'action')
                report['confirmations'].extend(m for m in messages if gmail.message_kind(m, rows) == 'confirmation' and gmail.confirmation_needed(m, rows))
            title, html = digest.render(rows, report)
            print(title)
            if command == 'digest' and not preview:
                path.parent.mkdir(parents=True, exist_ok=True)
                (path.parent / 'digest.html').write_text(html)
            if preview:
                preview_path = Path(preview)
                preview_path.parent.mkdir(parents=True, exist_ok=True)
                preview_path.write_text(html)
                print('Digest preview:', preview, '(not sent)')
            elif mailbox and notion and counts.get('notion_query') != 'FAILED':
                step('digest_send', lambda: mailbox.send_digest(title, html, dry_run))
            else:
                report['errors'].append('Digest not sent: Gmail or Notion not configured/available')
        if notion and (dry_run or preview):
            notion.print_proposals()
        if not preview and command == 'run':
            if dry_run and notion:
                report['proposals'] = notion.proposals
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, indent=2))
    print('\nRUN SUMMARY')
    for name, count in counts.items():
        if name == 'source_counts':
            for source, values in count.items():
                print(f'{source} {values["kept"]}/{values["fresh48h"]}')
            continue
        if name in ('workday_checks_skipped', 'forbidden_checks_skipped'):
            print(('Workday checks skipped' if name.startswith('workday') else '403 checks skipped') + ': ' + str(count))
            continue
        if name in ('pre_filter', 'filter_funnels') or name in counts.get('pre_filter', {}):
            continue
        before = counts.get('pre_filter', {}).get(name)
        print(f'{name}: {count}' + (f' (pre-filter: {before})' if before is not None else ''))
    if command == 'discover-preview' and 'canadian' in counts.get('filter_funnels', {}):
        print('\nCANADIAN FILTER FUNNEL (remaining after each filter)')
        print('parsed:', counts['pre_filter']['canadian'])
        for stage, remaining in counts['filter_funnels']['canadian'].items():
            print(f'{stage}: {remaining}')
    print('errors:', len(report['errors']))
    for error in report['errors']:
        print('WARNING:', error)
    return report
