"""Public-only, paced curl verification; saves evidence and parser fixtures."""
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEEDS = {
    'simplify_json': 'SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json',
    'simplify': 'SimplifyJobs/Summer2027-Internships/dev/README.md',
    'canadian': 'negarprh/Canadian-Tech-Internships-2027/main/README.md',
    'vanshb03': 'vanshb03/Summer2027-Internships/dev/README.md',
    'speedyapply': 'speedyapply/2027-SWE-College-Jobs/main/README.md',
    'zapply': 'zapplyjobs/Internships-2027/main/README.md',
    'zapply_canada': 'zapplyjobs/Canada-Internships-2027/main/README.md',
    'zapply_ml': 'zapplyjobs/awesome-ml-internships-2027/main/README.md',
}
for kind in ['Software-Engineer', 'Product-Management', 'Data-Analysis']:
    for year in [2027, 2026]:
        FEEDS[f'jobright_{kind}_{year}'] = f'jobright-ai/{year}-{kind}-Internship/master/README.md'
BOARDS = {
    'greenhouse': 'lyft roblox databricks cloudflare coinbase affirm doordashusa addepar1 mongodb pinterest airbnb xai towerresearchcapital workstream'.split(),
    'ashby': 'notion decagon telus-digital cohere'.split(),
    'lever': ['palantir', 'matchgroup'],
}
TEMPLATES = {
    'greenhouse': 'https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true',
    'ashby': 'https://api.ashbyhq.com/posting-api/job-board/{}',
    'lever': 'https://api.lever.co/v0/postings/{}?mode=json',
}

def fetch(name, url):
    path = ROOT / 'artifacts' / (name + '.txt')
    result = subprocess.run(['curl', '-sS', '--max-time', '60', '-A', 'InternshipPipeline/1.0 (public internship tracker)', '-o', str(path), '-w', '%{http_code}', url], capture_output=True, text=True)
    code = result.stdout
    print(code, name, url, flush=True)
    time.sleep(1.05)
    return {'name': name, 'url': url, 'status': code}

if __name__ == '__main__':
    (ROOT / 'artifacts').mkdir(exist_ok=True)
    results = []
    for name, path in FEEDS.items():
        item = fetch(name, 'https://raw.githubusercontent.com/' + path)
        results.append(item)
        if item['status'] == '404' and name.startswith('zapply'):
            for branch in ['master', 'dev']:
                results.append(fetch(name + '_' + branch, 'https://raw.githubusercontent.com/' + path.replace('/main/', f'/{branch}/')))
    for kind, boards in BOARDS.items():
        for board in boards:
            results.append(fetch(kind + '_' + board, TEMPLATES[kind].format(board)))
    (ROOT / 'artifacts' / 'source-verification.json').write_text(json.dumps(results, indent=2))
