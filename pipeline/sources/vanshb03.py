from .common import tables

def parse(payload, source='vanshb03', now=None):
    return tables(payload, source, now)
