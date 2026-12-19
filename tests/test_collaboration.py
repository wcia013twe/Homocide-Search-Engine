"""Real Postgres transaction tests; set an explicit disposable test DSN to run."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from research_app.collaboration import CaseStore, identifiers, setup
from research_app.gold_fields import GOLD_FIELDS
from research_app.repository import ConflictError


class IdentifierTests(unittest.TestCase):
    def test_exact_keys_exclude_names_and_ambiguous_claims(self):
        self.assertEqual(identifiers({'profile': {'person_identity': {'value': 'Example'}}}), [])
        self.assertEqual(identifiers({'profile': {'case_id': {'value': 'A', 'conflicting': True}}}), [])
        found = identifiers({'profile': {'agency': {'value': 'Police'}, 'case_number': {'value': '123'}}})
        self.assertEqual(found, [('agency_case', '["police", "123"]')])


@unittest.skipUnless(os.environ.get('HR_COLLABORATION_TEST_DSN'), 'Set a disposable Postgres test DSN')
class CollaborationDatabaseTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg import sql
        self.schema = 'collaboration_test_' + uuid4().hex
        self.dsn = os.environ['HR_COLLABORATION_TEST_DSN']
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(self.schema)))
        # Isolate tables in a unique schema; never drop or truncate shared tables.
        from psycopg.conninfo import make_conninfo
        env = patch.dict(os.environ, {'HR_RESEARCH_CHECKPOINT_DSN': make_conninfo(self.dsn, options='-c search_path=' + self.schema)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.drop_schema)
        setup()
        from research_app.investigation_tasks import setup as setup_tasks
        setup_tasks()
        self.alice, self.bob = CaseStore('alice'), CaseStore('bob')
        self.task = {'id': 'run-a', 'actor': 'alice', 'query': 'Example case'}
        self.state = {'profile': {'agency': {'value': 'Example agency'}, 'case_number': {'value': '123'}},
                      'sources': {'source-a': {'title': 'Example evidence', 'text': 'Victim age 47.'}}}
        self.state['profile']['victim_1.age'] = {'value': '47', 'claims': [
            {'claim_id': 'age-claim', 'subject_id': 'victim_1', 'value': '47',
             'source_id': 'source-a', 'passage': 'Victim age 47.'}]}

        self.case_id = self.alice.link_snapshot(self.task, self.state)

    def drop_schema(self):
        import psycopg
        from psycopg import sql
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(self.schema)))

    def test_team_contributes_and_stale_revision_is_rejected(self):
        revision = self.alice.get(self.case_id)['revision']
        self.bob.contribute(self.case_id, revision, 'Victim Age', '47', 'Reported', ['run-a:source-a'], 'Explicit age', claim_ids=['run-a:age-claim'])
        with self.assertRaises(ConflictError):
            self.alice.contribute(self.case_id, revision, 'Victim Age', '48', 'Reported', ['run-a:source-a'], 'Stale edit', claim_ids=['run-a:age-claim'])
        saved = self.alice.get(self.case_id)
        self.assertEqual(saved['fields']['Victim Age']['value'], '47')
        self.assertEqual(saved['history'][0]['actor'], 'bob')
        with self.assertRaises(ValueError):
            self.bob.contribute(self.case_id, saved['revision'], 'Victim Age', '47', 'Reported', ['other:source'], 'Wrong evidence')

    def test_rename_preserves_review_revision_and_rejects_stale_title(self):
        before = self.alice.get(self.case_id)
        self.bob.rename(self.case_id, before['title'], '  Updated case title  ')
        after = self.alice.get(self.case_id)
        self.assertEqual(after['title'], 'Updated case title')
        self.assertEqual(after['revision'], before['revision'])
        self.assertEqual(after['history'], before['history'])
        with self.assertRaises(ConflictError):
            self.alice.rename(self.case_id, before['title'], 'Stale title')
        with self.assertRaises(ValueError):
            self.alice.rename(self.case_id, after['title'], ' ')

        from test_collaboration_ui import click_case_row
        app = self.case_app()
        click_case_row(app, 0)
        app.button(key='edit_case_title').click().run()
        self.assertFalse(app.title)
        next(field for field in app.text_input if field.label == 'Case title').set_value('Title edited in UI')
        next(button for button in app.button if button.label == 'Save title').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value, 'Title edited in UI')
        self.assertEqual(self.alice.get(self.case_id)['title'], 'Title edited in UI')

    @patch('research_app.investigation_tasks.dispatch')
    @patch('research_app.usage_store.settings', return_value={'model_endpoint': 'test', 'search_provider': 'test'})
    def test_lead_submissions_share_one_case_and_retries_do_not_repeat_jobs(self, settings, dispatch):
        from research_app.investigation_tasks import connection, submit
        with connection() as conn:
            conn.execute("INSERT INTO research_leads VALUES ('lead-1','Test Victim','TX','Test',2021)")
            self.assertEqual(conn.execute('SELECT status FROM research_lead_queue').fetchone()['status'], 'Not Started')
        tasks = [{**self.task, 'id': str(uuid4())} for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as executor:
            case_ids = list(executor.map(lambda task: submit(task, lead_id='lead-1'), tasks))
        self.assertEqual(case_ids[0], case_ids[1])
        self.assertEqual(submit(tasks[0], lead_id='lead-1'), case_ids[0])
        self.assertEqual(dispatch.call_count, 2)
        with connection() as conn:
            self.assertEqual(conn.execute('SELECT status FROM research_lead_queue').fetchone()['status'], 'In Review')
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM investigation_commands').fetchone()['n'], 2)
        listed = {case['id']: case for case in self.alice.list_cases()}
        lead_case = listed[case_ids[0]]
        self.assertEqual((lead_case['title'], lead_case['lead_state'], lead_case['lead_county'],
                          lead_case['lead_year']), ('Test Victim', 'TX', 'Test', 2021))
        self.assertIsNone(listed[self.case_id]['lead_state'])
        with connection() as conn:
            conn.execute("UPDATE research_leads SET county='Changed',year=2022 WHERE lead_id='lead-1'")

        case = next(case for case in self.alice.list_cases() if case['id'] == case_ids[0])
        self.assertEqual((case['lead_county'], case['lead_year']), ('Changed', 2022))

        with connection() as conn:
            conn.execute("INSERT INTO research_leads VALUES ('lead-2','Other Victim','TX','Test',2021)")
        with patch('research_app.collaboration.CaseStore._event', side_effect=RuntimeError('failure')):
            with self.assertRaises(RuntimeError):
                submit({**self.task, 'id': 'rollback'}, lead_id='lead-2')
        with connection() as conn:
            self.assertIsNone(conn.execute("SELECT id FROM investigation_tasks WHERE id='rollback'").fetchone())
            self.assertEqual(conn.execute("SELECT status FROM research_lead_queue WHERE lead_id='lead-2'").fetchone()['status'], 'Not Started')

    def test_exact_grouping_and_manual_confirmation(self):
        other = {**self.task, 'id': 'run-b', 'actor': 'bob'}
        self.assertEqual(self.bob.link_snapshot(other, self.state), self.case_id)
        self.assertEqual(len(self.bob.list_cases(mine=True)), 1)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda i: CaseStore('bob').link_snapshot(
                {**self.task, 'id': 'parallel-' + str(i)}, self.state), range(2)))
        self.assertEqual(results, [self.case_id, self.case_id])
        new = self.bob.link_snapshot({**self.task, 'id': 'run-unmatched'}, {'sources': {}})
        self.assertNotEqual(new, self.case_id)
        with self.assertRaises(ValueError):
            self.bob.link_snapshot({**self.task, 'id': 'wrong-target'}, self.state, new, 'Confirmed')
        self.assertEqual(self.bob.link_snapshot({**self.task, 'id': 'confirmed'}, {}, self.case_id, 'Same incident reviewed'), self.case_id)

    def test_concurrent_edit_only_one_wins(self):
        revision = self.alice.get(self.case_id)['revision']
        def edit(actor):
            try:
                CaseStore(actor).contribute(self.case_id, revision, 'Victim Age', '47', 'Reported', ['run-a:source-a'], actor, claim_ids=['run-a:age-claim'])
                return 'saved'
            except ConflictError:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(executor.map(edit, ['alice', 'bob']), ['saved', 'conflict'])

    def test_approval_pins_revision_and_publish_retries(self):
        from research_app.investigation_tasks import connection
        with connection() as conn:
            conn.execute("INSERT INTO research_leads VALUES ('lead-1','Test Victim','TX','Test',2021)")
            conn.execute("UPDATE research_cases SET lead_id='lead-1' WHERE id=%s", [self.case_id])
        with self.assertRaises(ValueError):
            self.alice.approve(self.case_id, self.alice.get(self.case_id)['revision'], 'Incomplete')
        for field in GOLD_FIELDS:
            if field != 'case_id':
                revision = self.alice.get(self.case_id)['revision']
                self.alice.contribute(self.case_id, revision, field, '47' if field == 'Victim Age' else '',
                    'Reported' if field == 'Victim Age' else 'Not Reported', ['run-a:source-a'], 'Checked evidence',
                    claim_ids=['run-a:age-claim'] if field == 'Victim Age' else [])
        revision = self.alice.get(self.case_id)['revision']
        self.bob.approve(self.case_id, revision, 'Checked all fields')
        with connection() as conn:
            self.assertEqual(conn.execute('SELECT status FROM research_lead_queue').fetchone()['status'], 'Completed')
        self.bob.approve(self.case_id, revision, 'Duplicate click')
        case = self.alice.get(self.case_id)
        self.assertEqual(len(case['publications']), 1)
        self.assertEqual(len([h for h in case['history'] if h['action'] == 'approval']), 1)
        self.alice.contribute(self.case_id, revision, 'Victim Age', '47', 'Reported', ['run-a:source-a'], 'New draft', claim_ids=['run-a:age-claim'])
        with connection() as conn:
            self.assertEqual(conn.execute('SELECT status FROM research_lead_queue').fetchone()['status'], 'In Review')
        self.assertEqual(self.alice.publications()[0]['snapshot']['fields']['Victim Age']['value'], '47')
        # Real SQL tests above cover storage; the gold boundary is exercised separately.
        class UnavailableGold:
            def publish(self, snapshot):
                raise RuntimeError('Unavailable warehouse')
        with self.assertLogs('research_app.collaboration', level='ERROR'):
            self.assertFalse(self.alice.publish(self.case_id, revision, UnavailableGold()))
        self.assertEqual(self.alice.publications()[0]['status'], 'failed')
        new_revision = self.alice.get(self.case_id)['revision']
        self.alice.approve(self.case_id, new_revision, 'Updated review')
        with self.assertRaises(ValueError):
            self.alice.publish(self.case_id, revision, UnavailableGold())

    def test_registered_evidence_contribution_reassignment_is_atomic(self):
        import tempfile
        from hashlib import sha256
        from unittest.mock import Mock
        from research_app.evidence_registry import setup as setup_registry, persist_state, annotate_state
        from research_app.investigation_tasks import connection
        from research_app.search_audit import _write_json
        setup_registry()
        source = self.state['sources']['source-a']
        source.update(source_id='source-a', url='https://example.com/report', evidence_kind='source_text',
                      content_sha256=sha256(source['text'].encode()).hexdigest())
        claim = self.state['profile']['victim_1.age']['claims'][0]
        claim.update(locator={'start': 0, 'end': len(source['text']), 'page': None}, content_sha256=source['content_sha256'])
        documents = Mock()
        documents.persist.return_value = 'document-a'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.json'
            source['artifact_path'] = str(path)
            _write_json(path, {'source': source})
            state = persist_state(self.task['id'], self.state, actor='alice', document_store=documents)
            self.alice.link_snapshot(self.task, state)
            revision = self.alice.get(self.case_id)['revision']
            original_assignment = state['profile']['victim_1.age']['claims'][0]['assignment_id']
            with patch.object(self.bob, '_event', side_effect=RuntimeError('Case history unavailable')):
                with self.assertRaisesRegex(RuntimeError, 'Case history unavailable'):
                    self.bob.contribute(self.case_id, revision, 'Victim Age', '47', 'Reported',
                        ['run-a:source-a'], 'Evidence reviewed', claim_ids=['run-a:age-claim'],
                        assignment_ids=[original_assignment])
            with connection() as conn:
                self.assertEqual(conn.execute('SELECT count(*) AS n FROM evidence_field_assignments').fetchone()['n'], 1)
            self.assertEqual(self.alice.get(self.case_id)['revision'], revision)
            self.bob.contribute(self.case_id, revision, 'Victim Age', '47', 'Reported',
                ['run-a:source-a'], 'Evidence reviewed', claim_ids=['run-a:age-claim'],
                assignment_ids=[original_assignment])
            with self.assertRaises(ConflictError):
                self.alice.contribute(self.case_id, revision, 'Victim Age', '47', 'Reported',
                    ['run-a:source-a'], 'Stale revision', claim_ids=['run-a:age-claim'],
                    assignment_ids=[original_assignment])
            fresh = self.alice.get(self.case_id)
            current_claim = fresh['investigations'][0]['snapshot']['profile']['victim_1.age']['claims'][0]
            self.assertNotEqual(current_claim['assignment_id'], original_assignment)
            self.alice.contribute(self.case_id, fresh['revision'], 'Victim Age', '47', 'Reported',
                ['run-a:source-a'], 'Refreshed review', claim_ids=['run-a:age-claim'],
                assignment_ids=[current_claim['assignment_id']])
            latest = annotate_state('run-a', state)['profile']['victim_1.age']['claims'][0]
            self.assertEqual(latest['assigned_field'], 'Victim Age')
            self.assertEqual(latest['passage_id'], state['profile']['victim_1.age']['claims'][0]['passage_id'])


    def test_typed_review_answer_is_stored_without_attributing_a_claim(self):
        decisions = self.decisions()
        decisions['Victim Age'] = {'value': '48', 'status': 'Reported', 'claim_ids': [],
                                  'source_ids': [], 'manual': True}
        case = self.alice.get(self.case_id)
        self.alice.review_and_approve(self.case_id, case['revision'], decisions, 'Reviewed and corrected age.')
        saved = self.alice.get(self.case_id)['fields']['Victim Age']
        published = self.alice.publications()[0]['snapshot']['fields']['Victim Age']
        for field in (saved, published):
            self.assertEqual(field['value'], '48')
            self.assertTrue(field['manual'])
            self.assertFalse(field['claim_ids'])
            self.assertFalse(field['source_ids'])

    def decisions(self):
        return {name: {'status': 'Reported' if name == 'Victim Age' else 'Not Reported',
                       'value': '47' if name == 'Victim Age' else None,
                       'claim_ids': ['run-a:age-claim'] if name == 'Victim Age' else [],
                       'source_ids': ['run-a:source-a']}
                for name in GOLD_FIELDS if name != 'case_id'}

    def test_archive_hides_evidence_and_saved_choices_without_deleting_snapshot(self):
        from research_app.evidence_groups import case_evidence
        from research_app.investigation_tasks import connection, list_case_tasks, setup as setup_tasks
        setup_tasks()
        revision = self.alice.get(self.case_id)['revision']
        self.bob.review_and_approve(self.case_id, revision, self.decisions(), 'Checked evidence')
        self.bob.link_snapshot({'id': 'run-b', 'actor': 'bob', 'query': 'Keep this investigation'},
                               self.state, self.case_id, 'Same case')
        before = self.alice.get(self.case_id)
        revision = self.bob.archive_investigation(self.case_id, 'run-a', before['revision'])
        case = self.alice.get(self.case_id)
        self.assertEqual(case['revision'], revision)
        self.assertEqual(case['fields'], {})
        self.assertEqual([link['investigation_id'] for link in case['investigations']], ['run-b'])
        self.assertEqual([task['id'] for task in list_case_tasks(self.case_id)], ['run-b'])
        fields, sources = case_evidence(case['investigations'], case['fields'])
        self.assertEqual(set(sources), {'run-b:source-a'})
        self.assertEqual([claim['claim_id'] for claim in fields['Victim Age']['claims']], ['run-b:age-claim'])
        self.assertEqual(self.alice.list_cases()[0]['investigations'], 1)
        with connection() as conn:
            archived = conn.execute('SELECT * FROM research_case_investigations WHERE investigation_id=%s', ['run-a']).fetchone()
        self.assertIsNotNone(archived['archived_at'])
        self.assertEqual(archived['snapshot'], self.state)
        # A late worker update cannot resurrect the investigation or change the case revision.
        self.alice.link_snapshot(self.task, {**self.state, 'late_update': True})
        self.assertEqual(self.alice.get(self.case_id)['revision'], revision)
        with self.assertRaises(ConflictError):
            self.alice.review_and_approve(self.case_id, before['revision'], self.decisions(), 'Stale form')
        with self.assertRaises(ValueError):
            self.alice.review_and_approve(self.case_id, revision, self.decisions(), 'Archived evidence')
        self.assertEqual(self.alice.get(self.case_id)['publications'], before['publications'])
        self.alice.archive_investigation(self.case_id, 'run-b', revision)
        self.assertEqual(self.alice.list_cases(), [])
        self.assertEqual(self.alice.list_cases(mine=True), [])

    def test_archive_preserves_unrelated_choices_and_rejects_wrong_case_or_revision(self):
        other = self.bob.link_snapshot({'id': 'other', 'actor': 'bob', 'query': 'Other case'}, {})
        case = self.alice.get(self.case_id)
        with self.assertRaises(ValueError):
            self.alice.archive_investigation(other, 'run-a', self.bob.get(other)['revision'])
        with self.assertRaises(ConflictError):
            self.alice.archive_investigation(self.case_id, 'run-a', case['revision'] - 1)
        from research_app.investigation_tasks import connection
        from psycopg.types.json import Jsonb
        choices = {'City': {'value': 'Orlando', 'source_ids': ['other:source']}}
        with connection() as conn:
            conn.execute('UPDATE research_cases SET fields=%s WHERE id=%s', [Jsonb(choices), self.case_id])
        revision = self.alice.archive_investigation(self.case_id, 'run-a', case['revision'])
        self.assertEqual(self.alice.get(self.case_id)['fields'], choices)
        with self.assertRaises(ValueError):
            self.alice.archive_investigation(self.case_id, 'run-a', revision)

    def test_archive_rolls_back_when_history_cannot_be_saved(self):
        case = self.alice.get(self.case_id)
        with patch.object(self.alice, '_event', side_effect=RuntimeError('History unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'History unavailable'):
                self.alice.archive_investigation(self.case_id, 'run-a', case['revision'])
        self.assertEqual(self.alice.get(self.case_id), case)

    def test_bulk_review_is_atomic_and_unchanged_reapproval_keeps_revision(self):
        decisions = self.decisions()
        revision = self.alice.get(self.case_id)['revision']
        decisions['Victim Age']['claim_ids'] = ['other:claim']
        with self.assertRaises(ValueError):
            self.bob.review_and_approve(self.case_id, revision, decisions, 'Invalid claim')
        case = self.alice.get(self.case_id)
        self.assertEqual(case['revision'], revision)
        self.assertEqual(case['fields'], {})
        self.assertEqual(case['publications'], [])
        self.assertEqual(len(case['history']), 1)
        approved = self.bob.review_and_approve(self.case_id, revision, self.decisions(), 'All evidence reviewed')
        self.assertEqual(approved, revision + 1)
        self.assertEqual(self.alice.get(self.case_id)['publications'][0]['approved_by'], 'bob')
        self.assertEqual(self.alice.review_and_approve(self.case_id, approved, self.decisions(), 'Reopened unchanged'), approved)
        case = self.alice.get(self.case_id)
        self.assertEqual(len(case['publications']), 1)
        self.assertEqual(len(case['history']), 3)
        with self.assertRaises(ConflictError):
            self.alice.review_and_approve(self.case_id, revision, self.decisions(), 'Stale review')

    def test_review_selects_one_person_without_discarding_other_evidence(self):
        self.state['profile']['victim_2.first_name'] = {'value': 'Other', 'claims': [
            {'claim_id': 'other-name', 'subject_id': 'victim_2', 'value': 'Other',
             'source_id': 'source-a', 'passage': 'Other person.'}]}
        self.alice.link_snapshot(self.task, self.state)
        case = self.alice.get(self.case_id)
        choices = self.decisions()
        choices['Victim Name_First'] = dict(value='Other', status='Reported',
            claim_ids=['run-a:other-name'], source_ids=['run-a:source-a'])
        with self.assertRaisesRegex(ValueError, 'multiple people'):
            self.alice.review_and_approve(self.case_id, case['revision'], choices, 'Mixed people')
        self.assertEqual(self.alice.get(self.case_id)['publications'], [])
        choices['Victim Name_First'].update(value=None, status='Unclear', claim_ids=[])
        self.alice.review_and_approve(self.case_id, case['revision'], choices, 'Selected victim one only')
        saved = self.alice.get(self.case_id)
        self.assertEqual(saved['fields']['Victim Age']['value'], '47')
        self.assertIn('victim_2.first_name', saved['investigations'][0]['snapshot']['profile'])

    def test_reapproval_updates_the_published_dataset_record(self):
        from copy import deepcopy
        from psycopg import sql
        from research_app.gold import GOLD_FIELDS as DATASET_FIELDS, GoldStore
        from test_dataset_publication import SqlConnection
        from research_app.investigation_tasks import connection
        with connection() as conn:
            columns = sql.SQL(', ').join(sql.SQL('{} text').format(sql.Identifier(name)) for name in DATASET_FIELDS)
            conn.execute(sql.SQL('CREATE TABLE homicide_gold ({})').format(columns))
        with patch('research_app.gold.TABLE', 'homicide_gold'):
            gold = GoldStore()
            gold._connection = lambda: SqlConnection(os.environ['HR_RESEARCH_CHECKPOINT_DSN'])
            revision = self.alice.get(self.case_id)['revision']
            first = self.alice.review_and_approve(self.case_id, revision, self.decisions(), 'First review')
            self.assertTrue(self.alice.publish(self.case_id, first, gold))
            state = deepcopy(self.state)
            state['profile']['victim_1.age']['claims'][0].update(value='48', passage='Corrected age 48.')
            self.alice.link_snapshot(self.task, state)
            choices = self.decisions()
            choices['Victim Age']['value'] = '48'
            revision = self.alice.get(self.case_id)['revision']
            second = self.bob.review_and_approve(self.case_id, revision, choices, 'Corrected age')
            self.assertTrue(self.bob.publish(self.case_id, second, gold))
            self.assertTrue(self.alice.publish(self.case_id, first, gold))
            with connection() as conn:
                rows = conn.execute('SELECT case_id, "Victim Age" FROM homicide_gold').fetchall()
            self.assertEqual(rows, [{'case_id': self.case_id, 'Victim Age': '48'}])
            receipts = self.alice.get(self.case_id)['publications']
            self.assertEqual([receipt['status'] for receipt in receipts], ['published', 'published'])
            self.assertEqual(receipts[1]['snapshot']['fields']['Victim Age']['value'], '47')

    def test_two_reviewers_cannot_approve_different_drafts_at_the_same_revision(self):
        revision = self.alice.get(self.case_id)['revision']
        def approve(actor):
            try:
                CaseStore(actor).review_and_approve(self.case_id, revision, self.decisions(), actor)
                return 'approved'
            except ConflictError:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(executor.map(approve, ['alice', 'bob']), ['approved', 'conflict'])
        self.assertEqual(len(self.alice.get(self.case_id)['publications']), 1)

    def case_app(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string('''
import streamlit as st
from research_app.cases import case_listing, render
if 'case_test_initialized' not in st.session_state:
    case_listing.clear()
    st.session_state['case_test_initialized'] = True
st.session_state.setdefault('research_user', 'bob')
render({}, lambda: None)
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def test_case_library_opens_three_tabs_without_default_conflict_choice(self):
        from copy import deepcopy
        state = deepcopy(self.state)
        state['profile']['victim_1.age']['claims'][0]['value'] = '48'
        self.bob.link_snapshot({'id': 'run-b', 'actor': 'bob', 'query': 'Age verification'}, state, self.case_id, 'Same case')
        app = self.case_app()
        self.assertEqual(len(app.tabs), 0)
        from test_collaboration_ui import click_case_row
        click_case_row(app, 0)
        self.assertFalse(app.exception)
        self.assertEqual([tab.label for tab in app.tabs], ['Investigations', 'Review', 'Sources'])
        key = f"case_review_{self.case_id}_{self.alice.get(self.case_id)['revision']}:choice:Victim Age"
        self.assertFalse(any(radio.key == key for radio in app.radio))
        app.session_state['case_tabs_' + self.case_id] = 'Review'
        app.run()
        self.assertIsNone(app.radio(key=key).value)

    def test_direct_review_route_ignores_library_filters_and_approved_case_stays_openable(self):
        revision = self.alice.get(self.case_id)['revision']
        approved = self.alice.review_and_approve(self.case_id, revision, self.decisions(), 'Reviewed')
        app = self.case_app()
        self.assertEqual(app.dataframe[0].value['Status'].tolist(), ['In Review'])
        app.text_input[0].set_value('no matching case').run()
        app.session_state['case_to_open'] = self.case_id
        app.session_state['case_tab_to_open'] = 'Review'
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['case_tabs_' + self.case_id], 'Review')
        key = f"case_review_{self.case_id}_{approved}:choice:Victim Age"
        self.assertEqual(app.radio(key=key).value, 0)
        self.assertEqual(self.alice.get(self.case_id)['revision'], approved)


if __name__ == '__main__':
    unittest.main()
