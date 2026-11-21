from .common import tables

def parse(payload, source='speedyapply', now=None):
    return tables(payload, source, now)
