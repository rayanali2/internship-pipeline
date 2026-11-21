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
APPLICATION_QUERY = 'newer_than:2d (subject:(application OR applying OR received) OR "thank you for applying" OR "we received your application") -category:promotions -category:social -unsubscribe'
ACTION_QUERY = 'newer_than:2d (HackerRank OR CodeSignal OR "next steps" OR interview OR unfortunately) -category:promotions -unsubscribe'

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
        messages, token = [], None
        while True:
            data = self.execute(self.service.users().messages().list(userId='me', q=query, pageToken=token, maxResults=100))
            for item in data.get('messages', []):
                raw = self.execute(self.service.users().messages().get(userId='me', id=item['id'], format='full'))
                headers = {h['name'].lower(): h['value'] for h in raw['payload'].get('headers', [])}
                body = []
                def walk(part):
                    if part.get('mimeType') == 'text/plain' and part.get('body', {}).get('data'):
                        body.append(base64.urlsafe_b64decode(part['body']['data'] + '===').decode('utf-8', 'replace'))
                    for child in part.get('parts', []):
                        walk(child)
                walk(raw['payload'])
                messages.append({'id': item['id'], 'subject': headers.get('subject', ''), 'from': headers.get('from', ''),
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
    candidates = [r for r in rows if r.get('Status') in ('Wishlist', 'Preparing')
                  and len(normalize(r.get('Company Name', ''))) >= 3
                  and (normalize(r['Company Name']) in content or normalize(r['Company Name']) in sender)]
    if len(candidates) <= 1:
        if not candidates:
            return []
        tokens = set(re.findall(r'[a-z]+', candidates[0].get('Position', '').lower())) - {'intern', 'internship', 'summer', 'the', 'and', 'of', 'co', 'op'}
        message_tokens = set(re.findall(r'[a-z]+', (message['subject'] + ' ' + message['body']).lower()))
        return candidates if tokens & message_tokens else []
    exact = [r for r in candidates if normalize(r.get('Position', '')) in content]
    return exact if len(exact) == 1 else candidates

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
        if len(matches) == 1:
            row = matches[0]
            notion.update(row, {'Status': 'Applied', 'Date Applied': message['date'],
                'Notes': row.get('Notes', '') + ' · confirmed by email ' + message['date']})
            report.setdefault('applied_ids', []).append(row['id'])
            count += 1
        else:
            report['confirmations'].append(message)
    return count
