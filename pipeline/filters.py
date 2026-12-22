import re
from datetime import timedelta
from pipeline import clock

CANADIAN_CITIES = r'\b(?:Toronto|Waterloo|Kitchener|Mississauga|Markham|Ottawa|Montr[eé]al|Vancouver|Calgary|Edmonton|Burnaby|Richmond Hill|Oakville|Halifax|Winnipeg|Qu[eé]bec City|Victoria|Regina|Saskatoon|Hamilton|Brampton|Burlington|Oshawa|Guelph|Kingston|Windsor|Barrie|Sudbury|Thunder Bay|Surrey|Coquitlam|New Westminster|Abbotsford|Langley|Kelowna|Nanaimo|Kamloops|Laval|Longueuil|Gatineau|Sherbrooke|Moncton|Fredericton|Charlottetown|Saint John|St\.? John[\x27’]s|Whitehorse|Yellowknife|Iqaluit)\b'
US_CITIES = r'\b(?:SF|NYC|LA|San Francisco|New York City|Los Angeles|San Jose|Seattle|Austin|Boston|Denver|Chicago|Sunnyvale|Mountain View|Palo Alto|Bellevue|Redmond|Menlo Park|Cupertino|Santa Clara|San Diego|San Mateo|Foster City|San Bruno|Irvine|Sacramento|Berkeley|Oakland|Boulder|Atlanta|Miami|Dallas|Houston|San Antonio|Pittsburgh|Philadelphia|Portland|Phoenix|Tempe|Scottsdale|Minneapolis|Saint Paul|St\.? Louis|Detroit|Ann Arbor|Madison|Milwaukee|Raleigh|Durham|Charlotte|Nashville|Indianapolis|Columbus|Cincinnati|Cleveland|Salt Lake City|Provo|Lehi|Reston|Herndon|McLean|Arlington|Jersey City|Newark|Hoboken|Princeton)\b'

def term_status(value):
    value = re.sub(r"\b(summer|fall|autumn|winter|spring|may|june|july|august|september)\s*['’](\d{2})\b", r'\1 20\2', value, flags=re.I)
    target = bool(re.search(r'summer\s*2027|(?:may|june|july|august|sep\w*)\s*(?:\d{1,2},?\s*)?2027|2027.{0,30}(?:may|june|july|august|sep\w*)', value, re.I))
    target = target or bool(re.search(r'\b2027\b[^.\n]{0,30}\bsummer\b', value, re.I))
    other = bool(re.search(r'(?:fall|autumn|winter|spring)\s*20\d\d|summer\s*(?!2027)20\d\d|(?:may|june|july|august)\s*202[0-689]|\b20\d{2}\b[^.\n]{0,30}\b(?:fall|autumn|winter|spring)\b', value, re.I))
    return True if target else False if other else None

def region(location, config, source=''):
    f = config['filters']
    if re.search(f['us'], location, re.I):
        return 'US'
    if re.search(f['canada'], location, re.I):
        return 'Canada'
    if re.search(r'(?<!\w)(?:' + f['foreign_only'] + r')(?!\w)', location, re.I):
        return None
    if re.search(CANADIAN_CITIES, location, re.I):
        return 'Canada'
    if re.search(US_CITIES, location, re.I):
        return 'US'
    if source in ('zapply_canada', 'canadian'):
        return 'Canada'
    return 'Remote/Other' if re.search('remote|anywhere|worldwide', location, re.I) else None

FILTER_STAGES = ('active', 'internship', 'title', 'term', 'term_length', 'jobright_term', 'degree', 'citizenship', 'location', 'sponsorship', 'us_company', 'category', 'jobright_data', 'freshness')

WORDS = {'three':3, 'four':4, 'five':5, 'six':6, 'seven':7, 'eight':8, 'nine':9, 'ten':10, 'eleven':11, 'twelve':12, 'sixteen':16}
PLACEMENT = r'(?:internship|intern|co-?op|term|placement|work term|program|position|contract|assignment|role)'
NUMBER = r'(\d{1,2}|' + '|'.join(WORDS) + r')'

