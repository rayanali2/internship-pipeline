from dataclasses import dataclass
from datetime import datetime

@dataclass
class Job:
    company: str
    title: str
    location: str
    url: str
    source: str
    body: str = ''
    posted: datetime | None = None
    job_id: str = ''
    active: bool = True
    term: str = ''
    category: str = ''
    term_unclear: bool = False
    age_days: float | None = None
