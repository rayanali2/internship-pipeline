from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

TORONTO = ZoneInfo('America/Toronto')

def now():
    return datetime.now(TORONTO)

def local(value):
    return value.astimezone(TORONTO) if value.tzinfo else value.replace(tzinfo=TORONTO)

def today(at=None):
    return local(at or now()).date()

def date_of(value):
    try:
        if isinstance(value, datetime):
            return local(value).date()
        if isinstance(value, date):
            return value
        return date.fromisoformat(value) if len(value) == 10 else local(datetime.fromisoformat(value.replace('Z', '+00:00'))).date()
    except (AttributeError, TypeError, ValueError):
        return None

def elapsed(start, end):
    return local(end).astimezone(timezone.utc) - local(start).astimezone(timezone.utc)
