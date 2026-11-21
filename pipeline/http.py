import ipaddress
import time
from urllib.parse import urlsplit, urljoin
import requests

USER_AGENT = 'InternshipPipeline/1.0 (public internship tracker; Python requests)'
_LAST = {}

def pace(host):
    time.sleep(max(0, 1.05 - (time.monotonic() - _LAST.get(host, 0))))
    _LAST[host] = time.monotonic()

def is_jobright(url):
    host = (urlsplit(url).hostname or '').lower()
    return host == 'jobright.ai' or host.endswith('.jobright.ai')

class PoliteSession:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers['User-Agent'] = USER_AGENT
        self.last = {}
        self.cache = {}

    def request(self, method, url, **kwargs):
        method = method.upper()
        cache_key = (method, url)
        if method == 'GET' and cache_key in self.cache:
            return self.cache[cache_key]
        for _ in range(6):
            parsed = urlsplit(url)
            host = parsed.hostname or ''
            if parsed.scheme != 'https' or is_jobright(url) or parsed.username or parsed.password:
                raise ValueError('Blocked non-public or Jobright request')
            if host in ('localhost', 'metadata.google.internal') or host.endswith('.local'):
                raise ValueError('Blocked local host')
            try:
                if not ipaddress.ip_address(host).is_global:
                    raise ValueError('Blocked private IP')
            except ValueError as exc:
                if str(exc) == 'Blocked private IP':
                    raise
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