def term_months(value):
    """Shortest internship length the posting offers, in months, or None if it doesn't say."""
    found = []
    for pattern in (NUMBER + r'[\s-]*months?[\s-]*(?:long\s+|paid\s+|full[\s-]time\s+)?' + PLACEMENT,
                    PLACEMENT + r'[^.\n]{0,25}?\b(?:of|for|lasting|is|duration:?)\s+' + NUMBER + r'[\s-]*months?'):
        for match in re.finditer(pattern, value, re.I):
            number = match.group(1).lower()
            months = int(number) if number.isdigit() else WORDS[number]
            if 2 <= months <= 24:
                found.append(months)
    for match in re.finditer(r'((?:\b\d{1,2}\s*(?:,|/|or|and|-)\s*)+\d{1,2})[\s-]*months?[\s-]*' + PLACEMENT, value, re.I):
        found.extend(int(n) for n in re.findall(r'\d{1,2}', match.group(1)) if 2 <= int(n) <= 24)
    if re.search(r'\byear[\s-]long\b|\b(?:one|1|full)[\s-]year\s+' + PLACEMENT + r'|\byear at \w+', value, re.I):
        found.append(12)
    if re.search(r'\b(?:4|four)[\s-]*months?\b', value, re.I):
        found.append(4)
    return min(found) if found else None

def top_tier(company, config):
    name = company.casefold()
    return any(c.casefold() in name for c in config['filters'].get('top_tier_companies', []))

def term_length_ok(months, company, config):
    """Co-op is 4 months; 5-8 months only for a top-tier company; never longer than 8."""
    if not months or months <= 4:
        return True
    return months <= 8 and top_tier(company, config)

def off_focus(job, config, tech_company):
    """US analyst/BI/business roles at companies known not to be tech.
    Security roles, unknown companies (None) and everything in Canada are kept."""
    f = config['filters']
    return (tech_company is False and region(job.location, config, job.source) == 'US'
            and bool(re.search(f['us_analyst_titles'], job.title, re.I))
            and not re.search(f['categories']['Security'], job.title, re.I)
            and not top_tier(job.company, config))

def research_intern(title):
    return bool(re.search(r'\bresearch(?:er)?\b.*\bintern(?:ship)?\b|\bintern(?:ship)?\b.*\bresearch\b', title, re.I))

def fresh48h(job, now=None):
    now = now or clock.now()
    new_by_age = job.age_days is not None and 0 <= job.age_days <= 2
    new_by_date = job.posted is not None and timedelta(0) <= clock.elapsed(job.posted, now) <= timedelta(hours=48)
    return new_by_age or new_by_date

def research_eligible(title, posting_body):
    if not research_intern(title):
        return True
    if not posting_body or not re.search(r'qualifications|requirements|responsibilities|enroll|pursu', posting_body, re.I):
        return False
    for apostrophe in ('â\x80\x99', 'â€™', 'â\x80\x98', 'â€˜'):
        posting_body = posting_body.replace(apostrophe, "'")
    degree = r'\b(?:Ph[.\s]*D\.?|M[.\s]*S\.?|MSc|master[’‘ʼ＇`´\x27]?s?|doctoral|doctorate)\b'
    enrollment = r'enroll\w*|pursu\w*|students?|program|degree|candidate|studying|working toward'
    return not bool(re.search(r'(?:'+enrollment+r').{0,160}'+degree+'|'+degree+r'.{0,160}(?:'+enrollment+r')', posting_body, re.I | re.S))

