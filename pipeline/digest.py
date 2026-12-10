from collections import Counter
from datetime import timedelta
from html import escape
from email.utils import parseaddr
import re
from urllib.parse import urlsplit
from pipeline.dedup import normalize
from pipeline.gmail import match_application, application_update_allowed, is_own_digest, message_kind, already_tracked
from pipeline.reports import actions_url
from pipeline import clock

def subject(today, new, to_apply, followups):
    return f'Internship digest · {today:%b %d} · {new} new · {to_apply} to apply · {followups} follow-ups'

def e(value):
    return escape(str(value or ''))

def link(url, label):
    safe = url if urlsplit(url or '').scheme in ('http', 'https') else '#'
    return f'<a href="{e(safe)}">{e(label)}</a>'

def line(row):
    return f'{e(row.get("Company Name"))} — {link(row.get("Website", ""), row.get("Position"))} · {e(row.get("Resume Variant"))}'

def errors_and_skips(report):
    errors = report.get('errors', [])
    intentional = [error for error in errors if error.startswith('Filtered ')]
    return [error for error in errors if not error.startswith('Filtered ')], report.get('counts', {}).get('skipped_by_filters', 0) + len(intentional)

def confirmation_items(messages, rows):
    companies = sorted({r.get('Company Name', '') for r in rows if r.get('Company Name')}, key=len, reverse=True)
    groups, seen = {}, set()
    for message in messages:
        if is_own_digest(message):
            continue
        subject = message.get('subject', '')
        sender = message.get('from', '')
        company = message.get('company', '')
        for content in (subject + ' ' + sender, message.get('body', '')):
            matches = [name for name in companies if len(normalize(name)) >= 3 and normalize(name) in normalize(content)]
            if not company and matches:
                company = matches[0]
        if not company:
            match = re.search(r'(?:applying to|application to|application for)\s+(.+?)[!.]?(?:$|\n)', subject, re.I)
            company = match[1].strip() if match else parseaddr(sender)[0] or parseaddr(sender)[1].split('@')[-1] or subject or 'Unknown company'
        company_key = normalize(company)
        thread = message.get('thread_id') or message.get('threadId') or normalize(subject)
        identity = message.get('id') or message.get('url') or (company_key, thread)
        if identity in seen:
            continue
        seen.add(identity)
        matches = match_application(dict(message, subject=subject, body=message.get('body', ''), **{'from':sender}), rows)
        reason = 'no matching row' if not matches else 'ambiguous role match'
        if len(matches) == 1:
            reason = 'already tracked' if matches[0].get('Status') not in ('Wishlist', 'Preparing') else 'manual override' if not application_update_allowed(matches[0]) else 'needs review'
        if reason == 'already tracked' or already_tracked(message, rows, matches):
            continue
        group = groups.setdefault(company_key, {'company':company, 'messages':[], 'reasons':set()})
        group['messages'].append(message)
        group['reasons'].add(reason)
    items = []
    for group in groups.values():
        count = len(group['messages'])
        reason = next(iter(group['reasons'])) if len(group['reasons']) == 1 else 'needs review'
        items.append(link(group['messages'][0].get('url', ''), group['company']) + f' — {count} confirmation email' + ('s' if count != 1 else '') + ', ' + reason)
    return items

