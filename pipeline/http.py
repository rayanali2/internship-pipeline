import ipaddress
import re
import time
from urllib.parse import urlsplit, urljoin
import requests

USER_AGENT = 'InternshipPipeline/1.0 (public internship tracker; Python requests)'
BROWSER_USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
_LAST = {}

def workday_endpoint(url):
    p = urlsplit(url)
    return bool(re.fullmatch(r'[^.]+\.wd\d+\.myworkdayjobs\.com', p.hostname or '') and p.path.startswith('/wday/cxs/'))

def hop_detail(value):
    hops = getattr(value, 'pipeline_hops', [])
    if not hops and isinstance(value, requests.Response):
        hops = [{'url':r.url, 'status':r.status_code, 'location':r.headers.get('Location', '')} for r in [*value.history, value]]
    return ' -> '.join(f'{hop["url"]}: HTTP {hop["status"]}, Location={hop["location"] or "(none)"}' for hop in hops)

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
        hops = []
        for _ in range(6):
            parsed = urlsplit(url)
            host = parsed.hostname or ''
            try:
                self.validate(method, url, kwargs)
            except ValueError as exc:
                exc.pipeline_hops = hops
                raise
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
                request_kwargs = dict(kwargs)
                if method == 'GET' and workday_endpoint(url):
                    request_kwargs['headers'] = dict(kwargs.get('headers') or {}, **{'Accept':'application/json', 'User-Agent':BROWSER_USER_AGENT})
                try:
                    response = self.session.request(method, url, timeout=40, allow_redirects=False, **request_kwargs)
                except requests.RequestException as exc:
                    exc.pipeline_hops = hops + [{'url':url, 'status':'no response', 'location':''}]
                    raise
            hops.append({'url':url, 'status':response.status_code, 'location':response.headers.get('Location', '')})
            response.pipeline_hops = list(hops)
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get('Location')
                if not location:
                    failure = ValueError('Redirect has no Location')
                    failure.pipeline_hops = hops
                    raise failure
                target = urljoin(url, location)
                if urlsplit(target).hostname != host and kwargs.get('headers'):
                    failure = ValueError('Refusing authenticated cross-host redirect')
                    failure.pipeline_hops = hops
                    raise failure
                url = target
                continue
            if response.status_code == 429:
                time.sleep(min(60, float(response.headers.get('Retry-After', 5))))
                continue
            if method == 'GET':
                self.cache[cache_key] = response
            return response
        failure = RuntimeError('Too many redirects or rate-limit retries')
        failure.pipeline_hops = hops
        raise failure

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)
