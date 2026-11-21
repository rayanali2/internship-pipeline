from .common import tables

def parse(payload, source='jobright', now=None):
    return tables(payload, source, now)
