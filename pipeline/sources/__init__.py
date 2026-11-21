from importlib import import_module
from pipeline.filters import filter_jobs
from pipeline.dedup import unique, prefer_direct_links

def discover(config, http, errors, counts, fresh=True):
    jobs, inventory = [], []
    pre_filter = counts.setdefault('pre_filter', {})
    funnels = counts.setdefault('filter_funnels', {})
    for source in config['sources']:
        name = source['name']
        counts[name] = 0
        pre_filter[name] = 0
        try:
            module = import_module('pipeline.sources.' + source['parser'])
            response = http.get(source['url'])
            if response.status_code != 200 and source.get('fallback'):
                errors.append(f'{name}: source HTTP {response.status_code}; using README fallback')
                response = http.get(source['fallback'])
            response.raise_for_status()
            payload = response.json() if response.headers.get('Content-Type', '').startswith('application/json') or source['url'].endswith('.json') and response.url.endswith('.json') else response.text
            parsed = module.parse(payload, name)
            if not parsed:
                errors.append(f'{name}: no rows parsed (possible format change)')
            inventory.extend(parsed)
            pre_filter[name] = len(parsed)
            selected, funnels[name] = filter_jobs(parsed, config, fresh=fresh)
            counts[name] = len(selected)
            jobs.extend(selected)
        except Exception as exc:
            errors.append(f'{name}: {type(exc).__name__}: {exc}')
    for kind, boards in config['watchlist'].items():
        module = import_module('pipeline.sources.' + kind)
        for board in boards:
            name = f'{kind}:{board}'
            counts[name] = 0
            pre_filter[name] = 0
            try:
                response = http.get(module.URL.format(board))
                response.raise_for_status()
                parsed = module.parse(response.json(), board)
                inventory.extend(parsed)
                pre_filter[name] = len(parsed)
                selected, funnels[name] = filter_jobs(parsed, config, fresh=fresh)
                counts[name] = len(selected)
                jobs.extend(selected)
            except Exception as exc:
                errors.append(f'{name}: {type(exc).__name__}: {exc}')
    prefer_direct_links(inventory)
    return unique(jobs), inventory
