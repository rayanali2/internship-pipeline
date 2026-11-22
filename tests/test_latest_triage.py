from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from pipeline.digest import render, confirmation_items
from pipeline.gmail import already_tracked, company_rows, confirmation_needed, detect
from pipeline.run import empty_report
from pipeline.sources import jobright, simplify, vanshb03, speedyapply, zapply, canadian
from pipeline.sources.common import text, links

PARSERS = [jobright, simplify, vanshb03, speedyapply, zapply, canadian]
TITLE = '[Summer 2027] Software Engineer Intern'
URL = 'https://jobright.ai/jobs/info/6a7360428cd88e7ccbf57fa1'


@pytest.mark.parametrize('module', PARSERS)
def test_real_roblox_nested_bracket_line(module):
    payload = (Path(__file__).parent / 'fixtures' / 'roblox.md').read_text()
    job, = module.parse(payload)
    assert job.company == 'Roblox'
    assert job.title == TITLE
    assert job.url == URL


@pytest.mark.parametrize('module', PARSERS)
@pytest.mark.parametrize('cell', [f'<a href="{URL}">{TITLE}</a>', f'[{TITLE}]({URL})'])
def test_html_cells_preserve_bracketed_labels(module, cell):
    job, = module.parse('<table><tr><th>Company</th><th>Role</th></tr>'
                        f'<tr><td>Roblox</td><td>{cell}</td></tr></table>')
    assert (job.title, job.url) == (TITLE, URL)


def test_simplify_json_bracketed_title_unchanged():
    job, = simplify.parse([{'company_name':'Roblox', 'title':TITLE, 'url':URL}])
    assert (job.title, job.url) == (TITLE, URL)


@pytest.mark.parametrize('value,expected', [('', ''), ('[literal]', '[literal]'),
    ('[[broken](https://example.com', '[[broken](https://example.com'),
    ('[a [b [c]]](https://example.com/jobs_(one))', 'a [b [c]]'),
    (r'[a \[b\]](https://example.com)', r'a \[b\]')])
def test_markdown_text_empty_literal_malformed_and_nested(value, expected):
    assert text(value) == expected


def test_balanced_destination_and_direct_apply_preference():
    url = 'https://example.com/jobs_(one)'
    assert links(f'[a [b]]({url})') == [url]
    payload = (Path(__file__).parent / 'fixtures' / 'roblox.md').read_text()
    job, = jobright.parse(payload.replace(' | Hybrid |', f' | [Apply]({url}) |'))
    assert job.title == TITLE and job.url == url


def test_html_anchor_autolink_and_badge_destinations():
    assert links('<https://example.com/jobs/1>') == ['https://example.com/jobs/1']
    assert links('<a href="https://example.com/jobs/one">Apply</a>') == ['https://example.com/jobs/one']
    assert links('[![Apply](https://img.shields.io/apply)](https://example.com/jobs/1)') == ['https://example.com/jobs/1']


def row(**values):
    return {'id':'role', 'Company Name':'Acme', 'Position':'Full Stack Engineer Intern',
            'Status':'Wishlist', 'Flags':[], 'Notes':'', 'Apply Lane':'', **values}


def section(html, title):
    return next((s for s in BeautifulSoup(html, 'html.parser').find_all('section') if title in s.h2.text), None)


@pytest.mark.parametrize('flag', ['Custom resume', 'Grad window', '12-month', 'French', 'Essay questions'])
@pytest.mark.parametrize('lane', ['', 'Manual', 'Auto', 'Review'])
def test_decision_flags_and_lane_exclusions(flag, lane):
    _, html = render([row(**{'Flags':[flag, 'J-1 needed'], 'Apply Lane':lane})], {})
    assert (section(html, 'Needs human') is not None) == (lane not in ('Auto', 'Review'))
    assert 'Manual apply (0)' in html


@pytest.mark.parametrize('notes,expected', [('', False), ('⚠️ J-1 needed', False), ('TERM NOT STATED: verify', True)])
def test_term_note_decision(notes, expected):
    _, html = render([row(Notes=notes)], {})
    assert (section(html, 'Needs human') is not None) == expected


@pytest.mark.parametrize('flags,website,expected', [([], '', 0), (['J-1 needed'], '', 0),
    (['Account required'], '', 1), (['Account required', 'J-1 needed'], '', 1),
    ([], 'https://acme.wd5.myworkdayjobs.com/jobs/1', 1),
    (['Account required', 'Other blocker'], '', 0), (['Account required', 'Custom resume'], '', 0)])
