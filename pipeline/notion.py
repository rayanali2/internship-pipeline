import logging
import os
from pipeline.http import PoliteSession
from pipeline.gmail import message_kind, match_application

BASE = 'https://api.notion.com/v1/'

def guard_closure(values, status):
    if (values.get('Deadline Type') == 'Closed' or 'Closed?' in values.get('Flags', [])) and status not in ('Wishlist', 'Preparing'):
        raise ValueError('Closure writes require Wishlist or Preparing status')

def decode(page):
    row = {'id': page['id'], 'created_time': page.get('created_time', '')}
    for name, prop in page['properties'].items():
        kind = prop['type']
        value = prop.get(kind)
        if kind in ('title', 'rich_text'):
            value = ''.join(x.get('plain_text', x.get('text', {}).get('content', '')) for x in value)
        elif kind in ('select', 'status'):
            value = value['name'] if value else ''
        elif kind == 'multi_select':
            value = [x['name'] for x in value]
        elif kind == 'date':
            value = value['start'] if value else ''
        row[name] = value or ([] if kind == 'multi_select' else '')
    return row

class Notion:
    def __init__(self, config, dry_run=False, http=None):
        self.http = http or PoliteSession()
        self.dry_run = dry_run
        self.source = config['data_source_id']
        token = os.environ.get('NOTION_TOKEN')
        if not token:
            raise ValueError('NOTION_TOKEN not configured')
        self.headers = {'Authorization': 'Bearer ' + token, 'Notion-Version': '2025-09-03'}
        self.proposals = []
        self.schema = self.call('GET', 'data_sources/' + self.source)['properties']

    def call(self, method, path, **kwargs):
        response = self.http.request(method, BASE + path, headers=self.headers, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(f'Notion {method} {path}: HTTP {response.status_code}')
        return response.json()

    def rows(self):
        result, cursor = [], None
        while True:
            body = {'page_size': 100}
            if cursor:
                body['start_cursor'] = cursor
            data = self.call('POST', f'data_sources/{self.source}/query', json=body)
            result.extend(decode(p) for p in data['results'])
            if not data.get('has_more'):
                return result
            cursor = data['next_cursor']

    def encode(self, values, *, allow_lane_clear=False):
        result = {}
        for name, value in values.items():
            if name == 'Apply Lane':
                if not allow_lane_clear or value is not None:
                    raise ValueError('Apply Lane is read-only except closure cleanup')
            if name not in self.schema:
                logging.warning('Skipping missing Notion property: %s', name)
                continue
            prop = self.schema[name]
            kind = prop['type']
            if name == 'Apply Lane' and value is None and kind == 'select':
                result[name] = {'select': None}
                continue
            if kind in ('select', 'status', 'multi_select'):
                allowed = {x['name'] for x in prop[kind]['options']}
                options = value if kind == 'multi_select' else [value]
                accepted = []
                for option in options:
                    if option in allowed:
                        accepted.append({'name': option})
                    else:
                        logging.warning('Skipping unknown Notion option: %s=%s', name, option)
                if kind != 'multi_select' and not accepted:
                    continue
                result[name] = {kind: accepted if kind == 'multi_select' else accepted[0]}
            elif kind in ('title', 'rich_text'):
                result[name] = {kind: [{'text': {'content': str(value)[i:i+1900]}} for i in range(0, min(len(str(value)), 19000), 1900)]}
            elif kind == 'date':
                result[name] = {'date': {'start': str(value)} if value else None}
            elif kind in ('email', 'url'):
                result[name] = {kind: value or None}
            else:
                logging.warning('Skipping unsupported property type: %s (%s)', name, kind)
        return result

    def create(self, values):
        guard_closure(values, values.get('Status'))
        if values.get('Status') == 'Rejected':
            raise ValueError('Rejected requires a matching rejection email for an Applied row')
        properties = self.encode(values)
        if self.dry_run:
            self.proposals.append(('NEW', values, properties))
            return dict(values, id='dry-' + str(len(self.proposals)))
        return decode(self.call('POST', 'pages', json={'parent': {'type': 'data_source_id', 'data_source_id': self.source}, 'properties': properties}))

    def update(self, row, values, *, rejection_message=None):
        guard_closure(values, row.get('Status'))
        guard_closure(values, values.get('Status', row.get('Status')))
        if values.get('Status') == 'Rejected':
            if row.get('Status') != 'Applied' or not rejection_message or message_kind(rejection_message, [row]) != 'rejection' or match_application(rejection_message, [row]) != [row]:
                raise ValueError('Rejected requires a matching rejection email for an Applied row')
        closing = values.get('Deadline Type') == 'Closed' or 'Closed?' in values.get('Flags', [])
        properties = self.encode(values, allow_lane_clear=closing)
        if 'Apply Lane' in properties:
            deadline = properties.get('Deadline Type', {}).get('select') or {}
            flags = properties.get('Flags', {}).get('multi_select', [])
            if deadline.get('name') != 'Closed' and not any(flag['name'] == 'Closed?' for flag in flags):
                raise ValueError('Apply Lane cleanup requires an encoded closure')
        if values.get('Status') == 'Rejected' and (properties.get('Status', {}).get('status') or {}).get('name') != 'Rejected':
            raise ValueError('Notion Status schema does not allow Rejected')
        if self.dry_run:
            self.proposals.append(('UPDATE ' + row['id'], values, properties))
        elif properties:
            self.call('PATCH', 'pages/' + row['id'], json={'properties': properties})
        for name, payload in properties.items():
            row[name] = [item['name'] for item in payload['multi_select']] if 'multi_select' in payload else values[name]

    def print_proposals(self):
        print('\nPROPOSED NOTION WRITES (all requested values; schema-safe payload follows)')
        for action, values, payload in self.proposals:
            print('\n' + action)
            print('Property | Proposed value')
            print('--- | ---')
            for name, value in values.items():
                print(f'{name} | {value}')
            print('Allowed write properties:', ', '.join(payload))
        print(f'Proposed operations: {len(self.proposals)}')
