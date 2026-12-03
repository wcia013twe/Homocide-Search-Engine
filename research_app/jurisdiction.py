"""Incident geography and date-derived year shared by case and Dataset views."""
import csv
from functools import cache
from pathlib import Path
import re

STATES = {
    'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas',
    'CA': 'California', 'CO': 'Colorado', 'CT': 'Connecticut', 'DE': 'Delaware',
    'DC': 'District of Columbia', 'FL': 'Florida', 'GA': 'Georgia', 'HI': 'Hawaii',
    'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas',
    'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland',
    'MA': 'Massachusetts', 'MI': 'Michigan', 'MN': 'Minnesota', 'MS': 'Mississippi',
    'MO': 'Missouri', 'MT': 'Montana', 'NE': 'Nebraska', 'NV': 'Nevada',
    'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico', 'NY': 'New York',
    'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma',
    'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island',
    'SC': 'South Carolina', 'SD': 'South Dakota', 'TN': 'Tennessee', 'TX': 'Texas',
    'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia', 'WA': 'Washington',
    'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming',
}
LOCATION_STATE = (r'(?i)(?:^|[^a-z])(' + '|'.join(sorted(STATES.values(), key=len, reverse=True))
                  + '|' + '|'.join(STATES)
                  + r')(?:\s+\d{5}(?:-\d{4})?)?(?:,?\s+(?:USA|US|United States(?: of America)?))?\s*$')

YEAR_PATTERN = r'(?<![0-9])([12][0-9]{3})(?![0-9])'
STATE_CODES = {name.casefold(): code for code, name in STATES.items()}
STATE_CODES.update({code.lower(): code for code in STATES})


def state_code(value):
    return STATE_CODES.get(str(value or '').strip().casefold())


def location_state(location):
    match = re.search(LOCATION_STATE, str(location or ''))
    return state_code(match[1]) if match else None


def incident_year(date):
    match = re.search(YEAR_PATTERN, str(date or ''))
    return int(match[1]) if match else None


@cache
def counties():
    """Load Census codes for the research lead map and importer."""
    # https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.2025.html
    with Path(__file__).with_name('county_fips.csv').open(encoding='utf-8', newline='') as source:
        return {code: (state, name) for code, state, name in csv.reader(source)}


def county_details(value, state=None):
    """Resolve a research lead's county name or GEOID."""
    value = str(value or '').strip().casefold()
    if not value:
        return None
    records = counties()
    if value in records:
        county_state, name = records[value]
        return (value, county_state, name) if state in (None, county_state) else None
    matches = [(code, county_state, name) for code, (county_state, name) in records.items()
               if state in (None, county_state)
               and value.removesuffix(' county') == name.casefold().removesuffix(' county')]
    return matches[0] if len(matches) == 1 else None
