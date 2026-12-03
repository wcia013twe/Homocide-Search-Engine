"""Comprehensive research follows field coverage rather than a round counter."""
from copy import deepcopy
from functools import partial
import tempfile
import unittest
from unittest.mock import Mock, patch

from research_app.research_coverage import validate_research_plan, verification_result
from research_app.research_session import open_session
from research_app.search_provider import SearchResponse, SearchResult
from research_app.source_collection import collect_sources
from test_research_profile import answer


def finish(context, **updates):
    assessments = [dict(field=name, reason='Reviewed available reporting; no further useful lead.', attempt_refs=field.get('attempt_refs', []))
                   for name, field in context['field_coverage'].items() if field['status'] != 'supported']
    return dict(action='finish', query=None, source_ids=[], target_fields=[], reason='All fields considered.',
                assessments=assessments, **updates)


class Planner:
    def __init__(self, choose):
        self.choose, self.contexts = choose, []

    def __call__(self, query, results):
        return dict(assessments=[dict(result_rank=r['result_rank'], label='candidate_evidence',
            reason='Relevant', duplicate_of_rank=None) for r in results], next_queries=[])

    def plan_queries(self, query, results, context):
        self.contexts.append(deepcopy(context))
        return self.choose(context)


class ComprehensiveResearchTests(unittest.TestCase):
    def test_delivery_deadline_saves_partial_results_and_explicit_retry_gets_new_window(self):
        planner = Planner(finish)
        search, options = self.services(planner)
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                session.execution_seconds = 1000
                expired = []
                def expire_after_evidence(snapshot):
                    if snapshot.values.get('profile') and not expired:
                        expired.append(True)
                        session.graph.update_state(session._config('delivery'),
                            {'research_pass_started_at': '2000-01-01T00:00:00+00:00'})
                session.progress = expire_after_evidence
                state = session.start('delivery', 'alice', 'seed', automatic_searches=True,
                                      research_mode='comprehensive')
                self.assertTrue(state['coded_fields'])
                self.assertEqual(state['status'], 'ready_for_case_review')
                self.assertEqual(state['research_verification']['status'], 'incomplete')
                self.assertIn('delivery deadline', state['stop_reason'])
                self.assertFalse(planner.contexts)
            with open_session(directory, planner, search, **options) as session:
                continued = session.retry('delivery', 'alice', 'seed', research_mode='comprehensive')
                self.assertNotEqual(continued['research_pass_started_at'], state['research_pass_started_at'])
                self.assertTrue(planner.contexts)
                self.assertEqual(continued['sources'], state['sources'])
        search.assert_called_once()

    def test_repeated_fact_corroboration_does_not_reset_stall_counter(self):
        from research_app.research_coverage import supported_facts
        first = {'age': {'claims': [{'claim_id': 'a', 'value': '47', 'source_id': 's'}]}}
        repeated = {'age': {'claims': [{'claim_id': 'b', 'value': ' 47 ', 'source_id': 'other'}]}}
        self.assertEqual(supported_facts(first), supported_facts(repeated))
        self.assertFalse(supported_facts({}) - supported_facts(first))

    def test_incomplete_without_coded_results_is_not_ready(self):
        planner = Planner(finish)
        search, options = self.services(planner)
        options['coding_pass'] = lambda *args: {}
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                state = session.start('empty-coding', 'alice', 'seed', automatic_searches=True,
                                      research_mode='comprehensive')
        self.assertEqual(state['status'], 'research_incomplete')
        self.assertEqual(state['research_verification']['status'], 'incomplete')
        self.assertFalse(state['coded_fields'])

    def test_discovered_document_is_fetched_without_another_search(self):
        def choose(context):
            plan = finish(context)
            if len(context['sources']) == 1:
                plan.update(action='fetch', query='https://example.invalid/report.pdf',
                    source_ids=[context['sources'][0]['source_id']], target_fields=['race'])
            self.assertIn('progress_feedback', context)
            return plan
        planner = Planner(choose)
        search, options = self.services(planner)
        fetch = Mock(side_effect=lambda url: dict(text='Age 47.', links=[] if url.endswith('.pdf') else ['https://example.invalid/report.pdf']))
        options['collect_sources'] = partial(collect_sources, fetch=fetch)
        options['extract_claims'] = lambda seed, sources: [dict(claim_id='age-' + key,
            subject_id='victim_1', field='age', value=47, source_id=key, passage='Age 47.') for key in sources]
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                state = session.start('fetch-case', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
        search.assert_called_once()
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(state['sources']), 2)
        document = next(s for s in state['sources'].values() if s['url'].endswith('.pdf'))
        self.assertIn('discovered_from', document['search_results'][0])
        self.assertNotIn('result_rank', document['search_results'][0])
        self.assertEqual(state['status'], 'ready_for_case_review')

    def test_fetch_rejects_invented_and_previously_attempted_urls(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'unresolved'}},
            search_history=[], sources=[dict(source_id='s', url='https://example.invalid/index', links=['https://example.invalid/report.pdf'])])
        plan = dict(action='fetch', query='https://example.invalid/private', target_fields=['race'], source_ids=['s'], reason='Read report', assessments=[])
        with self.assertRaisesRegex(ValueError, 'exact discovered link'):
            validate_research_plan(plan, context)
        plan['query'] = 'https://example.invalid/report.pdf'
        validate_research_plan(plan, context)
        context['sources'].append(dict(source_id='failed', url=plan['query'], retrieval_status='failed'))
        with self.assertRaisesRegex(ValueError, 'already retrieved or failed'):
            validate_research_plan(plan, context)

    def test_planner_receives_rejected_candidates_instead_of_only_blank_fields(self):
        planner = Planner(finish)
        search, options = self.services(planner)
        options['decide_claims'] = lambda seed, claims, *args: {
            'answers': {c['claim_id']: {**answer('leave_empty'), 'reason': 'Wrong person.'} for c in claims}}
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                session.start('rejected-case', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
        rejected = planner.contexts[-1]['rejected_candidates']['age']
        self.assertEqual(rejected[0]['reason'], 'Wrong person.')
        self.assertEqual(rejected[0]['value'], 47)

    def test_validation_batches_survive_failure_and_reopen(self):
        planner = Planner(finish)
        search, options = self.services(planner)
        options['extract_claims'] = lambda seed, sources: [dict(claim_id='age' + str(i),
            subject_id='victim_1', field='age', value=47, source_id=next(iter(sources)), passage='Age 47.')
            for i in range(17)]
        calls = []
        def decide(seed, claims, *args):
            calls.append([c['claim_id'] for c in claims])
            if len(calls) == 2:
                raise TimeoutError('transient validation failure')
            return {'answers': {c['claim_id']: answer() for c in claims}}
        options['decide_claims'] = decide
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                with self.assertRaises(TimeoutError):
                    session.start('batch-case', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
            with open_session(directory, planner, search, **options) as session:
                state = session.retry('batch-case', 'alice', 'seed', research_mode='comprehensive')
        self.assertEqual([len(batch) for batch in calls], [8, 8, 8, 1])
        self.assertEqual(calls[1], calls[2])
        self.assertEqual(sum(batch == calls[0] for batch in calls), 1)
        self.assertFalse(state['validation_pending'])
        search.assert_called_once()

    def services(self, planner, extract=None):
        search = Mock(side_effect=lambda provider, query: SearchResponse('exa', query, {}, {}, (
            SearchResult('Report', 'https://example.invalid/report', 'Age 47.'),)))
        def extraction(seed, sources):
            return [dict(claim_id='age', subject_id='victim_1', field='age', value=47,
                         source_id=next(iter(sources)), passage='Age 47.')]
        options = dict(extract_claims=extract or extraction,
            collect_sources=partial(collect_sources, fetch=lambda url: {'text': 'Age 47.'}),
            decide_claims=lambda seed, claims, *args: {'answers': {c['claim_id']: answer() for c in claims}},
            coding_pass=lambda seed, profile, sources, fields: {
                name: dict(value=field['value']) for name, field in profile.items() if field.get('value') is not None},
            required_fields=('age', 'race'))
        return search, options

    def run_graph(self, planner, *, extract=None):
        search, options = self.services(planner, extract)
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, max_searches=1, **options) as session:
                session.actor[0] = 'alice'
                result = session._invoke(dict(query='seed', researcher='alice', automatic_searches=True,
                    research_mode='comprehensive', research_started_at='2020-01-01T00:00:00+00:00'), session._config('case'))
        return result, search

    def test_replans_after_every_search_beyond_round_and_no_gain_limits(self):
        def choose(context):
            plan = finish(context)
            if len(context['search_history']) < 4:
                plan.update(action='search', query='lead ' + str(len(context['search_history'])), target_fields=['race'])
            return plan
        planner = Planner(choose)
        state, search = self.run_graph(planner)
        self.assertEqual(search.call_count, 4)
        self.assertEqual(state['search_round'], 4)
        self.assertEqual(state['status'], 'ready_for_case_review')
        self.assertEqual(state['research_verification']['status'], 'complete')
        self.assertTrue(planner.contexts[-1]['verification'])
        self.assertEqual(state['field_coverage']['race']['status'], 'unresolved')
        self.assertNotIn('profile', planner.contexts[-1])
        self.assertIn('validated_evidence', planner.contexts[-1])
        self.assertIn('processed_source_ids', planner.contexts[-1]['source_processing'])
        self.assertNotIn('processed_source_ids', planner.contexts[-1]['field_coverage']['race'])
        self.assertIn('race', state['research_assessments'])
        self.assertNotEqual(state['field_coverage']['race']['reason'], state['research_assessments']['race']['reason'])

    def test_unproductive_searches_end_in_review_after_all_fields_attempted(self):
        def choose(context):
            return {**finish(context), 'action': 'search',
                'query': 'lead ' + str(len(context['search_history'])), 'target_fields': ['race']}
        state, search = self.run_graph(Planner(choose))
        self.assertEqual(search.call_count, 4)
        self.assertEqual(state['status'], 'ready_for_case_review')
        self.assertEqual(state['evidence_stall_searches'], 3)
        self.assertTrue(state['coded_fields'])
        self.assertIn('no validated evidence', state['stop_reason'])

    def test_resume_reopens_stalled_run_and_resets_progress_guard(self):
        def choose(context):
            return {**finish(context), 'action': 'search',
                'query': 'lead ' + str(len(context['search_history'])), 'target_fields': ['race']}
        planner = Planner(choose)
        search, options = self.services(planner)
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                first = session.start('resume-stall', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
            with open_session(directory, planner, search, **options) as session:
                second = session.retry('resume-stall', 'alice', 'seed', research_mode='comprehensive')
                self.assertFalse(session.inspect('resume-stall', 'alice').next)
        self.assertEqual(first['search_count'], 4)
        self.assertEqual(second['search_count'], 7)
        self.assertEqual(second['status'], 'ready_for_case_review')
        self.assertEqual(search.call_count, 7)
        self.assertEqual(len(second['continuation_history']), 1)
        self.assertEqual(len(second['planning_rejections']), 6)

    def test_new_captures_of_same_fact_do_not_keep_search_running(self):
        def choose(context):
            plan = finish(context)
            if len(context['search_history']) < 6:
                plan.update(action='search', query='lead ' + str(len(context['search_history'])), target_fields=['race'])
            return plan
        planner = Planner(choose)
        search, options = self.services(planner)
        search.side_effect = lambda provider, query: SearchResponse('exa', query, {}, {}, (
            SearchResult('Report', 'https://example.invalid/' + query.replace(' ', '-'), 'Age 47.'),))
        options['extract_claims'] = lambda seed, sources: [dict(claim_id='age-' + key,
            subject_id='victim_1', field='age', value=47, source_id=key, passage='Age 47.') for key in sources]
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, max_searches=1, **options) as session:
                state = session.start('productive-case', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
        self.assertEqual(search.call_count, 4)
        self.assertEqual(state['status'], 'ready_for_case_review')
        self.assertEqual(state['evidence_stall_searches'], 3)

    def test_stalled_planning_and_verification_preserve_reviewable_findings(self):
        from research_app.research_coverage import ResearchPlanningStalled
        for verification in (False, True):
            with self.subTest(verification=verification):
                def choose(context):
                    if context['verification'] == verification:
                        raise ResearchPlanningStalled('Planner repeated completed work.')
                    return finish(context)
                state, search = self.run_graph(Planner(choose))
                self.assertEqual(state['status'], 'ready_for_case_review')
                self.assertEqual(state['research_verification']['status'], 'incomplete')
                self.assertIn('repeated completed work', state['stop_reason'])
                self.assertTrue(state['coded_fields'])
                search.assert_called_once()

    def test_final_verification_can_return_to_research(self):
        def choose(context):
            plan = finish(context)
            if context['verification'] and len(context['search_history']) == 1:
                plan.update(action='search', query='verify gap', target_fields=['race'],
                            source_ids=[context['sources'][0]['source_id']])
            return plan
        planner = Planner(choose)
        search, options = self.services(planner)
        options['coding_pass'] = coding = Mock(wraps=options['coding_pass'])
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                state = session.start('verify-gap', 'alice', 'seed', automatic_searches=True,
                                      research_mode='comprehensive')
        self.assertEqual(search.call_count, 2)
        self.assertEqual([c['verification'] for c in planner.contexts], [False, True, False, True])
        self.assertEqual(state['research_verification']['status'], 'complete')
        coding.assert_called_once()

    def test_allowance_exhausted_during_verification_still_delivers_coded_findings(self):
        from research_app.usage_store import ResearchAllowanceReached

        def choose(context):
            if context['verification']:
                raise ResearchAllowanceReached('Research usage allowance reached.')
            return finish(context)

        state, search = self.run_graph(Planner(choose))
        self.assertEqual(state['status'], 'ready_for_case_review')
        self.assertEqual(state['research_verification']['status'], 'incomplete')
        self.assertIn('usage allowance reached', state['stop_reason'])
        self.assertTrue(state['coded_fields'])
        search.assert_called_once()

    def test_reread_reuses_sources_without_repeating_search(self):
        def choose(context):
            plan = finish(context)
            if not context['reread_history']:
                plan.update(action='reextract', source_ids=[context['sources'][0]['source_id']], target_fields=['race'])
            return plan
        extraction = Mock(side_effect=lambda seed, sources: [dict(claim_id='age', subject_id='victim_1',
            field='age', value=47, source_id=next(iter(sources)), passage='Age 47.')])
        state, search = self.run_graph(Planner(choose), extract=extraction)
        self.assertEqual(search.call_count, 1)
        self.assertEqual(extraction.call_count, 2)
        self.assertEqual(len(state['extracted_claims']), 1)
        self.assertEqual(len(state['reread_history']), 1)

    def test_unexamined_field_cannot_be_declared_complete(self):
        state = {'research_assessments': {'race': {'reason': 'No further leads.'}},
                 'research_plan': {'action': 'finish', 'assessments': [{'field': 'race', 'reason': 'No further leads.'}]}}
        result = verification_result(state, ('race',), 'Model says done')
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('race', result['unaddressed_fields'])

    def test_plan_rejects_model_coverage_and_missing_finish_assessments(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'not_investigated', 'source_ids': []}},
                       sources=[], search_history=[{'query': 'seed'}])
        plan = finish(context)
        plan['assessments'][0]['status'] = 'supported'
        with self.assertRaises(ValueError):
            validate_research_plan(plan, context)
        plan = finish(context)
        plan['source_ids'] = ['invented']
        with self.assertRaises(ValueError):
            validate_research_plan(plan, context)
        plan = finish(context)
        plan['assessments'] = []
        with self.assertRaises(ValueError):
            validate_research_plan(plan, context)

    def test_search_planner_does_not_need_to_restate_coverage(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'not_investigated', 'source_ids': []}},
                       sources=[], search_history=[{'query': 'seed'}])
        plan = dict(action='search', query='new evidence', source_ids=[], target_fields=['race'],
                    reason='Follow a concrete lead.', assessments=[])
        self.assertEqual(validate_research_plan(plan, context)['assessments'], [])

    def test_duplicate_query_is_rejected(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'not_investigated', 'source_ids': []}},
                       sources=[], search_history=[{'query': 'seed'}])
        plan = finish(context)
        plan.update(action='search', query=' SEED ')
        with self.assertRaisesRegex(ValueError, 'already completed'):
            validate_research_plan(plan, context)

    def test_failed_extraction_prevents_completion(self):
        state = {'field_coverage': {'race': dict(status='unresolved', reason='Searched', source_ids=[], search_queries=['seed'])},
                 'extraction_issues': [{'source_id': 's', 'reason': 'invalid reference'}]}
        self.assertEqual(verification_result(state, ('race',), 'Checked')['status'], 'incomplete')

    def test_repeated_reread_is_rejected(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'not_investigated', 'source_ids': []}},
            sources=[dict(source_id='s', evidence_kind='source_text', has_text=True)],
            search_history=[{'query': 'seed'}], reread_history=[dict(source_ids=['s'], target_fields=['race'])])
        plan = finish(context)
        plan.update(action='reextract', source_ids=['s'], target_fields=['race'])
        with self.assertRaisesRegex(ValueError, 'already reread'):
            validate_research_plan(plan, context)

    def test_model_adapter_classifies_exhausted_duplicate_corrections(self):
        import json
        from research_app.research_triage import DatabricksTriage
        from research_app.research_coverage import ResearchPlanningStalled
        context = dict(research_mode='comprehensive', required_fields=['race'],
            field_coverage={'race': {'status': 'not_investigated', 'source_ids': []}},
            sources=[], search_history=[{'query': 'seed'}])
        duplicate = {**finish(context), 'action': 'search', 'query': 'seed', 'target_fields': ['race']}
        response = Mock(json=Mock(return_value=dict(choices=[dict(finish_reason='stop',
            message=dict(content=json.dumps(duplicate)))], usage={})))
        with patch('databricks.sdk.WorkspaceClient') as client, patch('research_app.research_triage.requests.post', return_value=response) as post:
            client.return_value.config.host = 'https://example.invalid'
            with self.assertRaisesRegex(ResearchPlanningStalled, 'after two corrections'):
                DatabricksTriage('test-model').plan_queries('seed', [], context)
        self.assertEqual(post.call_count, 3)

    def test_model_adapter_repairs_missing_field_coverage_without_repeating_search(self):
        import json
        from research_app.research_triage import DatabricksTriage
        context = dict(research_mode='comprehensive', required_fields=['race'],
            field_coverage={'race': {'status': 'not_investigated', 'source_ids': []}},
            sources=[], search_history=[{'query': 'seed'}])
        valid = finish(context)
        invalid = {**valid, 'assessments': []}
        responses = [Mock(json=Mock(return_value=dict(choices=[dict(finish_reason='stop',
            message=dict(content=json.dumps(plan)))], usage={}))) for plan in (invalid, valid)]
        with patch('databricks.sdk.WorkspaceClient') as client, patch('research_app.research_triage.requests.post', side_effect=responses) as post:
            client.return_value.config.host = 'https://example.invalid'
            result = DatabricksTriage('test-model').plan_queries('seed', [], context)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(result['action'], 'finish')
        self.assertEqual(len(result['correction_attempts']), 1)
        request = post.call_args.kwargs['json']
        self.assertIn('assessments', request['response_format']['json_schema']['schema']['properties'])
        self.assertNotIn('field_reviews', request['response_format']['json_schema']['schema']['properties'])
        self.assertNotIn('target_gap must', request['messages'][0]['content'])


if __name__ == '__main__':
    unittest.main()
