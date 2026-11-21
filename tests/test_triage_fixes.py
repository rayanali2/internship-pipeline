from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest
import requests
from bs4 import BeautifulSoup

from pipeline.classify import PROMPT, strip_sponsorship_caveats
from pipeline.config import load
from pipeline.digest import confirmation_items, render
from pipeline.gmail import ACTION_QUERY, APPLICATION_QUERY, confirmation_needed, detect, message_kind
from pipeline.healthcheck import run as health_run
from pipeline.models import Job
from pipeline.notion import Notion
from pipeline.outreach import run as outreach_run
from pipeline.run import empty_report, proposed, execute


def row(status='Wishlist', **values):
    return dict({'id':'role', 'Company Name':'Acme', 'Position':'Backend Intern',
                 'Status':status, 'Notes':'', 'Flags':[], 'Apply Lane':'Review'}, **values)


def email(subject='Application confirmation', body='Acme Backend Intern', **values):
    return dict({'id':'email', 'subject':subject, 'body':body, 'from':'jobs@acme.example',
                 'date':'2026-11-21', 'url':'https://mail.google.com/email'}, **values)


@pytest.fixture
def notion():
    client = Notion.__new__(Notion)
    client.dry_run, client.proposals = True, []
    client.schema = {
        'Status':{'type':'status', 'status':{'options':[{'name':value} for value in ('Wishlist', 'Preparing', 'Applied', 'Rejected')]}},
        'Apply Lane':{'type':'select', 'select':{'options':[{'name':value} for value in ('Auto', 'Review', 'Manual')]}},
        'Flags':{'type':'multi_select', 'multi_select':{'options':[{'name':'Closed?'}]}},
        'Deadline Type':{'type':'select', 'select':{'options':[{'name':'Closed'}]}},
        'Notes':{'type':'rich_text'}, 'Date Applied':{'type':'date'}, 'Last Checked':{'type':'date'},
    }
    client.call = lambda *args, **kwargs: pytest.fail('Unit test attempted a Notion write')
    return client


def run_detect(rows, notion, message):
    mailbox = SimpleNamespace(search=lambda query: [message])
    report = empty_report()
    count = detect(rows, notion, mailbox, report)
    return count, report


@pytest.mark.parametrize('status', ['Applied', 'OA', 'Interview', 'Offer', 'Rejected', 'Accepted'])
def test_applied_plus_confirmation_silently_skipped_even_with_another_wishlist(status, notion):
    rows = [row(status), row(Position='Data Intern', id='other')]
    count, report = run_detect(rows, notion, email())
    assert count == 0 and not notion.proposals
    assert report['confirmations'] == report['actions'] == []
    assert not confirmation_needed(email(), rows)


def test_company_only_applied_plus_silently_skipped_without_role_match(notion):
    rows = [row('Applied'), row('Interview', Position='Data Intern', id='other')]
    message = email(body='Acme thanks you')
    _, report = run_detect(rows, notion, message)
    assert report['confirmations'] == report['actions'] == [] and not notion.proposals
    assert not confirmation_needed(message, rows)


@pytest.mark.parametrize('notes', ['', 'Not applied — this application was dropped'])
def test_unresolved_eligible_confirmation_still_needs_review(notes, notion):
    target = row(Notes=notes)
    rows = [target] if notes else [target, row('Applied', id='other', Position='Data Intern')]
    message = email(body='Acme Backend Intern' if notes else 'Acme thanks you')
    _, report = run_detect(rows, notion, message)
    assert report['confirmations'] == [message] and not notion.proposals


@pytest.mark.parametrize('code', ['security code', 'verification code', 'security-code', 'verification-code'])
def test_code_emails_ignored_before_confirmation_or_action_detection(code, notion):
    message = email('Application received — HackerRank', 'Acme Backend Intern: your ' + code + ' is 123456')
    _, report = run_detect([row()], notion, message)
    assert report['actions'] == report['confirmations'] == [] and not notion.proposals


