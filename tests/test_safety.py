from datetime import date
import pytest
from pipeline.notion import Notion
from pipeline.http import PoliteSession
from pipeline.healthcheck import run as health_run
from pipeline.gmail import Gmail, match_application
from pipeline.classify import classify

class FakeNotion:
    def __init__(self):
        self.updates = []
    def update(self, row, values):
        self.updates.append(values)
        row.update(values)

def test_schema_guard(caplog):
    notion = Notion.__new__(Notion)
    notion.schema = {'Status': {'type':'status', 'status':{'options':[{'name':'Wishlist'}]}}, 'Flags':{'type':'multi_select', 'multi_select':{'options':[{'name':'Closed?'}]}}, 'Notes':{'type':'rich_text'}}
    payload = notion.encode({'Status':'Made up', 'Flags':['Closed?', 'Unknown'], 'Missing':'x', 'Notes':'abc'})
    assert 'Status' not in payload and 'Missing' not in payload
    assert payload['Flags']['multi_select'] == [{'name':'Closed?'}]
    assert 'Skipping unknown' in caplog.text
    with pytest.raises(ValueError, match='read-only'):
        notion.encode({'Apply Lane':'Auto'})

def test_dry_run_never_requests():
    notion = Notion.__new__(Notion)
    notion.dry_run, notion.proposals = True, []
    notion.schema = {'Notes': {'type':'rich_text'}}
    notion.call = lambda *a, **k: pytest.fail('dry run attempted API write')
    row = notion.create({'Notes':'new'})
    notion.update(row, {'Notes':'updated'})
    assert len(notion.proposals) == 2

@pytest.mark.parametrize('url', ['https://jobright.ai/jobs/info/1', 'https://jobright.ai/swan/jobs', 'https://api.jobright.ai/jobs', 'http://example.com', 'https://127.0.0.1/private'])
def test_blocked_http(url):
    with pytest.raises(ValueError):
        PoliteSession().get(url)

def test_health_applied_untouched_and_expired():
    notion = FakeNotion()
    rows = [{'Status':'Applied','Application Deadline':'2020-01-01'}, {'Status':'Wishlist','Application Deadline':'2020-01-01','Flags':[]}]
    assert health_run(rows, notion, None, [], []) == 1
    assert rows[0]['Status'] == 'Applied' and 'Deadline Type' not in rows[0]
    assert rows[1]['Deadline Type'] == 'Closed'

def test_gmail_ambiguous():
    rows = [{'Status':'Wishlist', 'Company Name':'Lyft', 'Position':'Backend Intern'}, {'Status':'Preparing', 'Company Name':'Lyft', 'Position':'AI Intern'}]
    email = {'subject':'Lyft application received', 'body':'Thank you', 'from':'jobs@lyft.com'}
    assert len(match_application(email, rows)) == 2
    email['body'] = 'Backend Intern'
    assert match_application(email, rows) == [rows[0]]

def test_recipient_guard(monkeypatch):
    gmail = Gmail.__new__(Gmail)
    gmail.service = None
    monkeypatch.setenv('DIGEST_TO', 'me@example.com,other@example.com')
    with pytest.raises(ValueError, match='one plain email'):
        gmail.send_digest('test', '<p>test</p>')
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    gmail.send_digest('test', '<p>test</p>', dry_run=True)

def test_classify_missing_and_empty(monkeypatch):
    from pipeline.models import Job
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.setenv('LLM_PROVIDER', 'gemini')
    assert classify([]) == []
    result = classify([Job('A','B','Canada','https://example.com','test')])[0]
    assert result['fit_note'] == 'auto-classified' and result['established'] is None
    with pytest.raises(ValueError, match='maximum'):
        classify([None] * 16)
