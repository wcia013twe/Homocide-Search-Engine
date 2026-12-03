"""Worker behavior around real checkpointed graphs and external boundaries."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from research_app.research_session import open_session
from research_app.search_provider import SearchResponse, SearchResult
from research_app.worker import execute
from research_app.investigation_tasks import enqueue
from research_app.repository import ConflictError


class WorkerTests(unittest.TestCase):
    def test_incomplete_retry_reopens_planning_without_replaying_saved_search(self):
        from test_comprehensive_research import ComprehensiveResearchTests, Planner, finish as finish_plan
        planner = Planner(finish_plan)
        search, options = ComprehensiveResearchTests().services(planner)
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, planner, search, **options) as session:
                state = session.start('incomplete', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
                session.graph.update_state(session._config('incomplete'),
                    {'status': 'research_incomplete', 'budget_exhausted': 'Prior limit'}, as_node='final_coding')
                count = len(planner.contexts)
            with open_session(directory, planner, search, **options) as session:
                result = session.retry('incomplete', 'alice', 'seed', research_mode='comprehensive')
                self.assertGreater(len(planner.contexts), count)
                # Reopening planning cannot manufacture a targeted race investigation.
                self.assertEqual(result['status'], 'ready_for_case_review')
                self.assertEqual(result['research_verification']['status'], 'incomplete')
                self.assertIn('race', result['research_verification']['unaddressed_fields'])
                self.assertEqual(result['search_history'], state['search_history'])
                self.assertFalse(result['budget_exhausted'])
        search.assert_called_once()

    def test_execution_slice_resumes_saved_nodes_without_repeating_search(self):
        from research_app.research_session import ResearchExecutionYielded
        search = Mock(return_value=SearchResponse('exa', 'seed', {}, {}, ()))
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, lambda *args: {}, search) as session:
                session.execution_seconds = 0
                with self.assertRaises(ResearchExecutionYielded):
                    session.start('sliced', 'alice', 'seed', automatic_searches=True, research_mode='comprehensive')
                self.assertTrue(session.inspect('sliced', 'alice').next)
                self.assertEqual(session.inspect('sliced', 'alice').values['research_mode'], 'comprehensive')
            for _ in range(10):
                with open_session(directory, lambda *args: {}, search) as session:
                    session.execution_seconds = 0
                    try:
                        state = session.retry('sliced', 'alice', 'seed', research_mode='comprehensive')
                    except ResearchExecutionYielded:
                        continue
                    self.assertFalse(session.inspect('sliced', 'alice').next)
                    break
            else:
                self.fail('Checkpointed investigation did not reach completion')
        search.assert_called_once()

    def test_slice_finish_atomically_enqueues_same_investigation(self):
        from research_app.worker import finish
        conn = Mock()
        conn.transaction.return_value.__enter__ = Mock()
        conn.transaction.return_value.__exit__ = Mock()
        command = dict(id='slice-one', investigation_id='incident', actor='alice')
        finish(conn, command, 'queued')
        statements = conn.execute.call_args_list
        insert = next(call for call in statements if 'INSERT INTO investigation_commands' in call.args[0])
        self.assertEqual(insert.args[1][1:3], ['incident', 'alice'])
        self.assertEqual(insert.args[1][3].obj, {'action': 'retry'})
        self.assertIn('ON CONFLICT', insert.args[0])
        self.assertTrue(any('execution_yield' in str(call) for call in statements))

    def test_comprehensive_yield_is_queued_not_finished(self):
        from research_app.research_session import ResearchExecutionYielded
        task = dict(id='incident', actor='alice', query='seed', research_mode='comprehensive')
        snapshot = SimpleNamespace(values={'researcher': 'alice'}, next=('discover',), tasks=[])
        with patch('research_app.worker.tasks.get_task', return_value=task), \
             patch('research_app.worker.open_hosted_session') as opened, \
             patch('research_app.worker.persist_progress', return_value=snapshot.values), \
             patch('research_app.collaboration.CaseStore'):
            session = opened.return_value.__enter__.return_value
            session.start.side_effect = ResearchExecutionYielded()
            session.inspect.return_value = snapshot
            self.assertEqual(execute(dict(kind='start', actor='alice', investigation_id='incident', payload={})), 'queued')
            self.assertEqual(opened.call_args.kwargs['research_mode'], 'comprehensive')

    def test_status_only_checkpoints_do_not_register_unchanged_evidence(self):
        from copy import deepcopy
        task = {'id': 'incident', 'actor': 'alice', 'query': 'seed'}
        state = {'sources': {'source': {'text': 'evidence'}}, 'profile': {}, 'field_decisions': []}
        first = SimpleNamespace(values=state, next=('plan_next_queries',), tasks=[])
        planning = SimpleNamespace(values={**deepcopy(state), 'query': 'follow up'}, next=('discover',), tasks=[])
        changed = SimpleNamespace(values={**deepcopy(state), 'profile': {'age': {'value': 47}}}, next=(), tasks=[])
        with patch('research_app.worker.tasks.get_task', return_value=task), \
             patch('research_app.worker.tasks.connection'), \
             patch('research_app.worker.open_hosted_session') as opened, \
             patch('research_app.worker.persist_progress', return_value={}) as persist, \
             patch('research_app.collaboration.CaseStore'):
            session = opened.return_value.__enter__.return_value
            session.start.side_effect = lambda *a, **k: [session.progress(s) for s in (first, planning, changed)]
            session.inspect.return_value = changed
            execute({'kind': 'start', 'actor': 'alice', 'investigation_id': 'incident', 'payload': {}})
        self.assertEqual([call.args[2] for call in persist.call_args_list], [first, changed, changed])

    def test_recovery_enqueue_rejects_active_finished_stale_and_unowned_requests(self):
        cases = [
            ({'status': 'running', 'revision': 2}, 2, None, ConflictError),
            ({'status': 'finished', 'revision': 2}, 2, None, ConflictError),
            ({'status': 'awaiting_review', 'revision': 2}, 2, None, ConflictError),
            ({'status': 'failed', 'revision': 2}, 1, None, ConflictError),
            ({'status': 'failed', 'revision': 2}, 2, {'active': True}, ConflictError),
            (None, 2, None, ValueError),
        ]
        for task, revision, active, error in cases:
            with self.subTest(task=task, revision=revision, active=active), \
                 patch('research_app.investigation_tasks.connection') as connection, \
                 patch('research_app.investigation_tasks.dispatch') as dispatch:
                conn = connection.return_value.__enter__.return_value
                conn.execute.return_value.fetchone.side_effect = [task, active]
                with self.assertRaises(error):
                    enqueue('incident', 'alice', 'resume', {'action': 'retry'}, expected_revision=revision)
                self.assertFalse(any('INSERT' in call.args[0] for call in conn.execute.call_args_list))
                dispatch.assert_not_called()

    def test_recovery_enqueue_accepts_failed_and_interrupted_owners(self):
        for status in ('failed', 'interrupted', 'research_incomplete'):
            with self.subTest(status=status), patch('research_app.investigation_tasks.connection') as connection, \
                 patch('research_app.investigation_tasks.dispatch') as dispatch:
                conn = connection.return_value.__enter__.return_value
                conn.execute.return_value.fetchone.side_effect = [{'status': status, 'revision': 2}, None]
                enqueue('incident', 'alice', 'resume', {'action': 'retry'}, expected_revision=2)
                lookup = conn.execute.call_args_list[0]
                self.assertIn('actor=%s FOR UPDATE', lookup.args[0])
                self.assertEqual(lookup.args[1], ['incident', 'alice'])
                self.assertTrue(any('INSERT INTO investigation_commands' in call.args[0]
                                    for call in conn.execute.call_args_list))
                dispatch.assert_called_once()

    def test_recovery_command_continues_saved_session_instead_of_starting_again(self):
        task = dict(id='incident', actor='alice', query='Saved query', search_provider='Brave')
        snapshot = SimpleNamespace(values={'researcher': 'alice'}, tasks=[])
        with patch('research_app.worker.tasks.get_task', return_value=task), \
             patch('research_app.worker.open_hosted_session') as opened, \
             patch('research_app.worker.persist_progress', return_value=snapshot.values), \
             patch('research_app.collaboration.CaseStore'):
            session = opened.return_value.__enter__.return_value
            session.inspect.return_value = snapshot
            status = execute(dict(kind='resume', actor='alice', investigation_id='incident', payload={'action': 'retry'}))
            self.assertEqual(status, 'finished')
            session.retry.assert_called_once()
            self.assertEqual(session.retry.call_args.args[1:], ('alice', 'Saved query', 'Brave'))
            session.start.assert_not_called()
            session.resume.assert_not_called()

    def test_node_progress_observes_saved_state_and_pause(self):
        response = SearchResponse('exa', 'seed', {}, {}, (SearchResult('Report', 'https://example.invalid', 'evidence'),))
        triage = lambda query, results: {'assessments': [{'result_rank': 1, 'label': 'uncertain',
            'reason': 'Check source', 'duplicate_of_rank': None}], 'next_queries': []}
        observed = []
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, triage, lambda provider, query: response) as session:
                session.progress = lambda snapshot: observed.append(snapshot)
                session.start('worker-case', 'alice', 'seed')
                self.assertTrue(any(snapshot.values.get('search_count') == 1 for snapshot in observed))
                self.assertTrue(any(task.interrupts for task in session.inspect('worker-case', 'alice').tasks))
            with open_session(directory, triage) as session:
                self.assertEqual(session.inspect('worker-case', 'alice').values['search_count'], 1)
        self.assertEqual(len(observed), 1)

    def test_publication_failure_does_not_claim_success(self):
        with patch('research_app.collaboration.CaseStore') as store:
            store.return_value.publish.return_value = False
            with self.assertRaisesRegex(RuntimeError, 'Publication failed'):
                execute({'kind': 'publish', 'actor': 'alice', 'payload': {'case_id': 'case-a', 'revision': 2}})
            store.return_value.publish.assert_called_once_with('case-a', 2)

    def test_start_uses_stored_task_owner_and_saved_projection(self):
        task = {'id': 'incident', 'actor': 'alice', 'query': 'A single incident'}
        snapshot = SimpleNamespace(values={'researcher': 'alice'}, tasks=[SimpleNamespace(interrupts=['review'])])
        with patch('research_app.worker.tasks.get_task', return_value=task), patch('research_app.worker.open_hosted_session') as opened, patch('research_app.worker.persist_progress', return_value={'researcher': 'alice'}) as persist, patch('research_app.collaboration.CaseStore') as cases:
            session = opened.return_value.__enter__.return_value
            session.inspect.return_value = snapshot
            status = execute({'kind': 'start', 'actor': 'alice', 'investigation_id': 'incident', 'payload': {}})
            self.assertEqual(status, 'awaiting_review')
            session.start.assert_called_once()
            self.assertEqual(session.start.call_args.args[1:], ('alice', 'A single incident', 'Exa'))
            self.assertEqual(session.start.call_args.kwargs, {'automatic_searches': True})
            cases.return_value.link_snapshot.assert_called_once_with(task, {'researcher': 'alice'})
            persist.assert_called_once_with('incident', 'alice', snapshot)

    def test_dispatch_triggers_job_without_waiting_for_completion(self):
        from research_app.investigation_tasks import dispatch
        with patch.dict('os.environ', {'HR_RESEARCH_WORKER_JOB_ID': '123'}), patch('databricks.sdk.WorkspaceClient') as client:
            dispatch()
            client.return_value.jobs.run_now.assert_called_once_with(job_id=123)
            client.return_value.jobs.run_now.return_value.result.assert_not_called()

    def test_trigger_failure_leaves_scheduled_recovery_available(self):
        from research_app.investigation_tasks import dispatch
        with patch.dict('os.environ', {'HR_RESEARCH_WORKER_JOB_ID': '123'}), patch('databricks.sdk.WorkspaceClient', side_effect=RuntimeError('Unavailable')):
            with self.assertLogs('research_app.investigation_tasks', level='ERROR'):
                dispatch()
