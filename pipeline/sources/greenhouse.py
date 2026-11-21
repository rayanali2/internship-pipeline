from pipeline.models import Job
from .common import date, text

URL = 'https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true'

def parse(payload, board):
    return [Job(j.get('company_name') or board, j['title'], j['location']['name'], j['absolute_url'], 'greenhouse', text(j.get('content', '')),
                date(j.get('first_published') or j.get('published_at')), f'greenhouse:{board}:{j["id"]}') for j in payload['jobs']]