def test_confirmation_precedes_oa_and_interview_action_keywords_and_dedupes_queries(notion):
    target = row()
    message = email(body='Thank you for applying to Acme Backend Intern. HackerRank interview scheduling follows.')
    count, report = run_detect([target], notion, message)
    assert count == 1 and target['Status'] == 'Applied'
    assert len(notion.proposals) == 1 and report['applied_ids'] == ['role']
    assert report['actions'] == report['confirmations'] == []


@pytest.mark.parametrize('phrase', ['Unfortunately', 'We are not moving forward'])
def test_unique_applied_rejection_updates_and_is_logged_not_actionable(phrase, notion):
    target = row('Applied')
    message = email('Acme application update', phrase + ' with Acme Backend Intern. Thank you for your interest. HackerRank.')
    count, report = run_detect([target], notion, message)
    assert count == 0 and target['Status'] == 'Rejected'
    assert len(notion.proposals) == 1 and report['counts']['rejections'] == 1
    assert report['status_changes'] == [{'row_id':'role', 'company':'Acme', 'position':'Backend Intern',
                                        'from':'Applied', 'to':'Rejected', 'email_id':'email', 'date':'2026-11-21'}]
    assert report['actions'] == report['confirmations'] == []


@pytest.mark.parametrize('rows', [[], [row()], [row('Interview')],
                                [row('Applied'), row('Applied', id='duplicate')]])
def test_rejection_does_not_update_empty_ineligible_or_ambiguous_matches(rows, notion):
    before = deepcopy(rows)
    _, report = run_detect(rows, notion, email('Application update', 'Unfortunately Acme Backend Intern is unavailable'))
    assert rows == before and not notion.proposals
    assert not report.get('status_changes') and report['actions'] == []


def test_rejection_selects_exactly_one_applied_match_not_wishlist_duplicate(notion):
    targets = [row('Applied'), row('Wishlist', id='duplicate')]
    _, report = run_detect(targets, notion, email('Update', 'Unfortunately Acme Backend Intern'))
    assert [target['Status'] for target in targets] == ['Rejected', 'Wishlist']
    assert report['counts']['rejections'] == 1


def test_rejection_write_failure_is_not_logged_as_success():
    def fail(*args, **kwargs):
        raise RuntimeError('write failed')
    report = empty_report()
    message = email('Application update', 'Unfortunately Acme Backend Intern is unavailable')
    with pytest.raises(RuntimeError, match='write failed'):
        detect([row('Applied')], SimpleNamespace(update=fail), SimpleNamespace(search=lambda query:[message]), report)
    assert not report.get('status_changes') and report['actions'] == []


@pytest.mark.parametrize('subject,body,expected', [
    ('HackerRank assessment', '', 'action'), ('CodeSignal assessment', '', 'action'), ('Codility invitation', '', 'action'),
    ('Schedule your interview', '', 'action'), ('Interview invitation', '', 'action'),
    ('Next steps', 'Please share your availability for an interview', 'action'),
    ('Re: Acme opportunity', 'I am your recruiter. Can we talk?', 'action'),
    ('Next steps', 'Here is our newsletter', 'ignore'), ('Interview advice', 'Read our new blog', 'ignore'),
    ('Security alert', 'New sign-in detected', 'ignore'), ('Acme application update', 'Still in review', 'ignore'),
    ('Re: Acme opportunity', 'Here is your automated ticket receipt', 'ignore'),
    ('Recruiter newsletter', 'Read our weekly jobs', 'ignore'),
    ('HackerRank newsletter', 'Read our blog', 'ignore'),
])
def test_only_assessments_interview_scheduling_and_recruiter_replies_are_actions(subject, body, expected, notion):
    message = email(subject, body)
    assert message_kind(message, []) == expected
    _, report = run_detect([], notion, message)
    assert report['actions'] == ([message] if expected == 'action' else [])


