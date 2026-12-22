import pytest
from pipeline.config import load
from pipeline.filters import off_focus
from pipeline.healthcheck import run
from pipeline.models import Job

def job(company, title, location):
    return Job(company, title, location, 'https://employer.example/job', 'test')

@pytest.mark.parametrize('company,title,location,tech,expected', [
    ('Chicago Fire FC', 'Data Analyst Intern', 'Chicago, IL', False, True),
    ('Solar Turbines', '2027 Business Analyst Intern', 'San Diego, CA', False, True),
    ('Dallas Mavericks', 'Business Analytics Intern', 'Dallas, TX', False, True),
    ('CHS Inc.', 'Business Systems Analyst Intern', 'Saint Paul, MN', False, True),
    ('Cisco', 'Business Analyst I (Intern)', 'San Jose, CA', True, False),
    ('Unknown Co', 'Data Analyst Intern', 'Austin, TX', None, False),
    ('Tesla', 'Data Analyst Intern', 'Austin, TX', False, False),
    ('Royal Bank of Canada', 'Business Analyst Intern', 'Toronto, ON, Canada', False, False),
    ('Manulife', 'Business Intelligence Analyst Co-op', 'Toronto, ON', False, False),
    ('Frost', 'Security Analyst Intern', 'San Antonio, TX', False, False),
    ('Target', 'Software Engineering Internship', 'Minneapolis, MN', False, False),
])
def test_us_analyst_roles_only_at_tech_companies(company, title, location, tech, expected):
    assert off_focus(job(company, title, location), load(), tech) is expected

def test_health_check_covers_laned_rows_first():
    seen = []
    class Http:
        def get(self, url):
            seen.append(url)
            raise RuntimeError('stop')
    base = {'Status': 'Wishlist', 'Company Name': 'A', 'Position': 'B'}
    rows = [dict(base, Website='https://skip.example/1'), dict(base, Website='https://laned.example/1', **{'Apply Lane': 'Auto', 'Last Checked': '2020-01-01'})]
    run(rows, None, Http(), [], [])
    assert seen[0].startswith('https://laned.example')
