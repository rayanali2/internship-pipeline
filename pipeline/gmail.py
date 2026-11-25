import base64
from datetime import datetime, time, timedelta
from email.message import EmailMessage
from email.utils import getaddresses
import os
import re
import unicodedata
from pipeline.dedup import normalize
from pipeline.http import pace
from pipeline import clock

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly', 'https://www.googleapis.com/auth/gmail.send']
DIGEST_EXCLUSION = '-subject:"Internship digest"'
APPLICATION_QUERY = 'newer_than:2d (subject:(application OR applying OR received) OR "thank you for applying" OR "we received your application") -category:promotions -category:social -unsubscribe ' + DIGEST_EXCLUSION
ACTION_QUERY = 'newer_than:2d (HackerRank OR CodeSignal OR Codility OR "next steps" OR interview OR unfortunately OR "not moving forward" OR subject:re OR recruiter OR "talent acquisition") -in:sent -category:promotions -unsubscribe ' + DIGEST_EXCLUSION

def is_own_digest(message):
    if not message.get('subject', '').lstrip().casefold().startswith('internship digest'):
        return False
    own = {address.casefold() for _, address in getaddresses([os.getenv('DIGEST_TO', '')]) if address}
    addresses = {address.casefold() for _, address in getaddresses([message.get('from', ''), message.get('to', '')]) if address}
    return bool(own & addresses)

class Gmail:
    def __init__(self):
        names = ['GMAIL_CLIENT_ID', 'GMAIL_CLIENT_SECRET', 'GMAIL_REFRESH_TOKEN']
        if not all(os.getenv(n) for n in names):
            raise ValueError('Gmail not configured')
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        credentials = Credentials(None, refresh_token=os.environ[names[2]], token_uri='https://oauth2.googleapis.com/token',
            client_id=os.environ[names[0]], client_secret=os.environ[names[1]], scopes=SCOPES)
        self.service = build('gmail', 'v1', credentials=credentials, cache_discovery=False)
        self.last = 0

    def execute(self, request):
        pace('gmail.googleapis.com')
        request.headers['user-agent'] = 'InternshipPipeline/1.0 (personal Gmail internship tracker)'
        return request.execute(num_retries=0)

    def search(self, query):
        if DIGEST_EXCLUSION not in query:
            query += ' ' + DIGEST_EXCLUSION
        messages, token = [], None
        while True:
            data = self.execute(self.service.users().messages().list(userId='me', q=query, pageToken=token, maxResults=100))
            for item in data.get('messages', []):
                raw = self.execute(self.service.users().messages().get(userId='me', id=item['id'], format='full'))
                headers = {h['name'].lower(): h['value'] for h in raw['payload'].get('headers', [])}
                if is_own_digest(headers):
                    continue
                body = []
                def walk(part):
                    if part.get('mimeType') == 'text/plain' and part.get('body', {}).get('data'):
                        body.append(base64.urlsafe_b64decode(part['body']['data'] + '===').decode('utf-8', 'replace'))
                    for child in part.get('parts', []):
                        walk(child)
                walk(raw['payload'])
                messages.append({'id': item['id'], 'thread_id': raw.get('threadId', ''), 'labels':raw.get('labelIds', []), 'subject': headers.get('subject', ''), 'from': headers.get('from', ''),
                    'to': headers.get('to', ''), 'in_reply_to': headers.get('in-reply-to', ''), 'body': '\n'.join(body) or raw.get('snippet', ''),
                    'date': datetime.fromtimestamp(int(raw['internalDate']) / 1000, clock.TORONTO).date().isoformat(),
                    'url': 'https://mail.google.com/mail/u/0/#all/' + item['id']})
            token = data.get('nextPageToken')
            if not token:
                return messages

    def digest_sent_today(self, now=None):
        today = clock.today(now)
        start = datetime.combine(today, time.min, clock.TORONTO)
        end = start + timedelta(days=1)
        query = f'in:sent subject:"Internship digest" after:{int(start.timestamp()) - 1} before:{int(end.timestamp())}'
        recipient = os.getenv('DIGEST_TO', '').casefold()
        if not recipient:
            raise ValueError('DIGEST_TO not configured')
        token = None
        while True:
            data = self.execute(self.service.users().messages().list(userId='me', q=query, pageToken=token, maxResults=100))
            for item in data.get('messages', []):
                raw = self.execute(self.service.users().messages().get(userId='me', id=item['id'], format='metadata', metadataHeaders=['Subject', 'To']))
                headers = {h['name'].lower():h['value'] for h in raw['payload'].get('headers', [])}
                recipients = {address.casefold() for _, address in getaddresses([headers.get('to', '')])}
                sent_date = datetime.fromtimestamp(int(raw['internalDate']) / 1000, clock.TORONTO).date()
                if ('SENT' in raw.get('labelIds', []) and sent_date == today and recipients == {recipient}
                        and headers.get('subject', '').startswith(f'Internship digest · {today:%b %d} ·')):
                    return True
            token = data.get('nextPageToken')
            if not token:
                return False

    def send_digest(self, subject, html, dry_run=False):
        recipient = os.getenv('DIGEST_TO', '')
        addresses = getaddresses([recipient])
        if len(addresses) != 1 or addresses[0][1] != recipient or not re.fullmatch(r'[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+', recipient):
            raise ValueError('DIGEST_TO must be one plain email address')
        if not dry_run and self.digest_sent_today():
            print('Skipping digest: today\'s digest was already sent (America/Toronto).')
            return
        message = EmailMessage()
        message['To'] = recipient
        message['Subject'] = subject
        message.set_content('Your internship digest is available in the HTML part of this message.')
        message.add_alternative(html, subtype='html')
        if dry_run:
            print('Would send digest to DIGEST_TO:', subject)
            return
        self.execute(self.service.users().messages().send(userId='me', body={'raw': base64.urlsafe_b64encode(message.as_bytes()).decode()}))

