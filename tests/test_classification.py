import json
from types import SimpleNamespace
import pytest
from google import genai
from pipeline.classify import classify
from pipeline.models import Job

RESULT = {'tier':'T1', 'category':'SWE', 'region':'Canada', 'resume_variant':'Backend', 'flags':[], 'term_ok':True, 'advanced_degree_only':False, 'grad_excluded':False, 'term_months':None, 'established':True, 'tech_company':True, 'deadline':None, 'fit_note':'Lead with Ray.'}

def test_schema_compatible_and_strict_validation(monkeypatch):
    calls = []
    class Client:
        def __init__(self, **kwargs):
            self.models = self
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            assert 'additionalProperties' not in kwargs['config']['response_schema']['items']
            assert 'advanced_degree_only' in kwargs['config']['response_schema']['items']['required']
            return SimpleNamespace(text=json.dumps([RESULT]))
    monkeypatch.setenv('GEMINI_API_KEY', 'test-not-a-secret')
    monkeypatch.setenv('LLM_PROVIDER', 'gemini')
    monkeypatch.setattr(genai, 'Client', Client)
    monkeypatch.setattr('pipeline.classify.pace', lambda *a: None)
    assert classify([Job('A','Software Intern','Canada','https://example.com','test')]) == [RESULT]
    assert len(calls) == 1

def test_quota_degrades(monkeypatch):
    calls = []
    class QuotaError(Exception):
        code = 429
    class Client:
        def __init__(self, **kwargs):
            self.models = self
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def generate_content(self, **kwargs):
            calls.append(1)
            raise QuotaError('exhausted')
    monkeypatch.setenv('GEMINI_API_KEY', 'test-not-a-secret')
    monkeypatch.setenv('LLM_PROVIDER', 'gemini')
    monkeypatch.setattr(genai, 'Client', Client)
    monkeypatch.setattr('pipeline.classify.pace', lambda *a: None)
    monkeypatch.setattr('pipeline.classify.time.sleep', lambda *a: None)
    result = classify([Job('A','B','Canada','https://example.com','test')])[0]
    assert result['fit_note'] == 'auto-classified' and result['established'] is None
    assert len(calls) == 16
