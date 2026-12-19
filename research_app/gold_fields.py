"""Shared field contract inspected from the existing homicide_gold table."""
from research_app.evidence import canonical_subject_id

INCIDENT_STATE = 'Incident State'
INCIDENT_COUNTY = 'Incident County'
JURISDICTION_FIELDS = (INCIDENT_STATE, INCIDENT_COUNTY)

GOLD_FIELDS = ('Date Of Incident', 'Date Of Death', 'Victim Name_First', 'Victim Name_Last', 'Victim Gender', 'Victim Age', 'Victim Race', 'Victim Ethnicity', 'Offender Name_First', 'Offender Name_Last', 'Offender Gender', 'Offender Age', 'Offender Race', 'Offender Ethnicity', 'Incident Information_Location', *JURISDICTION_FIELDS, 'NatureOfDeath', 'Incident Information_Choice', 'If a Firearm Was Used, Who Owned It?', 'If Offender Died By Suicide, What Weapon method Was Used?', 'case_id')
CODEBOOK_VERSION = "gold-reported-text-v1"
# Opt in by canonical field name once the codebook requires a quoted excerpt.
EXCERPT_REQUIRED_FIELDS = frozenset()


def gold_field(name):
    """Map exact canonical names and unambiguous legacy fields only."""
    if name in GOLD_FIELDS:
        return name
    subject, separator, field = name.partition('.')
    if separator and field in GOLD_FIELDS:
        return field
    if not separator:
        field = name
    incident = {'incident_date': 'Date Of Incident', 'death_date': 'Date Of Death',
                'location': 'Incident Information_Location', 'manner': 'NatureOfDeath',
                'incident_state': INCIDENT_STATE, 'incident_county': INCIDENT_COUNTY}
    if field in incident:
        return incident[field]
    person = {'age': 'Age', 'gender': 'Gender', 'race': 'Race', 'ethnicity': 'Ethnicity',
              'first_name': 'Name_First', 'last_name': 'Name_Last'}
    if separator and field in person:
        subject = canonical_subject_id(subject)
        if subject.startswith('victim_'):
            return 'Victim ' + person[field]
        if subject.startswith('offender_'):
            return 'Offender ' + person[field]
    return None