def test_known_outreach_contact_reply_and_in_reply_to_are_actions():
    target = row(Email='recruiter@acme.example', **{'Outreach Status':'Sent'})
    assert message_kind(email('Hello', 'Let us talk', **{'from':'Recruiter <recruiter@acme.example>'}), [target]) == 'action'
    assert message_kind(email('Following up', 'Talent acquisition here', in_reply_to='prior'), []) == 'action'
    assert 'Codility' in ACTION_QUERY and 'not moving forward' in ACTION_QUERY
    assert '-subject:"Internship digest"' in ACTION_QUERY and '-subject:"Internship digest"' in APPLICATION_QUERY


def test_sent_messages_are_not_recruiter_replies_or_rejections(monkeypatch, notion):
    monkeypatch.setenv('DIGEST_TO', 'me@example.com')
    for message in [email('Re: Recruiter conversation', 'Scheduling an interview', **{'from':'me@example.com'}),
                    email('Re: Recruiter conversation', 'Scheduling an interview', labels=['SENT']),
                    email('Application update', 'Unfortunately Acme Backend Intern', labels=['SENT'])]:
        _, report = run_detect([row('Applied')], notion, message)
        assert report['actions'] == report['confirmations'] == [] and not notion.proposals


def test_empty_and_unconfigured_scan(notion):
    report = empty_report()
    assert detect([], notion, SimpleNamespace(search=lambda query:[]), report) == 0
    assert report['actions'] == report['confirmations'] == report['errors'] == []
    assert detect([], notion, None, report) == 0
    assert report['errors'] == ['Gmail application detection: not configured']


@pytest.mark.parametrize('message', [email(), email('Verification code', '123456'),
                                    email('Update', 'Unfortunately Acme Backend Intern is unavailable')])
def test_outreach_cannot_reintroduce_non_action_messages(message):
    target = row('Applied', Email='jobs@acme.example', **{'Outreach Status':'Sent', 'Outreach Sent':'2026-11-20'})
    mailbox = SimpleNamespace(search=lambda query:[] if 'in:sent' in query else [message])
    client = SimpleNamespace(update=lambda *args:pytest.fail('Non-reply changed outreach status'))
    report = empty_report()
    assert outreach_run([target], client, mailbox, {}, report) == 0
    assert report['actions'] == report['errors'] == []


def section_text(html, name):
    soup = BeautifulSoup(html, 'html.parser')
    return next((section.get_text(' ', strip=True) for section in soup.find_all('section') if name in section.h2.text), '')


@pytest.mark.parametrize('closed', [{'Deadline Type':'Closed'}, {'Flags':['Closed?']}])
@pytest.mark.parametrize('lane', ['Auto', 'Review', 'Manual', ''])
def test_closed_rows_excluded_from_apply_human_and_deadlines(closed, lane):
    target = row(**{'Apply Lane':lane, 'Application Deadline':'2026-11-22'})
    target.update(closed)
    _, html = render([target], {}, date(2026, 11, 21))
    for section in ('Apply batch', 'Needs human', 'Deadlines'):
        assert not section_text(html, section)


def test_open_rows_remain_in_actionable_sections():
    rows = [row(**{'Apply Lane':'Auto', 'Application Deadline':'2026-11-22'}),
            row(id='manual', **{'Apply Lane':'Manual'})]
    title, html = render(rows, {}, date(2026, 11, 21))
    assert '1 to apply' in title
    for section in ('Apply batch', 'Needs human', 'Deadlines'):
        assert 'Acme' in section_text(html, section)


@pytest.mark.parametrize('cause', ['expired', 'http404', 'inactive'])
def test_health_closure_clears_lane_in_same_payload(cause, notion):
    target = row(Website='https://example.com/job/1')
    inventory = []
    response = requests.Response()
    response.status_code, response.url = 404, target['Website']
    response._content = b'Gone'
    if cause == 'expired':
        target['Application Deadline'] = '2000-01-01'
    if cause == 'inactive':
        target['Website'] = 'https://zapply.jobs/l/d/acme-1'
        inventory = [Job('Acme', 'Backend Intern', 'Canada', target['Website'], 'test', active=False)]
    errors = []
    assert health_run([target], notion, SimpleNamespace(get=lambda url:response), inventory, errors) == 1
    assert not errors and target['Apply Lane'] is None
    assert notion.proposals[0][1]['Apply Lane'] is None
    assert notion.proposals[0][2]['Apply Lane'] == {'select':None}