def render(rows, report, today=None):
    today = today or clock.today()
    iso = today.isoformat()
    sections = []
    def section(title, items):
        if items:
            sections.append('<section><h2>' + e(title) + '</h2><ul>' + ''.join('<li>' + item + '</li>' for item in items) + '</ul></section>')
    if report.get('pipeline_incomplete'):
        section('Pipeline status', [link(report.get('pipeline_actions_url') or actions_url(), "Today's pipeline run didn't complete")])
    elif report.get('dry_run'):
        section('Pipeline status', ['Dry-run report — proposed changes only; no Notion writes.'])
    actions = [link(m.get('url', ''), m.get('subject', 'Email')) for m in report.get('actions', []) if message_kind(m, rows) == 'action']
    section('🔔 Action needed', actions)
    open_rows = [r for r in rows if r.get('Deadline Type') != 'Closed' and 'Closed?' not in r.get('Flags', [])]
    wishlist = [r for r in open_rows if r.get('Status') == 'Wishlist']
    lanes = {lane: [r for r in wishlist if r.get('Apply Lane') == lane] for lane in ('Auto', 'Review')}
    section('🚀 Apply batch', [f'<strong>{lane} ({len(group)})</strong><ul>' + ''.join('<li>' + line(r) + '</li>' for r in group) + '</ul>' for lane, group in lanes.items() if group])
    ready = [r for r in rows if r.get('Outreach Status') == 'Approved']
    section('📮 Outreach ready to send', [f'<strong>#{n} {e(r.get("Outreach Contact"))} · {e(r.get("Email"))}</strong><br>{line(r)}<pre>{e(r.get("Outreach Draft", "").split("---")[-1].strip())}</pre>' for n, r in enumerate(ready, 1)])
    followups = [r for r in rows if r.get('Outreach Status') in ('Sent', 'Followed up') and r.get('Outreach Sent') and r['Outreach Sent'][:10] <= (today - timedelta(days=7)).isoformat()]
    section('⏰ Follow-ups due', [line(r) + '<p>Hi ' + e(r.get('Outreach Contact') or '[Name]') + ', just following up on my note about the ' + e(r.get('Position')) + ' role.<br>If you think I could be a fit, would you be open to a quick chat? — Rayan</p>' for r in followups])
    ids = set(report.get('new_ids', []))
    new = [r for r in rows if r['id'] in ids or clock.date_of(r.get('created_time', '')) == today]
    section('🆕 New today', [f'<strong>{tier}</strong><ul>' + ''.join('<li>' + line(r) + ' · ' + e(r.get('Location')) + ' · ' + e(', '.join(r.get('Flags', []))) + '</li>' for r in new if r.get('Tier', '').startswith(tier) or r.get('Notes', '').startswith('[' + tier + ']')) + '</ul>' for tier in ('T1', 'T2') if any(r.get('Tier', '').startswith(tier) or r.get('Notes', '').startswith('[' + tier + ']') for r in new)])
    decision_flags = {'Custom resume', 'Grad window', '12-month', 'French', 'Essay questions'}
    def needs_decision(row):
        return bool(set(row.get('Flags', [])) & decision_flags) or 'term not stated' in row.get('Notes', '').casefold()
    human = sorted([r for r in wishlist if r.get('Apply Lane') not in ('Auto', 'Review') and needs_decision(r)], key=lambda r: r.get('created_time', ''))
    human_items = confirmation_items(report.get('confirmations', []), rows) + [line(r) + ' · ' + e(', '.join(r.get('Flags', []))) for r in human]
    section('🧑 Needs human', human_items[:10] + ([f'+{len(human_items)-10} more'] if len(human_items) > 10 else []))
    manual = [r for r in wishlist if r.get('Apply Lane') == 'Manual' and not needs_decision(r)
              and ('Account required' in r.get('Flags', []) or 'workday' in urlsplit(r.get('Website', '')).netloc.casefold())
              and not set(r.get('Flags', [])) - {'J-1 needed', 'Account required'}]
    sections.append('<section><h2>' + e(f'🛠 Manual apply ({len(manual)})') + '</h2></section>')
    section('📅 Deadlines in the next 7 days', [line(r) + ' · ' + e(r['Application Deadline']) for r in open_rows if iso <= r.get('Application Deadline', '')[:10] <= (today + timedelta(days=7)).isoformat()])
    counts = Counter(r.get('Status', 'Unknown') for r in rows)
    errors, skipped = errors_and_skips(report)
    health_counts = report.get('counts', {})
    source_lines = [e(name) + f' {values["kept"]}/{values["fresh48h"]}' for name, values in health_counts.get('source_counts', {}).items()]
    section('Pipeline counts', [e(k) + ': ' + str(v) for k, v in sorted(counts.items())] + ['Applied this week: ' + str(sum(bool(r.get('Date Applied')) and (today - timedelta(days=7)).isoformat() <= r['Date Applied'][:10] <= iso for r in rows)), f'Skipped by filters: {skipped}', 'Workday checks skipped: ' + str(health_counts.get('workday_checks_skipped', 0)), '403 checks skipped: ' + str(health_counts.get('forbidden_checks_skipped', 0))] + (['Deferred to next run (time budget): ' + e(', '.join(f'{k} {v}' for k, v in health_counts['deferred_by_time_budget'].items()))] if health_counts.get('deferred_by_time_budget') else []) + source_lines)
    section('⚠️ Run errors', [e(error) for error in errors])
    html = '<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><meta charset="utf-8"><title>Internship digest</title></head><body style="margin:0;padding:16px;font:15px/1.6 Arial,sans-serif;color:#17202a;max-width:720px"><style>h2{font-size:20px;margin-top:28px}li{margin:10px 0;overflow-wrap:anywhere}ul{padding-left:20px}pre{white-space:pre-wrap;font:inherit;background:#f4f6f8;padding:12px}a{color:#125ac4}</style><h1 style="font-size:24px">Internship digest</h1><p>' + e(today.strftime('%B %d, %Y')) + '</p>' + ''.join(sections) + '</body></html>'
    return subject(today, len(new), sum(map(len, lanes.values())), len(followups)), html