def test_manual_forms_are_only_a_single_count(flags, website, expected):
    _, html = render([row(**{'Apply Lane':'Manual', 'Flags':flags, 'Website':website})], {})
    manual = section(html, 'Manual apply')
    assert manual.h2.text == f'🛠 Manual apply ({expected})'
    assert manual.find('ul') is None and 'Acme' not in manual.text


@pytest.mark.parametrize('closed', [{'Deadline Type':'Closed'}, {'Flags':['Closed?', 'Account required']}])
def test_closed_excluded_from_both_sections(closed):
    _, html = render([row(**{'Apply Lane':'Manual', 'Flags':['Account required'], **closed})], {})
    assert section(html, 'Needs human') is None and 'Manual apply (0)' in html


def test_empty_digest_has_zero_manual_count():
    _, html = render([], {})
    assert 'Manual apply (0)' in html and section(html, 'Needs human') is None


@pytest.mark.parametrize('status', ['Applied', 'OA', 'Interview', 'Rejected', 'Offer', 'Accepted'])
@pytest.mark.parametrize('title', ['Full Stack Engineer Intern', 'Full Stack Software Engineering Internship'])
def test_tracked_title_wins_even_when_wishlist_is_an_exact_match(status, title):
    email = {'id':'mail', 'subject':'Application confirmation', 'body':'Acme '+title}
    rows = [row(**{'Position':title}), row(**{'id':'tracked', 'Status':status})]
    report = empty_report()
    notion = SimpleNamespace(update=lambda *a, **k: pytest.fail('Tracked email changed status'))
    assert detect(rows, notion, SimpleNamespace(search=lambda query:[email]), report) == 0
    assert already_tracked(email, rows) and not confirmation_needed(email, rows)
    assert report['confirmations'] == report['actions'] == []
    assert report['confirmation_checks'][0]['decision'] == 'already tracked'
    assert confirmation_items([email], rows) == []


@pytest.mark.parametrize('notes', ['Not applied — chose a different role', 'Application was dropped', 'Application withdrawn'])
def test_manual_override_best_match_wins_without_any_applied_row(notes):
    email = {'id':'mail', 'subject':'Application confirmation', 'body':'Acme Full Stack Engineer Intern'}
    rows = [row(Notes=notes)]
    assert already_tracked(email, rows) and not confirmation_needed(email, rows)
    assert confirmation_items([email], rows) == []


def test_unrelated_applied_title_does_not_hide_ambiguous_or_new_confirmation():
    email = {'subject':'Application confirmation', 'body':'Acme Machine Learning Engineering Internship'}
    rows = [row(**{'Position':'Machine Learning Engineering Intern'}), row(**{'Status':'Applied'})]
    assert not already_tracked(email, rows)
    ambiguous = dict(email, body='Acme thanks you for applying')
    assert confirmation_needed(ambiguous, rows)
    assert not already_tracked(email, [])


def test_workstream_generic_confirmation_does_not_match_sap_inside_a_sentence():
    email = {'subject':'Thank you for applying to Workstream', 'body':
        'Your application has been received. If your background is a potential match, we will reach out.'}
    workstream = row(**{'Company Name':'Workstream', 'Status':'Applied'})
    rows = [workstream, row(**{'Company Name':'SAP', 'Position':'SAP iXp Intern'})]
    assert company_rows(email, rows) == [workstream]
    assert already_tracked(email, rows) and not confirmation_needed(email, rows)


@pytest.mark.parametrize('name,sender', [('Acme Corp', 'jobs@acmecorp.com'), ('AcmeCorp', 'Acme Corp <jobs@example.com>'),
    ('Société', 'jobs@societe.example')])
def test_company_boundaries_preserve_compound_names_and_sender_domains(name, sender):
    target = row(**{'Company Name':name})
    assert company_rows({'from':sender}, [target]) == [target]


def test_scan_error_still_propagates_without_writes():
    def search(query):
        raise RuntimeError('mail unavailable')
    report = empty_report()
    with pytest.raises(RuntimeError, match='mail unavailable'):
        detect([], None, SimpleNamespace(search=search), report)
    assert report['confirmations'] == []
