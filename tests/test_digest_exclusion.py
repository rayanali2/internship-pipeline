from types import SimpleNamespace
import pytest
from pipeline.digest import render, confirmation_items
from pipeline.gmail import Gmail, is_own_digest, ACTION_QUERY, APPLICATION_QUERY, DIGEST_EXCLUSION

@pytest.mark.parametrize('sender,recipient,subject,expected', [
    ('Self <ME@example.com>','me@example.com','Internship digest · Nov 21',True),
    ('me@example.com','elsewhere@example.com','Internship digest · Nov 21',True),
    ('elsewhere@example.com','me@example.com','Internship digest · Nov 21',True),
    ('me@example.com','me@example.com','Interview invitation',False),
    ('other@example.com','elsewhere@example.com','Internship digest · Nov 21',False),
    ('','','Internship digest · Nov 21',False),
    ('me@example.com','me@example.com','',False),
])
def test_own_digest_detection(monkeypatch,sender,recipient,subject,expected):
    monkeypatch.setenv('DIGEST_TO','me@example.com')
    assert is_own_digest({'from':sender,'to':recipient,'subject':subject}) is expected

def test_queries_and_search_defense(monkeypatch):
    monkeypatch.setenv('DIGEST_TO','me@example.com')
    assert DIGEST_EXCLUSION in ACTION_QUERY and DIGEST_EXCLUSION in APPLICATION_QUERY
    queries=[]
    messages=SimpleNamespace(list=lambda **kwargs: queries.append(kwargs['q']) or ('list',None),get=lambda **kwargs:('get',kwargs['id']))
    mailbox=Gmail.__new__(Gmail)
    mailbox.service=SimpleNamespace(users=lambda:SimpleNamespace(messages=lambda:messages))
    def execute(request):
        if request[0]=='list':return {'messages':[{'id':'digest'},{'id':'interview'}]}
        subject='Internship digest · Nov 21' if request[1]=='digest' else 'Interview invitation'
        return {'payload':{'headers':[{'name':'Subject','value':subject},{'name':'From','value':'me@example.com'},{'name':'To','value':'me@example.com'}]},'internalDate':'1795219200000'}
    mailbox.execute=execute
    assert [m['id'] for m in mailbox.search('in:inbox newer_than:2d')]==['interview']
    assert queries==['in:inbox newer_than:2d '+DIGEST_EXCLUSION]

def test_stored_report_digests_excluded_without_losing_real_signals(monkeypatch):
    monkeypatch.setenv('DIGEST_TO','me@example.com')
    own={'id':'digest','subject':'Internship digest · Nov 21','from':'me@example.com','to':'me@example.com'}
    real={'id':'interview','subject':'Interview invitation','from':'jobs@example.com','to':'me@example.com'}
    _,html=render([],{'actions':[own,real],'confirmations':[own]})
    assert 'Interview invitation' in html and 'Internship digest · Nov 21' not in html
    assert 'Needs human' not in html
    assert confirmation_items([own],[])==[]

def test_missing_identity_does_not_guess(monkeypatch):
    monkeypatch.delenv('DIGEST_TO',raising=False)
    assert not is_own_digest({'subject':'Internship digest','from':'me@example.com','to':'me@example.com'})
