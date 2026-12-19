"""Navigation and service-unavailable states need no live database."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


def click_case_row(app, row):
    # AppTest exposes the table, but has no public click method for button cells.
    widget_id = app.dataframe[0].proto.button_click_widgets['Case']
    states = app._tree.get_widget_states()
    event = states.widgets.add(id=widget_id)
    event.string_trigger_value.data = json.dumps({'row': row, 'label': app.dataframe[0].value.iloc[row]['Case']})
    app._run(states)


class CollaborationUITests(unittest.TestCase):
    def test_case_library_shows_and_searches_incident_jurisdiction(self):
        cases = [dict(id='reviewed', title='Reviewed case', gold_key='record-1', investigations=1,
                      lead_state='GA', lead_county='Fulton County', lead_year=2022,
                      fields={'Incident State': {'value': 'FL'},
                              'Incident County': {'value': 'Marion County'},
                              'Date Of Incident': {'value': '2023'}}),
                 dict(id='legacy', title='Legacy case', gold_key='record-2', investigations=1,
                      fields={'Incident Information_Location': {'value': 'DeLand, Florida'}}),
                 dict(id='from-lead', title='Lead case', gold_key='record-3', investigations=1,
                      lead_state='TX', lead_county='Travis County', lead_year=2021, fields={})]
        with patch('research_app.cases.CaseStore.list_cases', return_value=cases) as read:
            app = AppTest.from_string('''
from research_app.cases import _library
from research_app.collaboration import CaseStore
_library(CaseStore('jurisdiction-test'))
''', default_timeout=30).run()
            self.assertFalse(app.exception)
            table = app.dataframe[0].value
            self.assertEqual(table['State'].tolist(), ['FL', 'FL', 'TX'])
            self.assertEqual(table['County'].tolist(), ['Marion County', '', 'Travis County'])
            self.assertEqual(table['Year'].dropna().tolist(), [2023, 2021])
            for query in ('Marion', '2023'):
                app.text_input[0].set_value(query).run()
                self.assertEqual(app.dataframe[0].value['Case'].tolist(), ['Reviewed case →'])
            app.text_input[0].set_value('Travis').run()
            self.assertEqual(app.dataframe[0].value['Case'].tolist(), ['Lead case →'])
            read.assert_called_once()

    def test_archive_selected_investigation_refreshes_workspace(self):
        tasks = [dict(id='keep', query='Real research', status='saved'),
                 dict(id='test', query='Test investigation', status='saved')]
        app = AppTest.from_string('''
import streamlit as st
from research_app.cases import _investigations
st.session_state['research_user'] = 'researcher'
_investigations({'id': 'case', 'revision': 7}, active=True)
''')
        app.session_state['case_investigation_case'] = 'test'
        def archive(*args):
            tasks.pop()
        with patch('research_app.cases.list_case_tasks', side_effect=lambda case_id: list(tasks)), \
             patch('research_app.investigation_detail.render_live'), \
             patch('research_app.cases.CaseStore.archive_investigation', side_effect=archive) as save:
            app.run(timeout=30)
            app.button(key='archive_investigation_case').click().run(timeout=30)
            self.assertFalse(app.exception)
            save.assert_called_once_with('case', 'test', 7)
            self.assertEqual(app.button(key='open_investigation_keep').label, 'View details')
            self.assertIn('removed from case review', app.session_state['workspace_notice'])

    def test_archive_stale_case_shows_warning_and_keeps_investigation(self):
        from research_app.repository import ConflictError
        app = AppTest.from_string('''
import streamlit as st
from research_app.cases import _investigations
st.session_state['research_user'] = 'researcher'
_investigations({'id': 'case', 'revision': 7}, active=True)
''')
        app.session_state['case_investigation_case'] = 'test'
        with patch('research_app.cases.list_case_tasks', return_value=[dict(id='test', query='Test', status='saved')]), \
             patch('research_app.investigation_detail.render_live'), \
             patch('research_app.cases.CaseStore.archive_investigation', side_effect=ConflictError('Case changed; reload.')):
            app.run(timeout=30)
            app.button(key='archive_investigation_case').click().run(timeout=30)
            self.assertFalse(app.exception)
            self.assertEqual(app.warning[0].value, 'Case changed; reload.')
            self.assertEqual(app.session_state['case_investigation_case'], 'test')

    def test_team_investigations_are_listed_before_opening_details(self):
        submitted = datetime(2026, 12, 3, 6, 41, tzinfo=timezone.utc)
        tasks = [dict(id='a', query='First investigation', status='finished', actor='one', created_at=submitted),
                 dict(id='b', query='Second investigation', status='running', stage='collect_documents',
                      actor='two', created_at=submitted)]
        app = AppTest.from_string('''
from research_app.cases import _investigations
_investigations({'id': 'case', 'revision': 1}, active=True)
''')
        with patch('research_app.cases.list_case_tasks', return_value=tasks), \
             patch('research_app.investigation_detail.render_live') as render:
            app.run()
            self.assertFalse(app.exception)
            render.assert_not_called()
            headings = [item.value for item in app.markdown]
            self.assertLess(headings.index('**Active work**'), headings.index('**Dec 03, 2026**'))
            self.assertTrue(any('Collecting source text' in item.value for item in app.caption))
            self.assertEqual(len([b for b in app.button if b.label == 'View details']), 2)
            app.button(key='open_investigation_b').click().run()
            self.assertEqual(render.call_args.args[0]['id'], 'b')
            app.button(key='back_investigations_case').click().run()
            self.assertEqual(len([b for b in app.button if b.label == 'View details']), 2)

    def test_case_status_filter_and_summary_match_the_table(self):
        cases = [dict(id='published', title='Published case', gold_key='record-1', revision=2,
                      current_published=True, research_started=True, investigations=1, fields={}),
                 dict(id='changed', title='Changed case', gold_key='record-2', revision=3,
                      current_published=False, research_started=True, investigations=4,
                      running_jobs=1, queued_jobs=2,
                      fields={'Incident Information_Location': {'value': 'DeLand, Florida'}}),
                 dict(id='new', title='New case', gold_key='record-3', revision=0,
                      current_published=False, research_started=False, investigations=1, fields={})]
        with patch('research_app.cases.CaseStore.list_cases', return_value=cases):
            app = AppTest.from_string('''
import streamlit as st
from research_app.cases import _library
from research_app.collaboration import CaseStore
if not st.session_state.get('case_workspace_id'):
    _library(CaseStore('status-test'))
''').run()
            self.assertFalse(app.exception)
            self.assertEqual(app.caption[0].value, '3 cases | 1 not started | 1 in review | 1 completed')
            app.selectbox(key='case_status').select('Completed').run()
            self.assertEqual(app.dataframe[0].value['Case'].tolist(), ['Published case →'])
            self.assertEqual(app.dataframe[0].value['Investigations'].tolist(), ['1'])
            self.assertEqual(app.caption[0].value, '1 case | 0 not started | 0 in review | 1 completed')
            app.text_input[0].set_value('deland').run()
            self.assertTrue(any('No matching cases' in item.value for item in app.info))
            app.selectbox(key='case_status').select('In Review').run()
            self.assertEqual(app.dataframe[0].value['Case'].tolist(), ['Changed case →'])
            self.assertEqual(app.dataframe[0].value['Investigations'].tolist(), ['4 · ▶ 1 running · ◷ 2 queued'])
            self.assertEqual(app.caption[0].value, '1 case | 0 not started | 1 in review | 0 completed')
            self.assertIsNone(app.session_state.get('case_workspace_id'))
            click_case_row(app, 0)
            self.assertEqual(app.session_state['case_to_open'], 'changed')

    def test_new_pages_explain_missing_services(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            'HR_DATA_DIR': directory, 'HR_REQUIRE_PROXY_IDENTITY': 'false',
            'HR_RESEARCH_CHECKPOINT_DSN': '', 'HR_SEARCH_AUDIT_WAREHOUSE_ID': ''}):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30).run()
            app.radio(key='nav_page').set_value('Cases').run()
            self.assertFalse(app.exception)
            self.assertEqual(app.title[0].value, 'Cases')
            self.assertTrue(any('Connect shared case storage' in item.value for item in app.info))
            app.radio(key='nav_page').set_value('Dataset').run()
            self.assertFalse(app.exception)
            self.assertEqual(app.title[0].value, 'Dataset')
            self.assertTrue(any('Connect the SQL warehouse' in item.value for item in app.info))

    def test_case_review_selects_scoped_claims(self):
        app = AppTest.from_string('''
import streamlit as st
from research_app.evidence_groups import case_evidence
from research_app.evidence_view import render_fields
links = [{'investigation_id': 'run', 'snapshot': {
    'sources': {'src': {'title': 'Fictional report', 'document_id': 'document'}},
    'profile': {
        'victim_1.age': {'claims': [
            {'claim_id': 'claim', 'source_id': 'src', 'subject_id': 'victim_1',
             'value': '47', 'passage': 'Age 47'}]},
        'victim.age': {'claims': [
            {'claim_id': 'legacy', 'source_id': 'src', 'subject_id': 'victim',
             'value': '47', 'passage': 'She was 47'}]},
        'victim_1.first_name': {'claims': [
            {'claim_id': 'first', 'source_id': 'src', 'subject_id': 'victim_1', 'value': 'Jamie'}]},
        'victim_2.first_name': {'claims': [
            {'claim_id': 'second', 'source_id': 'src', 'subject_id': 'victim_2', 'value': 'Jamie'}]},
    }
}}]
fields, sources = case_evidence(links)
decisions = render_fields(fields, sources, mode='review', key='case', decisions={})
if st.button('Save'):
    st.session_state['saved'] = decisions
''', default_timeout=30).run()
        app.button[0].click().run()
        self.assertFalse(app.exception)
        saved = app.session_state['saved']['Victim Age']
        self.assertEqual(saved['claim_ids'], ['run:claim', 'run:legacy'])
        self.assertEqual(saved['source_ids'], ['run:src'])
        self.assertEqual(saved['value'], '47')
        self.assertNotIn('case:typed:Victim Age', [item.key for item in app.number_input])
        radio = app.radio(key='case:choice:Victim Age')
        self.assertEqual(radio.options, ['47', 'Unclear', 'Enter a different answer'])
        self.assertEqual(app.radio(key='case:choice:Victim Name_First').options[:2],
                         ['Jamie · victim 1', 'Jamie · victim 2'])
        radio.set_value(radio.options.index('Enter a different answer')).run()
        app.number_input(key='case:typed:Victim Age').set_value(48)
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['saved']['Victim Age'], {
            'value': '48', 'status': 'Reported', 'claim_ids': [], 'source_ids': [], 'manual': True,
        })

    def test_case_review_shows_additional_details_and_approval_without_reason_input(self):
        app = AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from research_app.cases import _review
source = {'url': 'https://example.com/report', 'title': 'Fictional report'}
detail = {'claim_id': 'first', 'field': 'additional_detail', 'source_id': 's',
          'value': 'Maya volunteered at the library.',
          'passage': 'Maya volunteered at the local library every Saturday.'}
snapshot = {'sources': {'s': source}, 'extracted_claims': [detail, {**detail, 'claim_id': 'duplicate'}]}
case = {'id': 'case', 'revision': 1, 'fields': {}, 'history': [], 'investigations': [
    {'investigation_id': 'run', 'snapshot': snapshot},
    {'investigation_id': 'old', 'archived_at': 'archived', 'snapshot': {
        'sources': {'s': source}, 'extracted_claims': [{**detail, 'value': 'Archived detail.'}]}},
]}
class Store:
    actor = 'researcher'

    def review_and_approve(self, case_id, revision, decisions):
        st.session_state['approved'] = (case_id, revision)
        return revision

with patch('research_app.cases._queue_publication'), patch('research_app.cases.render_fields', return_value={}):
    _review(Store(), case, {}, {'run:s': source}, None)
''').run()
        self.assertFalse(app.exception)
        self.assertIn('Additional Details', [item.value for item in app.subheader])
        html = [item.proto.body for item in app.get('html')]
        self.assertEqual(sum('Maya volunteered at the library.' in item for item in html), 1)
        self.assertFalse(any('Archived detail.' in item for item in html))
        self.assertIn('Maya volunteered at the local library every Saturday.', [item.value for item in app.text])
        self.assertNotIn('Review reason', [item.label for item in app.text_area])
        app.button(key='case_review_case_1:approve').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['approved'], ('case', 1))

    def test_review_preserves_saved_checked_sources_without_a_picker(self):
        app = AppTest.from_string('''
import streamlit as st
from research_app.evidence_view import _review_choice
with st.form('review'):
    age = _review_choice('Victim Age', [], {'status': 'Not Reported', 'source_ids': ['s']}, 'case', st.container())
    date = _review_choice('Date Of Death', [], None, 'case', st.container())
    if st.form_submit_button('Save'):
        st.session_state['choices'] = (age, date)
''').run()
        app.radio(key='case:choice:Victim Age').set_value(0)
        app.radio(key='case:choice:Date Of Death').set_value(0)
        self.assertFalse(app.multiselect)
        app.button[0].click().run()
        self.assertFalse(app.exception)
        age, date = app.session_state['choices']
        self.assertEqual(age['source_ids'], ['s'])
        self.assertEqual(date['source_ids'], [])

    def test_published_view_uses_immutable_evidence_snapshot(self):
        receipt = {'case_id': 'case', 'revision': 1, 'snapshot': {
            'evidence_fields': {'Victim Age': {'value': '47', 'status': 'Reported', 'claims': [
                {'claim_id': 'approved', 'source_id': 'source', 'value': '47', 'passage': 'Saved passage'}]}},
            'sources': {'source': {'title': 'Saved source'}},
            'investigations': [{'investigation_id': 'later', 'snapshot': {'profile': {'Victim Age': {'value': '99'}}}}]}}
        app = AppTest.from_string('''
import streamlit as st
from research_app.evidence_view import render_fields
snapshot = st.session_state['receipt']['snapshot']
render_fields(snapshot['evidence_fields'], snapshot['sources'], mode='published', key='approved')
''')
        app.session_state['receipt'] = receipt
        app.run()
        self.assertFalse(app.exception)
        self.assertIn('47', [item.value for item in app.markdown])
        self.assertNotIn('99', [item.value for item in app.markdown])
        self.assertIn('Saved passage', [item.value for item in app.text])
