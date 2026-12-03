"""Case packet import must preserve the exact UTF-8 capture and disambiguate offsets."""
from hashlib import sha256
import unittest

from research_app.gold_fields import GOLD_FIELDS, CODEBOOK_VERSION
from scripts.import_codex_packet import prepare


class PacketImportTests(unittest.TestCase):
    def packet(self):
        text = 'One. One.'
        fields = {
            name: dict(status='Not Reported', value=None, reason='Source checked.',
                       source_ids=['s'], claim_ids=[])
            for name in GOLD_FIELDS if name != 'case_id'
        }
        fields['Victim Name_Last'].update(status='Reported', value='One', claim_ids=['c'])
        return dict(lead_context=dict(lead_id='lead', county='Example', state='TX',
                    incident_date='2021-01-01', victim_name='One', source_url='https://example.org', locator='p. 2'),
                    searches=[{'query': 'Example County inquiry'}], stopping_reason='No further sources.',
                    subjects={'victim': 'v', 'offender': 'o'},
                    sources={'s': dict(text=text, url='https://example.org', locator='p. 2',
                                       sha256=sha256(text.encode()).hexdigest())},
                    profile={'Victim Name_Last': {'claims': [dict(claim_id='c', source_id='s',
                             value='One', passage='One', subject_id='v')]}},
                    decision=dict(fields=fields, codebook_version=CODEBOOK_VERSION, reason='Draft'))

    def test_ambiguous_passage_requires_offsets(self):
        with self.assertRaisesRegex(ValueError, 'Repeated passage'):
            prepare(self.packet(), 'sample-run', 'dry-run')

    def test_explicit_passage_and_source_locator_retained(self):
        packet = self.packet()
        claim = packet['profile']['Victim Name_Last']['claims'][0]
        claim['locator'] = dict(start=5, end=8, page=2)
        first = prepare(packet, 'sample-run', 'dry-run')
        self.assertEqual(first, prepare(packet, 'sample-run', 'dry-run'))
        state = first[1]
        self.assertEqual(state['sources']['s']['locator'], 'p. 2')
        self.assertEqual(state['profile']['Victim Name_Last']['claims'][0]['locator'], claim['locator'])
        self.assertEqual(state['coded_fields']['Victim Name_Last']['value'], 'One')
