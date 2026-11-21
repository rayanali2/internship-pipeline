from types import SimpleNamespace
import pytest
import requests
from pipeline.filters import research_eligible
from pipeline.postings import body, decoded

@pytest.mark.parametrize('apostrophe', ["'", '’', '‘', 'ʼ', '＇', '`', '´', 'â\x80\x99', 'â€™', 'â\x80\x98', 'â€˜'])
def test_research_masters_enrollment_apostrophes(apostrophe):
    assert not research_eligible('AI Researcher II (Intern)', f'Qualifications: Currently enrolled in a Master{apostrophe}s degree program.')

@pytest.mark.parametrize('degree', ['PhD', 'Ph.D.', 'Ph. D.', 'MS', 'M.S.', 'M. S.'])
def test_research_degree_punctuation(degree):
    assert not research_eligible('Research Intern', f'Requirements: pursuing a {degree} degree.')

def test_misdeclared_utf8_posting_is_decoded_before_filtering():
    response = requests.Response()
    response.status_code = 200
    response.url = 'https://employer.example/job/1'
    response.encoding = 'ISO-8859-1'
    response._content = '<main>Qualifications: Currently enrolled in a Master’s degree program.</main>'.encode('utf-8')
    assert 'Masterâ' in response.text
    posting = body(response.url, SimpleNamespace(get=lambda url: response))
    assert 'Master’s' in posting
    assert not research_eligible('AI Researcher II (Intern)', posting)

def test_legacy_encoding_fallback():
    response = requests.Response()
    response.encoding = 'utf-8'
    response._content = '<main>Qualifications: café café café</main>'.encode('latin-1')
    assert 'café' in decoded(response)

def test_empty_body_remains_unavailable():
    response = requests.Response()
    response.status_code = 200
    response.url = 'https://employer.example/job/1'
    response._content = b''
    assert body(response.url, SimpleNamespace(get=lambda url: response)) is None