def company_rows(message, rows):
    content = ' '.join(message.get(field, '') for field in ('subject', 'body', 'from'))
    content = unicodedata.normalize('NFKD', content).encode('ascii', 'ignore').decode().casefold()
    def matches(row):
        name = normalize(row.get('Company Name', ''))
        return len(name) >= 3 and re.search(r'(?<![a-z0-9])' + r'[\W_]*'.join(name) + r'(?![a-z0-9])', content)
    return [r for r in rows if matches(r)]

def match_application(message, rows):
    content = normalize(message.get('subject', '') + ' ' + message.get('body', ''))
    candidates = company_rows(message, rows)
    exact = [r for r in candidates if normalize(r.get('Position', '')) and normalize(r['Position']) in content]
    if exact:
        longest = max(len(normalize(r['Position'])) for r in exact)
        return [r for r in exact if len(normalize(r['Position'])) == longest]
    def tokens(value):
        words = re.findall(r'[a-z]+', value.lower())
        return { {'engineering':'engineer', 'applications':'application', 'systems':'system'}.get(w, w)
                 for w in words if w not in {'intern', 'internship', 'summer', 'winter', 'spring', 'fall', 'the', 'and', 'of', 'co', 'op', 'student'} }
    message_tokens = tokens(message.get('subject', '') + ' ' + message.get('body', ''))
    ranked = []
    for row in candidates:
        title_tokens = tokens(row.get('Position', ''))
        hits = title_tokens & message_tokens
        if len(hits) >= 2 and hits - {'software', 'engineer', 'developer', 'technical'}:
            ranked.append((len(hits) / len(title_tokens), row))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    if ranked and ranked[0][0] >= .85 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .2):
        return [ranked[0][1]]
    return candidates if len(candidates) > 1 else []

def manual_override(row):
    return bool(re.search(
        r'\bnot\s+applied\b|\b(?:application\s+(?:(?:was|has been|is)\s+)?)?(?:dropped|withdrawn)\b',
        row.get('Notes', ''), re.I))

def application_update_allowed(row):
    return row.get('Status') in ('Wishlist', 'Preparing') and not manual_override(row)

