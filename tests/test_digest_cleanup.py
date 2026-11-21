from types import SimpleNamespace
from datetime import datetime, timezone
import pytest
from bs4 import BeautifulSoup
from pipeline.config import load
from pipeline.digest import render, errors_and_skips, confirmation_items
from pipeline.models import Job
from pipeline.run import add_jobs, empty_report

def email(identifier, company='Roblox', subject='Application Confirmation', **kwargs):
    return dict(id=identifier, company=company, subject=subject, body='Thank you',
                **{'from':f'jobs@{company.lower()}.example'}, url='https://mail.google.com/'+identifier, **kwargs)

def test_intentional_skips_are_not_errors_in_legacy_reports():
    report={'errors':['Filtered research role A: graduate enrollment','Posting B: TimeoutError'],
            'counts':{'skipped_by_filters':2}}
    assert errors_and_skips(report)==(['Posting B: TimeoutError'],3)
    _,html=render([],report)
    assert 'Skipped by filters: 3' in html
    assert 'Filtered research role' not in html
    assert 'Posting B: TimeoutError' in html

def test_research_skip_recorded_without_error(monkeypatch):
    monkeypatch.setattr('pipeline.run.postings.body',lambda *args:'Qualifications: Currently enrolled in a Master’s degree program.')
    report=empty_report()
    job=Job('Microsoft','Research Intern','Seattle, WA','https://example.com/jobs/1','test')
    assert add_jobs([job],[],SimpleNamespace(),SimpleNamespace(),load(),report)==0
    assert report['errors']==[]
    assert report['counts']['skipped_by_filters']==1

@pytest.mark.parametrize('phase', ['body', 'deadline', 'term', 'degree'])
def test_other_intentional_skips_are_counted(monkeypatch,phase):
    posting='Qualifications: Software internship '+('Winter 2027' if phase=='body' else 'Summer 2027')
    monkeypatch.setattr('pipeline.run.postings.body',lambda *args:posting)
    monkeypatch.setattr('pipeline.run.healthcheck.check_deadline',lambda *args:({},phase=='deadline'))
    monkeypatch.setattr('pipeline.run.classify.classify',lambda batch:[{'term_ok':phase!='term','advanced_degree_only':phase=='degree'} for _ in batch])
    report=empty_report()
    job=Job('Microsoft','Software Intern','Seattle, WA','https://example.com/jobs/1','test',posted=datetime.now(timezone.utc))
    assert add_jobs([job],[],SimpleNamespace(),SimpleNamespace(),load(),report)==0
    assert report['errors']==[]
    assert report['counts']['skipped_by_filters']==1

def test_email_groups_count_unique_messages_across_rescans_and_threads():
    messages=[email('1',thread_id='thread'),email('2',thread_id='thread',subject='Thank you for applying to Roblox'),
              email('3',thread_id='other'),email('1',thread_id='thread')]
    items=confirmation_items(messages,[])
    assert len(items)==1
    assert 'Roblox' in items[0] and '3 confirmation emails, no matching row' in items[0]

def test_same_subject_different_companies_not_merged():
    assert len(confirmation_items([email('1'),email('2','Workstream')],[]))==2

def test_subject_company_fallback_dedup_without_ids():
    message={'subject':'Thank you for applying to Roblox!','body':'','from':''}
    items=confirmation_items([message,message],[])
    assert len(items)==1 and '1 confirmation email' in items[0]

def test_known_sender_and_body_identify_company():
    rows=[{'Company Name':'Qualcomm','Position':'Machine Learning Intern','Status':'Wishlist','Notes':'Not applied'}]
    message={'id':'1','subject':'Successfully submitted application','body':'Qualcomm Machine Learning Intern','from':'Careers <jobs@qualcomm.com>'}
    items=confirmation_items([message],rows)
    assert len(items)==1 and 'Qualcomm' in items[0] and 'manual override' in items[0]

def test_cap_applies_to_combined_human_items_with_exact_remainder():
    rows=[{'id':str(n),'Status':'Wishlist','Company Name':f'Company {n}','Position':'Intern','Apply Lane':'Manual'} for n in range(12)]
    _,html=render(rows,{'confirmations':[email('1'),email('2','Workstream')]})
    soup=BeautifulSoup(html,'html.parser')
    section=next(s for s in soup.find_all('section') if 'Needs human' in s.h2.text)
    items=section.ul.find_all('li',recursive=False)
    assert len(items)==11
    assert items[-1].text=='+4 more'
    assert 'Roblox' in items[0].text and 'Workstream' in items[1].text

def test_empty_and_untrusted_email_data():
    assert confirmation_items([],[])==[]
    _,html=render([],{'confirmations':[email('1','<script>bad</script>')]})
    assert '<script>' not in html
    _,empty=render([],{})
    assert 'Needs human' not in empty and 'Run errors' not in empty
    assert 'Skipped by filters: 0' in empty
