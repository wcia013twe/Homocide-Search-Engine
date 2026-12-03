import tempfile
import unittest
from research_app.research_coverage import (coverage_from_profile, validate_research_plan,
    work_list, source_version, canonical_field, planning_actions)
from research_app.research_session import open_session
import test_comprehensive_research as helpers
from test_comprehensive_research import Planner, finish


class PlanningRecoveryTests(unittest.TestCase):
    def test_work_drops_closing_assessments_but_finish_still_checks_them(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'unresolved',
            'attempt_refs': ['search:1']}}, sources=[], search_history=[])
        proposal = dict(action='search', query='new official record', target_fields=['race'],
            source_ids=[], reason='Look for explicit reporting', assessments=[dict(field='race',
            reason='No answer', attempt_refs=['invented:1'])])
        self.assertEqual(validate_research_plan(proposal, context)['assessments'], [])
        proposal['action'], proposal['query'] = 'finish', None
        with self.assertRaisesRegex(ValueError, 'recorded work'):
            validate_research_plan(proposal, context)

    def test_repeat_recovery_enforces_strategy_and_allows_honest_finish(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'unresolved',
            'attempt_refs': ['search:1']}}, sources=[dict(source_id='s', has_text=True)],
            search_history=[], planning_failures=[dict(category='ValueError',
                proposal={'action': 'fetch'})])
        self.assertEqual(planning_actions(context), ['search', 'finish'])
        proposal = dict(action='reextract', query=None, source_ids=['s'], target_fields=['race'],
            reason='Read again', assessments=[])
        with self.assertRaisesRegex(ValueError, 'Recovery requires'):
            validate_research_plan(proposal, context)
        proposal.update(action='search', query='specific untried lead')
        validate_research_plan(proposal, context)
        validate_research_plan(finish(context), context)
        context['planning_failures'] = []
        self.assertIn('reextract', planning_actions(context))

    def test_fragment_links_are_not_new_work_but_query_variants_are(self):
        source = dict(source_id='s', url='https://example.com/report?id=1',
            links=['https://example.com/report?id=1#main', 'https://example.com/report?id=2#main',
                   'https://user:password@example.com/private'])
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'unresolved'}}, sources=[source], search_history=[])
        self.assertEqual(work_list(context)['fetchable_links'], [{'parent_source_id': 's', 'url': 'https://example.com/report?id=2'}])
        plan = dict(action='fetch', query=source['links'][0], target_fields=['race'], source_ids=['s'], reason='Read', assessments=[])
        with self.assertRaisesRegex(ValueError, 'already retrieved'): validate_research_plan(plan, context)
        plan['query'] = source['links'][1]
        self.assertEqual(validate_research_plan(plan, context)['query'], 'https://example.com/report?id=2')

    def test_adapter_yields_rejection_to_graph_without_nested_retries(self):
        import json
        from unittest.mock import Mock, patch
        from research_app.research_triage import DatabricksTriage
        from research_app.research_coverage import PlanningRejected
        context = dict(research_mode='comprehensive', checkpoint_recovery=True,
            required_fields=['race'], field_coverage={'race': {'status': 'not_investigated'}},
            sources=[], search_history=[{'query': 'seed'}])
        proposal = dict(action='search', query='seed', target_fields=['race'], source_ids=[], reason='Repeat', assessments=[])
        response = Mock(json=Mock(return_value={'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps(proposal)}}], 'usage': {}}))
        with patch('databricks.sdk.WorkspaceClient') as client, patch('research_app.research_triage.requests.post', return_value=response) as post:
            client.return_value.config.host = 'https://example.invalid'
            with self.assertRaises(PlanningRejected) as raised:
                DatabricksTriage('test').plan_queries('seed', [], context)
        post.assert_called_once()
        self.assertEqual(raised.exception.audit['proposal'], proposal)
        self.assertIn('model_response', raised.exception.audit)
        self.assertEqual(raised.exception.audit['category'], 'RepeatedResearchAction')
        context['planning_failures'] = [dict(category='RepeatedResearchAction', proposal={'action': 'reextract'})]
        proposal['query'] = 'fresh targeted record'
        response.json.return_value['choices'][0]['message']['content'] = json.dumps(proposal)
        with patch('databricks.sdk.WorkspaceClient') as client, patch('research_app.research_triage.requests.post', return_value=response) as post:
            client.return_value.config.host = 'https://example.invalid'
            DatabricksTriage('test').plan_queries('seed', [], context)
        request = post.call_args.kwargs['json']
        self.assertEqual(request['response_format']['json_schema']['schema']['properties']['action']['enum'], ['search', 'finish'])
        self.assertIn('RECOVERY STRATEGY', request['messages'][0]['content'])

    def test_unrelated_failure_is_not_a_field_blocker(self):
        state = {'sources': {'bad': {'retrieval_status': 'failed', 'evidence_kind': 'search_excerpt',
            'search_run_id': 'run'}}, 'search_history': [{'query': 'dates', 'search_run_id': 'run', 'target_fields': ['date']}]}
        coverage = coverage_from_profile(state, ('date', 'race'))
        self.assertEqual(coverage['race']['status'], 'not_investigated')
        self.assertEqual(coverage['race']['blocking_source_ids'], [])
        self.assertEqual(coverage['date']['status'], 'blocked')

    def test_action_identity_preserves_subject_and_allows_updated_text(self):
        source = dict(source_id='s', text='old', evidence_kind='source_text', has_text=True)
        fields = ['victim_1.age', 'victim_2.age']
        context = dict(required_fields=fields, field_coverage={f: {'status': 'unresolved'} for f in fields},
            sources=[source], search_history=[], reread_history=[dict(source_ids=['s'], target_fields=['victim_1.age'], source_versions={'s': source_version(source)})])
        plan = dict(action='reextract', query=None, source_ids=['s'], target_fields=['victim_1.age'], reason='Read', assessments=[])
        with self.assertRaises(ValueError): validate_research_plan(plan, context)
        plan['target_fields'] = ['victim_2.age']
        validate_research_plan(plan, context)
        self.assertEqual(canonical_field('age', fields), 'age')
        self.assertEqual(canonical_field('age', fields[:1]), 'victim_1.age')
        source['text'] = 'updated'
        plan['target_fields'] = ['victim_1.age']
        validate_research_plan(plan, context)
        self.assertIn('victim_1.age', work_list(context)['eligible_rereads'][0]['fields'])

    def test_concrete_new_lead_survives_three_misses(self):
        context = dict(required_fields=['race'], field_coverage={'race': {'status': 'unresolved'}},
            sources=[dict(source_id='s')], search_history=[], work_list={'untouched_fields': []},
            progress_feedback={'consecutive_searches_without_validated_evidence': 3})
        plan = dict(action='search', query='official new lead', target_fields=['race'], source_ids=['s'], reason='Source identifies new record', assessments=[])
        validate_research_plan(plan, context)
        plan['source_ids'] = []
        with self.assertRaisesRegex(ValueError, 'change strategy'): validate_research_plan(plan, context)

    def test_recovery_checkpoint_preserves_attempts_and_audit(self):
        def choose(context):
            return {**finish(context), 'action': 'search', 'query': 'seed', 'target_fields': ['race']}
        planner = Planner(choose)
        search, options = helpers.ComprehensiveResearchTests().services(planner)
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                session.execution_seconds = 1000
                def crash(snapshot):
                    if snapshot.values.get('planning_retry'):
                        raise RuntimeError('worker died after saved rejection')
                session.progress = crash
                with self.assertRaisesRegex(RuntimeError, 'worker died'):
                    session.start('recovery', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
                saved = session.inspect('recovery', 'alice').values
                self.assertTrue(saved['profile'])
                self.assertTrue(saved['sources'])
            with open_session(directory, planner, search, **options) as session:
                result = session.retry('recovery', 'alice', 'seed', research_mode='comprehensive')
                self.assertEqual(len(result['planning_rejections']), 3)
                self.assertTrue(all(item.get('artifact_path') for item in result['planning_rejections']))
                self.assertEqual(result['status'], 'ready_for_case_review')
                self.assertEqual(result['profile'], saved['profile'])
                self.assertEqual(result['sources'], saved['sources'])
                self.assertTrue(result['coded_fields'])
                self.assertFalse(session.inspect('recovery', 'alice').next)
        self.assertEqual(len(planner.contexts), 3)
        search.assert_called_once()

    def test_repeated_reread_recovers_to_untouched_field_search(self):
        def choose(context):
            plan = finish(context)
            if not context['reread_history'] or (not context['planning_failures'] and len(context['search_history']) == 1):
                plan.update(action='reextract', source_ids=[context['sources'][0]['source_id']], target_fields=['age'])
            elif context['planning_failures']:
                self.assertIn('race', context['work_list']['untouched_fields'])
                self.assertEqual(planning_actions(context), ['search', 'finish'])
                plan.update(action='search', query='specific demographic lead', target_fields=['race'])
            return plan
        state, search = helpers.ComprehensiveResearchTests().run_graph(Planner(choose))
        self.assertEqual(search.call_count, 2)
        self.assertEqual(state['status'], 'ready_for_case_review')
        self.assertEqual(len(state['planning_rejections']), 1)


if __name__ == '__main__': unittest.main()
