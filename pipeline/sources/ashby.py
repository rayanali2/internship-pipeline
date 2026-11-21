from pipeline.models import Job
from .common import date, text

URL = 'https://api.ashbyhq.com/posting-api/job-board/{}'

def parse(payload, board):
    return [Job(board, j['title'], ', '.join([j['location'], j.get('address', {}).get('postalAddress', {}).get('addressCountry', '')]),
                j.get('applyUrl') or j['jobUrl'], 'ashby', text(j.get('descriptionHtml', '')), date(j.get('publishedAt')),
                f'ashby:{board}:{j["id"]}', active=j.get('isListed', True)) for j in payload['jobs']]