@pytest.mark.parametrize('status', [200, 503])
def test_open_and_failed_health_fetches_never_clear_lane(status, notion):
    target = row(Website='https://example.com/job/1')
    response = requests.Response()
    response.status_code, response.url = status, target['Website']
    response._content = b'Open internship'
    errors = []
    assert health_run([target], notion, SimpleNamespace(get=lambda url:response), [], errors) == (1 if status == 200 else 0)
    assert target['Apply Lane'] == 'Review'
    assert all('Apply Lane' not in values for _, values, _ in notion.proposals)
    assert bool(errors) is (status == 503)


@pytest.mark.parametrize('lane', [None, '', 'Auto', 'Manual', 'Review'])
def test_all_nonclosure_lane_writes_and_creates_remain_forbidden(lane, notion):
    with pytest.raises(ValueError, match='read-only'):
        notion.update(row(), {'Apply Lane':lane})
    with pytest.raises(ValueError, match='read-only'):
        notion.create({'Status':'Wishlist', 'Deadline Type':'Closed', 'Apply Lane':lane})
    with pytest.raises(ValueError, match='read-only'):
        notion.encode({'Apply Lane':lane})


def test_closure_cannot_set_a_lane_or_close_applied_rows(notion):
    with pytest.raises(ValueError, match='read-only'):
        notion.update(row(), {'Deadline Type':'Closed', 'Apply Lane':'Manual'})
    with pytest.raises(ValueError, match='Wishlist or Preparing'):
        notion.update(row('Applied'), {'Deadline Type':'Closed', 'Apply Lane':None})


def test_lane_clear_refused_when_schema_cannot_encode_closure(notion):
    notion.schema['Deadline Type']['select']['options'] = []
    with pytest.raises(ValueError, match='encoded closure'):
        notion.update(row(), {'Deadline Type':'Closed', 'Apply Lane':None})
    assert not notion.proposals


@pytest.mark.parametrize('status,message', [('Applied', None), ('Wishlist', email('Update', 'Unfortunately Acme Backend Intern')),
                                          ('Applied', email()), ('Applied', email('Update', 'Unfortunately OtherCo Data Intern'))])
def test_rejected_write_requires_applied_row_and_matching_rejection_evidence(status, message, notion):
    with pytest.raises(ValueError, match='Rejected requires'):
        notion.update(row(status), {'Status':'Rejected'}, rejection_message=message)
    with pytest.raises(ValueError, match='Rejected requires'):
        notion.create({'Status':'Rejected'})


def test_missing_rejected_option_does_not_claim_a_successful_change(notion):
    notion.schema['Status']['status']['options'] = [{'name':'Applied'}]
    message = email('Update', 'Unfortunately Acme Backend Intern')
    with pytest.raises(ValueError, match='does not allow Rejected'):
        run_detect([row('Applied')], notion, message)
    assert not notion.proposals


@pytest.mark.parametrize('lane,flags,expected', [
    ('', [], False), ('', ['J-1 needed'], False), ('', ['Account required'], False),
    ('', ['J-1 needed', 'Account required'], False), ('', ['J-1 needed', 'Grad window'], True),
    ('', ['Custom resume'], True), ('Manual', [], True), ('Manual', ['J-1 needed'], True),
    ('Auto', ['J-1 needed', 'Custom resume'], False), ('Review', ['Grad window'], False),
])
def test_needs_human_follows_lane_and_noninformational_flags_only(lane, flags, expected):
    _, html = render([row(**{'Apply Lane':lane, 'Flags':flags})], {})
    assert bool(section_text(html, 'Needs human')) is expected


