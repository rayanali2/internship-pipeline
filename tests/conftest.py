import requests
import pytest

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError('Network forbidden in unit tests')
    monkeypatch.setattr(requests.sessions.Session, 'request', blocked)
