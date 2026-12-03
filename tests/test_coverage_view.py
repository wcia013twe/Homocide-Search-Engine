import unittest
from streamlit.testing.v1 import AppTest

from research_app.coverage_view import case_coverage
from research_app.gold_fields import GOLD_FIELDS


class CoverageViewTests(unittest.TestCase):
    def link(self, identifier, status='supported', **extra):
        return {'investigation_id': identifier, 'snapshot': {
            'research_mode': 'comprehensive',
            'field_coverage': {'victim_1.Victim Age': {
                'status': status, 'reason': identifier + ' assessment',
                'source_ids': ['s'], 'search_queries': ['age query']}},
            'research_verification': {'status': 'incomplete', 'reason': 'Other fields remain'},
        }, **extra}

    def test_all_fields_and_missing_assessments_remain_visible(self):
        investigations, rows = case_coverage([self.link('a')])
        self.assertEqual(len(rows), len(GOLD_FIELDS) - 1)
        age = next(row for row in rows if row['Field'] == 'Victim Age')
        self.assertEqual(age['Research coverage'], 'Supported')
        self.assertEqual(age['Evidence references'], 'a:s')
        self.assertEqual(age['Subject field'], 'victim_1.Victim Age')
        self.assertTrue(any(row['Research coverage'] == 'Not yet investigated' for row in rows))
        self.assertEqual(investigations[0]['status'], 'incomplete')

    def test_cross_investigation_outcomes_remain_attributed(self):
        _, rows = case_coverage([self.link('a'), self.link('b', 'conflicting')])
        ages = [row for row in rows if row['Field'] == 'Victim Age']
        self.assertEqual([row['Research coverage'] for row in ages], ['Supported', 'Conflicting'])
        self.assertEqual([row['Evidence references'] for row in ages], ['a:s', 'b:s'])

    def test_archived_investigation_does_not_contribute(self):
        investigations, rows = case_coverage([self.link('a'), self.link('b', archived_at='2026-12-01')])
        self.assertEqual([item['investigation_id'] for item in investigations], ['a'])
        self.assertEqual({row['Investigation'] for row in rows}, {'a'})

    def test_supported_findings_can_conflict_across_investigations(self):
        links = [self.link('a'), self.link('b')]
        for link, age in zip(links, ('47', '48')):
            link['snapshot']['profile'] = {'Victim Age': {'claims': [
                {'claim_id': 'age', 'source_id': 's', 'value': age, 'subject_id': 'victim_1'}]}}
        _, rows = case_coverage(links)
        ages = [row for row in rows if row['Field'] == 'Victim Age']
        self.assertTrue(all(row['Case evidence'].startswith('Competing values') for row in ages))
        links[1]['archived_at'] = '2026-12-01'
        _, rows = case_coverage(links)
        self.assertFalse(next(row for row in rows if row['Field'] == 'Victim Age')['Case evidence'])

    def test_legacy_finished_run_is_not_assumed_comprehensive(self):
        investigations, rows = case_coverage([{'investigation_id': 'old', 'snapshot': {
            'status': 'ready_for_case_review', 'stop_reason': 'Time allowance reached'}}])
        self.assertEqual(investigations[0]['status'], 'unrecorded')
        self.assertEqual({row['Research coverage'] for row in rows}, {'Coverage not recorded'})

    def test_unknown_does_not_hide_retrieval_blocker(self):
        _, rows = case_coverage([self.link('a', 'unresolved'), self.link('b', 'blocked')])
        ages = [row for row in rows if row['Field'] == 'Victim Age']
        self.assertEqual([row['Research coverage'] for row in ages], ['Investigated but unresolved', 'Blocked'])

    def test_model_assessment_is_displayed_separately_from_observed_coverage(self):
        link = self.link('a', 'not_investigated')
        link['snapshot']['research_assessments'] = {'victim_1.Victim Age': {'reason': 'No useful lead remains.'}}
        _, rows = case_coverage([link])
        age = next(row for row in rows if row['Field'] == 'Victim Age')
        self.assertEqual(age['Research coverage'], 'Not yet investigated')
        self.assertEqual(age['Explanation'], 'a assessment')
        self.assertEqual(age['Research assessment'], 'No useful lead remains.')

    def test_render_does_not_change_existing_review_draft(self):
        app = AppTest.from_string('''
import streamlit as st
from research_app.coverage_view import render_coverage
render_coverage(st.session_state['links'])
with st.form('review'):
    st.text_area('Review reason', key='reason')
    st.form_submit_button('Save')
''')
        app.session_state['links'] = [self.link('a')]
        app.session_state['reason'] = 'Existing evidence assessment'
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(app.warning)
        changed = self.link('a', 'unresolved')
        app.session_state['links'] = [changed]
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_area[0].value, 'Existing evidence assessment')


if __name__ == '__main__':
    unittest.main()
