import base64
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import getaddresses
import os
import re
import time
from pipeline.dedup import normalize
from pipeline.http import pace

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly', 'https://www.googleapis.com/auth/gmail.send']
DIGEST_EXCLUSION = '-subject:"Internship digest"'
APPLICATION_QUERY = 'newer_than:2d (subject:(application OR applying OR received) OR "thank you for applying" OR "we received your application") -category:promotions -category:social -unsubscribe ' + DIGEST_EXCLUSION
ACTION_QUERY = 'newer_than:2d (HackerRank OR CodeSignal OR "next steps" OR interview OR unfortunately) -category:promotions -unsubscribe ' + DIGEST_EXCLUSION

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
                messages.append({'id': item['id'], 'thread_id': raw.get('threadId', ''), 'subject': headers.get('subject', ''), 'from': headers.get('from', ''),
                    'to': headers.get('to', ''), 'body': '\n'.join(body) or raw.get('snippet', ''),
                    'date': datetime.fromtimestamp(int(raw['internalDate']) / 1000, timezone.utc).date().isoformat(),
                    'url': 'https://mail.google.com/mail/u/0/#all/' + item['id']})
            token = data.get('nextPageToken')
            if not token:
                return messages

    def send_digest(self, subject, html, dry_run=False):
        recipient = os.getenv('DIGEST_TO', '')
        addresses = getaddresses([recipient])
        if len(addresses) != 1 or addresses[0][1] != recipient or not re.fullmatch(r'[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+', recipient):
            raise ValueError('DIGEST_TO must be one plain email address')
        message = EmailMessage()
        message['To'] = recipient
        message['Subject'] = subject
        message.set_content('Your internship digest is available in the HTML part of this message.')
        message.add_alternative(html, subtype='html')
        if dry_run:
            print('Would send digest to DIGEST_TO:', subject)
            return
        self.execute(self.service.users().messages().send(userId='me', body={'raw': base64.urlsafe_b64encode(message.as_bytes()).decode()}))

def match_application(message, rows):
    content = normalize(message['subject'] + ' ' + message['body'])
    sender = normalize(message['from'])
    candidates = [r for r in rows if len(normalize(r.get('Company Name', ''))) >= 3
                  and (normalize(r['Company Name']) in content or normalize(r['Company Name']) in sender)]
    exact = [r for r in candidates if normalize(r.get('Position', '')) and normalize(r['Position']) in content]
    if exact:
        longest = max(len(normalize(r['Position'])) for r in exact)
        return [r for r in exact if len(normalize(r['Position'])) == longest]
    def tokens(value):
        words = re.findall(r'[a-z]+', value.lower())
        return { {'engineering':'engineer', 'applications':'application', 'systems':'system'}.get(w, w)
                 for w in words if w not in {'intern', 'internship', 'summer', 'winter', 'spring', 'fall', 'the', 'and', 'of', 'co', 'op', 'student'} }
    message_tokens = tokens(message['subject'] + ' ' + message['body'])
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

def application_update_allowed(row):
    return row.get('Status') in ('Wishlist', 'Preparing') and not re.search(
        r'\bnot\s+applied\b|\b(?:application\s+(?:(?:was|has been|is)\s+)?)?(?:dropped|withdrawn)\b',
        row.get('Notes', ''), re.I)

def detect(rows, notion, gmail, report):
    count = 0
    if gmail is None:
        report['errors'].append('Gmail application detection: not configured')
        return count
    actions = gmail.search(ACTION_QUERY)
    report['actions'].extend(actions)
    action_ids = {m['id'] for m in actions}
    for message in gmail.search(APPLICATION_QUERY):
        if message['id'] in action_ids:
            continue
        if not re.search(r'thank you for (?:applying|your application)|we (?:have )?received your application|application (?:was |has been )?(?:received|submitted)|thank you for your interest', message['subject'] + ' ' + message['body'], re.I):
            continue
        matches = match_application(message, rows)
        if len(matches) == 1 and application_update_allowed(matches[0]):
            row = matches[0]
            notion.update(row, {'Status': 'Applied', 'Date Applied': message['date'],
                'Notes': row.get('Notes', '') + ' · confirmed by email ' + message['date']})
            report.setdefault('applied_ids', []).append(row['id'])
            count += 1
        else:
            report['confirmations'].append(message)
    return count