def rejection_reason(job, config, fresh=True, now=None):
    now = now or clock.now()
    f = config['filters']
    body = job.title + ' ' + job.body + ' ' + job.term
    if not job.active or any(x in body for x in ('🔒', '🎓')):
        return 'active'
    if not re.search(f['internship'], job.title, re.I):
        return 'internship'
    if re.search(f['excluded_titles'], job.title, re.I):
        return 'title'
    if re.search(r'\b(?:VLSI|ASIC|RTL|FPGA|silicon|physical design|CAD timing)\b|verification engineer.*\bhardware\b|hardware.*verification engineer', job.title, re.I):
        return 'title'
    if re.search(r'verification engineer', job.title, re.I) and re.search(r'hardware|ASIC|RTL|SystemVerilog|silicon|FPGA', body, re.I):
        return 'title'
    if re.search(r'\bproduct designer\b|\b(?:UX|UI)(?:\s*[/&-]\s*(?:UX|UI))?\s+designer\b', job.title, re.I):
        return 'category'
    term = term_status(body)
    if term is False:
        return 'term'
    job.term_unclear = term is None
    if not term_length_ok(term_months(body), job.company, config):
        return 'term_length'
    advanced_title = re.search(r'\b(?:MBA|Ph\.?D\.?|masters?|master[’\x27]s|MSc|MS)\b', job.title, re.I)
    if advanced_title and not re.search(r'bachelor|undergrad', job.title, re.I):
        return 'degree'
    if re.search(r'(?:currently\s+)?(?:pursuing|enrolled in)\s+(?:an?\s+)?(?:MS|M\.S\.|MSc|master\W?s|Ph\.?D)\b(?!\s*(?:or|/)\s*(?:BS|B\.S\.|bachelor))', job.body, re.I) and not re.search(r'bachelor|undergrad|\bBS\b|B\.S\.', job.body, re.I):
        return 'degree'
    if re.search(r'(?:MBA|Ph\.?D|master\W?s|MS|MSc)[ -]*(?:only|required)|(?:must|require\w*|pursu\w*).{0,30}(?:MBA|Ph\.?D|master\W?s)|^(?:MBA|PhD|Master\W?s)(?:\s+PhD)?\s*$', job.body, re.I) and not re.search(r'bachelor|undergrad', job.body, re.I):
        return 'degree'
    r = region(job.location, config, job.source)
    gate = re.search(r'(?:security\s+clearance|citizenship)\s+(?:is\s+)?required|US citizens? only|U\.?S\.? citizenship|must.{0,80}(?:citizen|clearance)|\bITAR\b|U\.?S\.? persons?\b', body, re.I)
    if gate:
        # Canadian citizenship / Canadian clearance (e.g. Canadian defense, CSE, DND) is fine: he is a Canadian citizen.
        context = body[max(0, gate.start() - 100):gate.end() + 100]
        us_specific = re.search(r'\bU\.?S\.?A?\b|United States|American|\bITAR\b|\bEAR\b|green card|permanent resident of the', context, re.I)
        if not (r == 'Canada' and not us_specific):
            return 'citizenship'
    if r is None:
        return 'location'
    if r == 'US':
        if re.search(r'\bremote\b', job.location, re.I):
            return 'location'
        no_sponsor = re.search(r'no sponsorship|not.{0,25}sponsor|unable.{0,20}sponsor', body, re.I)
        # "No sponsorship, but independently authorized candidates (CPT/OPT) considered" is fine: his J-1 comes via Waterloo.
        independently_ok = re.search(r'independently\s+(?:eligible|authori[sz]ed)|\bCPT\b|\bOPT\b', body, re.I)
        if any(x in body for x in ('🛂', '🇺🇸')) or (no_sponsor and not independently_ok):
            return 'sponsorship'
        company = re.sub(r'[^a-z0-9]+', ' ', job.company.casefold()).strip()
        if any(re.search(r'(?<!\w)' + re.escape(re.sub(r'[^a-z0-9]+', ' ', c.casefold()).strip()) + r'(?!\w)', company) for c in f['us_blocked_companies']):
            return 'us_company'
        if re.search(r'\bboeing\b', company) and re.search(r'\b(?:defen[cs]e|military|weapons?|combat|missiles?|fighters?)\b', body, re.I):
            return 'us_company'
    job.category = next((k for k, pattern in f['categories'].items() if re.search(pattern, job.title, re.I)), '')
    if not job.category:
        return 'category'
    # Data/business analyst roles are wanted now (BBA + CS), so jobright_data no longer filters to DE/ML only.
    if fresh and not fresh48h(job, now):
        return 'freshness'
    return None

def keep(job, config, fresh=True, now=None):
    return rejection_reason(job, config, fresh, now) is None

def filter_jobs(jobs, config, fresh=True, now=None):
    rejected = dict.fromkeys(FILTER_STAGES, 0)
    selected = []
    for job in jobs:
        reason = rejection_reason(job, config, fresh, now)
        if reason:
            rejected[reason] += 1
        else:
            selected.append(job)
    remaining = len(jobs)
    funnel = {}
    for stage, count in rejected.items():
        remaining -= count
        funnel[stage] = remaining
    return selected, funnel