@pytest.mark.parametrize('warning', ['⚠️ J-1 needed', '⚠️ visa needed', '⚠️ requires US sponsorship'])
def test_visa_warning_notes_alone_do_not_create_human_caveat(warning):
    _, html = render([row(Notes=warning, **{'Apply Lane':'', 'Flags':['J-1 needed']})], {})
    assert not section_text(html, 'Needs human') and not section_text(html, 'Apply batch')


def test_already_tracked_confirmation_groups_dropped_without_losing_manual_override():
    assert confirmation_items([email()], [row('Applied')]) == []
    items = confirmation_items([email()], [row(Notes='Not applied')])
    assert len(items) == 1 and 'manual override' in items[0]


@pytest.mark.parametrize('caveat', ['requires US sponsorship', 'requires U.S. sponsorship', 'J-1 needed',
                                  '⚠️ J‑1 visa required', 'visa sponsorship required'])
def test_fit_note_removes_only_visa_caveat_and_retains_flag_and_real_caveat(caveat):
    result = dict(category='SWE', resume_variant='Backend', flags=['J-1 needed', 'Grad window'],
                  fit_note='Highlight Ray RAG; ' + caveat + '; graduation window needs review')
    job = Job('Acme', 'Backend Intern', 'California', 'https://example.com/job/1', 'test')
    values = proposed(job, result, load())
    assert 'Highlight Ray RAG' in values['Notes'] and 'graduation window needs review' in values['Notes']
    assert caveat not in values['Notes']
    assert values['Flags'] == ['J-1 needed', 'Grad window'] and 'Apply Lane' not in values


@pytest.mark.parametrize('note,expected', [('', ''), ('J-1 needed', ''),
                                          ('Highlight Ray, useful Python experience.', 'Highlight Ray, useful Python experience.'),
                                          ('Highlight Ray requiring US sponsorship', 'Highlight Ray'),
                                          ('Highlight Ray (J-1 visa required)', 'Highlight Ray'),
                                          ('Highlight Ray — requires US sponsorship', 'Highlight Ray')])
def test_fit_note_empty_and_inline_caveats(note, expected):
    assert strip_sponsorship_caveats(note) == expected


def test_prompt_says_j1_is_flag_only_not_fit_note_caveat():
    assert 'J-1 needed is informational only' in PROMPT
    assert 'never add J-1, visa or US sponsorship caveats to fit_note' in PROMPT


def test_stored_actions_do_not_reintroduce_confirmations_codes_or_rejections():
    messages = [email(), email('Verification code', '123456'),
                email('Update', 'Unfortunately Acme Backend Intern'), email('Codility assessment', '')]
    _, html = render([], {'actions':messages})
    text = section_text(html, 'Action needed')
    assert text == '🔔 Action needed Codility assessment'


def test_digest_only_scan_classifies_signals_without_notion_writes(monkeypatch, tmp_path):
    rows = [row('Applied')]
    messages = [email(), email('Verification code', '123456', id='code'),
                email('Update', 'Unfortunately Acme Backend Intern', id='rejection'),
                email('Codility assessment', '', id='oa')]
    client = SimpleNamespace(rows=lambda:rows, print_proposals=lambda:None)
    monkeypatch.setattr('pipeline.run.Notion', lambda *args:client)
    monkeypatch.setattr('pipeline.run.gmail.Gmail', lambda:SimpleNamespace(search=lambda query:messages))
    preview = tmp_path / 'preview.html'
    report = execute('digest', preview=str(preview), report_path=str(tmp_path / 'missing-report.json'))
    assert report['confirmations'] == [] and report['actions'] == [messages[-1]]
    assert rows[0]['Status'] == 'Applied' and not report.get('status_changes')
    assert 'Codility assessment' in section_text(preview.read_text(), 'Action needed')


def test_legacy_ambiguous_applied_only_confirmation_group_is_suppressed():
    rows = [row('Applied'), row('Interview', id='other', Position='Data Intern')]
    assert confirmation_items([email(body='Acme thanks you')], rows) == []
