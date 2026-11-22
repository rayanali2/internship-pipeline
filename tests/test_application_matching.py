from types import SimpleNamespace
import pytest
from pipeline.gmail import match_application, detect, application_update_allowed
from pipeline.run import empty_report

def message(role):
    return {'subject':'Acme application received', 'body':'Thank you for applying for '+role,
            'from':'jobs@acme.example','id':'email','date':'2026-11-20'}

def row(title, status='Wishlist', notes=''):
    return {'Company Name':'Acme','Position':title,'Status':status,'Notes':notes,'id':title}

def test_best_role_across_all_statuses_does_not_reassign():
    rows = [row('Machine Learning Engineering Intern'),row('AI Software Systems Co-op Intern','Applied')]
    email = message('FY27 Intern - AI Software Systems Co-op - Canada (4 months)')
    assert match_application(email,rows) == [rows[1]]
    assert not application_update_allowed(rows[1])

@pytest.mark.parametrize('notes', ['Not applied — chose another role', 'Application was dropped on Nov 19', 'application withdrawn', 'Application has been withdrawn'])
def test_manual_override_silently_skips_confirmation(notes):
    rows = [row('Machine Learning Engineering Intern',notes=notes)]
    email = message('Machine Learning Engineering Intern')
    mailbox = SimpleNamespace(search=lambda query: [] if 'HackerRank' in query else [email])
    notion = SimpleNamespace(update=lambda *a: pytest.fail('Manual override was overwritten'))
    report = empty_report()
    assert detect(rows,notion,mailbox,report) == 0
    assert report['confirmations'] == []

def test_generic_engineering_keyword_not_confident():
    assert match_application(message('Software Engineering Intern'),[row('Machine Learning Engineering Intern')]) == []

def test_confident_wishlist_role_can_update():
    rows = [row('Backend Intern'),row('AI Intern','Applied')]
    email = message('Backend Intern')
    assert match_application(email,rows) == [rows[0]]
    assert application_update_allowed(rows[0])

def test_ambiguous_and_empty():
    assert match_application(message('Internship'),[]) == []
    rows = [row('AI Intern'),row('Backend Intern')]
    assert match_application(message('Internship'),rows) == rows
