from collections import Counter
from datetime import date, timedelta
from html import escape
from urllib.parse import urlsplit

def subject(today, new, to_apply, followups):
    return f'Internship digest · {today:%b %d} · {new} new · {to_apply} to apply · {followups} follow-ups'

def e(value):
    return escape(str(value or ''))

def link(url, label):
    safe = url if urlsplit(url or '').scheme in ('http', 'https') else '#'
    return f'<a href="{e(safe)}">{e(label)}</a>'

def line(row):
    return f'{e(row.get("Company Name"))} — {link(row.get("Website", ""), row.get("Position"))} · {e(row.get("Resume Variant"))}'

def render(rows, report, today=None):
    today = today or date.today()
    iso = today.isoformat()
    sections = []
    def section(title, items):
        if items:
            sections.append('<section><h2>' + e(title) + '</h2><ul>' + ''.join('<li>' + item + '</li>' for item in items) + '</ul></section>')
    actions = [link(m.get('url', ''), m.get('subject', 'Email')) for m in report.get('actions', [])]
    section('🔔 Action needed', actions)
    wishlist = [r for r in rows if r.get('Status') == 'Wishlist']
    lanes = {lane: [r for r in wishlist if r.get('Apply Lane') == lane] for lane in ('Auto', 'Review')}
    section('🚀 Apply batch', [f'<strong>{lane} ({len(group)})</strong><ul>' + ''.join('<li>' + line(r) + '</li>' for r in group) + '</ul>' for lane, group in lanes.items() if group])
    ready = [r for r in rows if r.get('Outreach Status') == 'Approved']
    section('📮 Outreach ready to send', [f'<strong>#{n} {e(r.get("Outreach Contact"))} · {e(r.get("Email"))}</strong><br>{line(r)}<pre>{e(r.get("Outreach Draft", "").split("---")[-1].strip())}</pre>' for n, r in enumerate(ready, 1)])
    followups = [r for r in rows if r.get('Outreach Status') in ('Sent', 'Followed up') and r.get('Outreach Sent') and r['Outreach Sent'][:10] <= (today - timedelta(days=7)).isoformat()]
    section('⏰ Follow-ups due', [line(r) + '<p>Hi ' + e(r.get('Outreach Contact') or '[Name]') + ', just following up on my note about the ' + e(r.get('Position')) + ' role.<br>If you think I could be a fit, would you be open to a quick chat? — Rayan</p>' for r in followups])
    ids = set(report.get('new_ids', []))
    new = [r for r in rows if r['id'] in ids or r.get('created_time', '')[:10] == iso]
    section('🆕 New today', [f'<strong>{tier}</strong><ul>' + ''.join('<li>' + line(r) + ' · ' + e(r.get('Location')) + ' · ' + e(', '.join(r.get('Flags', []))) + '</li>' for r in new if r.get('Tier', '').startswith(tier) or r.get('Notes', '').startswith('[' + tier + ']')) + '</ul>' for tier in ('T1', 'T2') if any(r.get('Tier', '').startswith(tier) or r.get('Notes', '').startswith('[' + tier + ']') for r in new)])
    human = sorted([r for r in wishlist if r.get('Apply Lane') == 'Manual' or r.get('Flags') or '⚠️' in r.get('Notes', '')], key=lambda r: r.get('created_time', ''))[:15]
    section('🧑 Needs human', [line(r) + ' · ' + e(', '.join(r.get('Flags', []))) for r in human] + ['Needs confirmation: ' + link(m.get('url', ''), m.get('subject')) for m in report.get('confirmations', [])])
    section('📅 Deadlines in the next 7 days', [line(r) + ' · ' + e(r['Application Deadline']) for r in rows if r.get('Deadline Type') != 'Closed' and iso <= r.get('Application Deadline', '')[:10] <= (today + timedelta(days=7)).isoformat()])
    counts = Counter(r.get('Status', 'Unknown') for r in rows)
    section('Pipeline counts', [e(k) + ': ' + str(v) for k, v in sorted(counts.items())] + ['Applied this week: ' + str(sum(bool(r.get('Date Applied')) and (today - timedelta(days=7)).isoformat() <= r['Date Applied'][:10] <= iso for r in rows))])
    section('⚠️ Run errors', [e(error) for error in report.get('errors', [])])
    html = '<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><meta charset="utf-8"><title>Internship digest</title></head><body style="margin:0;padding:16px;font:15px/1.6 Arial,sans-serif;color:#17202a;max-width:720px"><style>h2{font-size:20px;margin-top:28px}li{margin:10px 0;overflow-wrap:anywhere}ul{padding-left:20px}pre{white-space:pre-wrap;font:inherit;background:#f4f6f8;padding:12px}a{color:#125ac4}</style><h1 style="font-size:24px">Internship digest</h1><p>' + e(today.strftime('%B %d, %Y')) + '</p>' + ''.join(sections) + '</body></html>'
    return subject(today, len(new), sum(map(len, lanes.values())), len(followups)), html
