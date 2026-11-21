from .common import tables

def parse(payload, source='canadian', now=None):
    return tables(payload, source, now)
