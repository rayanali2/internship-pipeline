from pipeline.models import Job
from .common import date, text

URL = 'https://api.lever.co/v0/postings/{}?mode=json'

def parse(payload, board):
    return [Job(board, j['text'], j['categories'].get('location', ''), j.get('applyUrl') or j['hostedUrl'], 'lever',
                text(j.get('description', '') + ' '.join(x.get('content', '') for x in j.get('lists', []))),
                date(j.get('createdAt')), f'lever:{board}:{j["id"]}') for j in payload]
