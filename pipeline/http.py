import ipaddress
import re
import time
from urllib.parse import urlsplit, urljoin
import requests

USER_AGENT = 'InternshipPipeline/1.0 (public internship tracker; Python requests)'
_LAST = {}

def invalid_destination(url):
    parsed = urlsplit(url)
    return bool(re.search(r'(?:^|[/_.-])(?:maintenance|error|login|log-in|signin|sign-in)(?:$|[/_.-])',
                          (parsed.hostname or '') + parsed.path, re.I))

def pace(host, interval=1.05):
    time.sleep(max(0, interval - (time.monotonic() - _LAST.get(host, 0))))
    _LAST[host] = time.monotonic()

def is_jobright(url):
    host = (urlsplit(url).hostname or '').lower()
    return host == 'jobright.ai' or host.endswith('.jobright.ai')

class PoliteSession:
    def __init__(self, jobright_mode='github_only'):
        if jobright_mode not in ('github_only', 'pages_ok'):
            raise ValueError('Invalid jobright_mode')
        self.jobright_mode = jobright_mode
        self.session = requests.Session()
        self.session.headers['User-Agent'] = USER_AGENT
        self.cache = {}

    def jobright_page_allowed(self, url):
        p = urlsplit(url)
        return (self.jobright_mode == 'pages_ok' and p.scheme == 'https' and p.hostname == 'jobright.ai'
                and p.port in (None, 443) and not p.username and not p.password
                and re.fullmatch(r'/jobs/info/[A-Za-z0-9_-]+/?', p.path) is not None)

    def validate(self, method, url, kwargs):
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.username or parsed.password:
            raise ValueError('Blocked non-public request')
        if is_jobright(url) and (not self.jobright_page_allowed(url) or method != 'GET' or kwargs):
            raise ValueError('Blocked Jobright request: only plain public info-page GETs in pages_ok mode')

    def request(self, method, url, **kwargs):
        method = method.upper()
        self.validate(method, url, kwargs)
        cache_key = (method, url)
        if method == 'GET' and cache_key in self.cache:
            return self.cache[cache_key]
        for _ in range(6):
            parsed = urlsplit(url)
            host = parsed.hostname or ''
            self.validate(method, url, kwargs)
            if host in ('localhost', 'metadata.google.internal') or host.endswith('.local'):
                raise ValueError('Blocked local host')
            try:
                if not ipaddress.ip_address(host).is_global:
                    raise ValueError('Blocked private IP')
            except ValueError as exc:
                if str(exc) == 'Blocked private IP':
                    raise
            if is_jobright(url):
                pace(host, 5.05)
                with requests.Session() as page_session:
                    page_session.trust_env = False
                    response = page_session.get(url, headers={'User-Agent': USER_AGENT, 'Accept': 'text/html'}, timeout=40, allow_redirects=False)
            else:
                pace(host)
                response = self.session.request(method, url, timeout=40, allow_redirects=False, **kwargs)
            if response.status_code in (301, 302, 303, 307, 308):
                target = urljoin(url, response.headers['Location'])
                if urlsplit(target).hostname != host and kwargs.get('headers'):
                    raise ValueError('Refusing authenticated cross-host redirect')
                url = target
                continue
            if response.status_code == 429:
                time.sleep(min(60, float(response.headers.get('Retry-After', 5))))
                continue
            if method == 'GET':
                self.cache[cache_key] = response
            return response
        raise RuntimeError('Too many redirects or rate-limit retries')

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)
