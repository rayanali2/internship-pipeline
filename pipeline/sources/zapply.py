from .common import tables

def parse(payload, source='zapply', now=None):
    return tables(payload, source, now)
