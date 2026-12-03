"""Observed research work cannot be manufactured by a planner assessment."""
from copy import deepcopy
import unittest

from research_app.evidence_registry import identity
from research_app.research_coverage import coverage_from_profile, validate_research_plan, verification_result


class DeterministicCoverageTests(unittest.TestCase):
    def test_reordered_query_is_rejected_but_new_source_lead_is_allowed(self):
        context = {'required_fields': ['race'], 'field_coverage': {'race': {'status': 'unresolved'}},
                   'sources': [], 'search_history': [{'query': 'Padmini Waldron obituary race ethnicity death date'}]}
        plan = {'action': 'search', 'query': 'Padmini Waldron obituary death date race ethnicity',
                'target_fields': ['race'], 'source_ids': [], 'reason': 'Another lead', 'assessments': []}
        with self.assertRaisesRegex(ValueError, 'substantially repeats'):
            validate_research_plan(plan, context)
        plan['query'] = 'Padmini Waldron obituary death date'
        with self.assertRaisesRegex(ValueError, 'substantially repeats'):
            validate_research_plan(plan, context)
        plan['query'] = 'DeLand police Waldron investigation update'
        self.assertEqual(validate_research_plan(plan, context)['action'], 'search')

    def state(self):
        source = {'text': 'A report with no demographic detail.', 'evidence_kind': 'source_text',
                  'retrieval_status': 'retrieved'}
        return {'sources': {'s': source},
                'extracted_source_versions': {'s': identity(source['text'], source['evidence_kind'])},
                'search_history': [{'query': 'incident', 'target_fields': []}],
                'research_assessments': {'race': {'reason': 'No useful leads remain.'}}}

    def test_broad_extraction_and_model_label_do_not_establish_targeted_work(self):
        state = self.state()
        state['field_coverage'] = {'race': {'status': 'unresolved', 'reason': 'Trust me',
                                          'search_queries': ['invented'], 'source_ids': ['fake']}}
        field = coverage_from_profile(state, ('race',))['race']
        self.assertEqual(field['status'], 'not_investigated')
        self.assertEqual(field['processed_source_ids'], ['s'])
        self.assertEqual(field['search_queries'], [])
        self.assertEqual(field['source_ids'], [])
        self.assertEqual(verification_result(state, ('race',), 'Done')['status'], 'incomplete')

    def test_actual_targeted_search_records_attempt_without_claiming_answer(self):
        state = self.state()
        state['search_history'].append({'query': 'specific demographic lead', 'target_fields': ['race']})
        field = coverage_from_profile(state, ('race',))['race']
        self.assertEqual(field['status'], 'unresolved')
        self.assertEqual(field['search_queries'], ['specific demographic lead'])
        self.assertIsNone(field['validated_value'])
        self.assertEqual(verification_result(state, ('race',), 'Done')['status'], 'incomplete')
        state['research_assessments']['race']['attempt_refs'] = ['search:1']
        self.assertEqual(verification_result(state, ('race',), 'Done')['status'], 'complete')

    def test_assessment_required_but_cannot_change_observations(self):
        state = self.state()
        state['search_history'].append({'query': 'specific lead', 'target_fields': ['race']})
        without = deepcopy(state)
        without['research_assessments'] = {}
        self.assertEqual(coverage_from_profile(without, ('race',))['race']['status'], 'unresolved')
        self.assertEqual(verification_result(without, ('race',), 'Done')['status'], 'incomplete')

    def test_focused_reread_is_recorded_without_new_search(self):
        state = self.state()
        state['reread_history'] = [{'source_ids': ['s'], 'target_fields': ['race']}]
        field = coverage_from_profile(state, ('race',))['race']
        self.assertEqual(field['status'], 'unresolved')
        self.assertEqual(field['reread_source_ids'], ['s'])
        self.assertEqual(field['search_queries'], [])

    def test_new_source_version_requires_processing_and_blocks_completion(self):
        state = self.state()
        state['sources']['s']['text'] += ' Updated details.'
        state['search_history'].append({'query': 'specific lead', 'target_fields': ['race']})
        field = coverage_from_profile(state, ('race',))['race']
        self.assertEqual(field['pending_source_ids'], ['s'])
        self.assertEqual(field['processed_source_ids'], [])
        self.assertEqual(verification_result(state, ('race',), 'Done')['pending_source_ids'], ['s'])

    def test_extraction_failure_does_not_count_as_successful_reread(self):
        state = self.state()
        state['reread_history'] = [{'source_ids': ['s'], 'target_fields': ['race']}]
        state['extraction_issues'] = [{'source_id': 's', 'reason': 'Invalid reference'}]
        field = coverage_from_profile(state, ('race',))['race']
        self.assertEqual(field['status'], 'blocked')
        self.assertEqual(field['failed_source_ids'], ['s'])
        self.assertEqual(field['processed_source_ids'], [])

    def test_supported_value_and_missing_final_coding_are_computed(self):
        state = self.state()
        state['profile'] = {'victim_1.age': {'value': 47, 'claims': [{'source_id': 's'}]}}
        field = coverage_from_profile(state, ('age',))['victim_1.age']
        self.assertEqual(field['status'], 'supported')
        self.assertEqual(field['validated_value'], 47)
        self.assertFalse(field['coded'])
        self.assertEqual(verification_result(state, ('age',), 'Done')['unaddressed_fields'], ['victim_1.age'])
        state['automatic_coded_fields'] = {'victim_1.age': {'value': 47}}
        self.assertEqual(verification_result(state, ('age',), 'Done')['status'], 'complete')

    def test_planner_cannot_write_coverage_and_finish_requires_explanation(self):
        context = {'required_fields': ['race'], 'field_coverage': {'race': {'status': 'unresolved'}},
                   'sources': [], 'search_history': []}
        plan = {'action': 'finish', 'query': None, 'target_fields': [], 'source_ids': [],
                'reason': 'No useful lead', 'assessments': []}
        with self.assertRaisesRegex(ValueError, 'every non-supported field'):
            validate_research_plan(plan, context)
        plan['assessments'] = [{'field': 'race', 'reason': 'No explicit reporting found.'}]
        validate_research_plan(plan, context)
        plan['assessments'][0]['status'] = 'supported'
        with self.assertRaises(ValueError):
            validate_research_plan(plan, context)


if __name__ == '__main__':
    unittest.main()