def message_kind(message, rows):
    content = message.get('subject', '') + ' ' + message.get('body', '')
    senders = {address.casefold() for _, address in getaddresses([message.get('from', '')]) if address}
    own = {address.casefold() for _, address in getaddresses([os.getenv('DIGEST_TO', '')]) if address}
    if 'SENT' in message.get('labels', []) or senders & own:
        return 'ignore'
    if is_own_digest(message) or re.search(r'\b(?:security|verification|authentication|one[- ]time)[\s-]+(?:code|passcode)\b', content, re.I):
        return 'ignore'
    confirmation = re.search(r'thank you for (?:applying|your application)|we (?:have )?received your application|application (?:was |has been )?(?:received|submitted)|thank you for your interest|application confirmation', content, re.I)
    if re.search(r'\bunfortunately\b|\bnot moving forward\b', content, re.I):
        return 'rejection'
    if confirmation:
        return 'confirmation'
    assessment = re.search(r'\bOA\b|online assessment', content, re.I) or (re.search(r'HackerRank|CodeSignal|Codility', content, re.I) and re.search(r'assessment|\btest\b|challenge|invitation|invite|complete|exam', content, re.I))
    if assessment or re.search(r'(?:schedule|scheduling|book|availability|invitation|invite).{0,60}interview|interview.{0,60}(?:schedule|scheduling|book|availability|invitation|invite)', content, re.I | re.S):
        return 'action'
    known_contact = any(r.get('Email', '').casefold() in senders and r.get('Outreach Status') in ('Sent', 'Followed up', 'Replied') for r in rows)
    reply = message.get('in_reply_to') or re.match(r'^\s*re:', message.get('subject', ''), re.I)
    if known_contact or (reply and re.search(r'recruiter|recruitment|talent acquisition', content + ' ' + message.get('from', ''), re.I)):
        return 'action'
    return 'ignore'

def already_tracked(message, rows, matches=None):
    matches = match_application(message, rows) if matches is None else matches
    applied_plus = {'Applied', 'OA', 'Interview', 'Offer', 'Rejected', 'Accepted'}
    company = company_rows(message, rows)
    if len(matches) == 1 and manual_override(matches[0]):
        return True
    if any(r.get('Status') in applied_plus and match_application(message, [r]) for r in company):
        return True
    if matches and all(r.get('Status') in applied_plus for r in matches):
        return True
    if any(r.get('Status') in applied_plus for r in company) and not any(r.get('Status') in ('Wishlist', 'Preparing') for r in company):
        return True
    return False

def confirmation_needed(message, rows):
    matches = match_application(message, rows)
    return not already_tracked(message, rows, matches) and (len(matches) != 1 or not application_update_allowed(matches[0]))

def scan_messages(mailbox):
    messages, seen = [], set()
    for message in mailbox.search(APPLICATION_QUERY) + mailbox.search(ACTION_QUERY):
        key = message.get('id') or (message.get('subject'), message.get('from'), message.get('body'))
        if key not in seen:
            seen.add(key)
            messages.append(message)
    return messages

def detect(rows, notion, gmail, report):
    count = 0
    if gmail is None:
        report['errors'].append('Gmail application detection: not configured')
        return count
    for message in scan_messages(gmail):
        kind = message_kind(message, rows)
        if kind == 'action':
            report['actions'].append(message)
            continue
        if kind not in ('confirmation', 'rejection'):
            continue
        matches = match_application(message, rows)
        if kind == 'rejection':
            matches = match_application(message, [r for r in rows if r.get('Status') == 'Applied'])
            if len(matches) == 1:
                row = matches[0]
                notion.update(row, {'Status':'Rejected'}, rejection_message=message)
                report.setdefault('status_changes', []).append({'row_id':row['id'], 'company':row.get('Company Name'), 'position':row.get('Position'), 'from':'Applied', 'to':'Rejected', 'email_id':message.get('id'), 'date':message.get('date')})
                report['counts']['rejections'] = report['counts'].get('rejections', 0) + 1
            continue
        if already_tracked(message, rows, matches):
            report.setdefault('confirmation_checks', []).append({'email_id':message.get('id'),
                'companies':sorted({r.get('Company Name', '') for r in company_rows(message, rows)}),
                'decision':'already tracked'})
            continue
        if len(matches) == 1 and application_update_allowed(matches[0]):
            row = matches[0]
            notion.update(row, {'Status': 'Applied', 'Date Applied': message['date'],
                'Notes': row.get('Notes', '') + ' · confirmed by email ' + message['date']})
            report.setdefault('applied_ids', []).append(row['id'])
            count += 1
        elif confirmation_needed(message, rows):
            report['confirmations'].append(message)
    return count
