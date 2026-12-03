"""Navigation and service-unavailable states need no live database."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class CollaborationUITests(unittest.TestCase):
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
            self.assertEqual(app.selectbox(key='case_investigation_case').value, 'keep')
            self.assertIn('removed from case review', app.session_state['workspace_notice'])

    def test_archive_stale_case_shows_warning_and_keeps_investigation(self):
        from research_app.repository import ConflictError
        app = AppTest.from_string('''
import streamlit as st
from research_app.cases import _investigations
st.session_state['research_user'] = 'researcher'
_investigations({'id': 'case', 'revision': 7}, active=True)
''')
        with patch('research_app.cases.list_case_tasks', return_value=[dict(id='test', query='Test', status='saved')]), \
             patch('research_app.investigation_detail.render_live'), \
             patch('research_app.cases.CaseStore.archive_investigation', side_effect=ConflictError('Case changed; reload.')):
            app.run(timeout=30)
            app.button(key='archive_investigation_case').click().run(timeout=30)
            self.assertFalse(app.exception)
            self.assertEqual(app.warning[0].value, 'Case changed; reload.')
            self.assertEqual(app.selectbox(key='case_investigation_case').value, 'test')

    def test_closed_filter_uses_current_approval_and_keeps_cases_openable(self):
        cases = [dict(id='closed', title='Closed case', gold_key='record-1', revision=2, approved_revision=2,
                      investigations=1, fields={}),
                 dict(id='changed', title='Changed case', gold_key='record-2', revision=3, approved_revision=2,
                      investigations=1, fields={}),
                 dict(id='new', title='New case', gold_key='record-3', revision=0, approved_revision=None,
                      investigations=1, fields={})]
        with patch('research_app.cases.CaseStore.list_cases', return_value=cases):
            app = AppTest.from_string('''
import streamlit as st
from research_app.cases import _library
from research_app.collaboration import CaseStore
_library(CaseStore('researcher'))
''').run()
            self.assertFalse(app.exception)
            app.selectbox(key='case_status').select('Closed').run()
            self.assertFalse(app.exception)
            self.assertEqual([button.key for button in app.button if button.key and button.key.startswith('open_case_')],
                             ['open_case_closed'])
            app.text_input[0].set_value('record-2').run()
            self.assertTrue(any('No matching cases' in item.value for item in app.info))
            app.selectbox(key='case_status').select('Open').run()
            self.assertEqual([button.key for button in app.button if button.key and button.key.startswith('open_case_')],
                             ['open_case_changed'])
            app.text_input[0].set_value('').run()
            self.assertEqual([button.key for button in app.button if button.key and button.key.startswith('open_case_')],
                             ['open_case_changed', 'open_case_new'])
            app.selectbox(key='case_status').select('Closed').run()
            app.button(key='open_case_closed').click().run()
            self.assertEqual(app.session_state['case_to_open'], 'closed')
            self.assertEqual(app.session_state['nav_page'], 'Cases')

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
    'profile': {'victim_1.age': {'claims': [
        {'claim_id': 'claim', 'source_id': 'src', 'value': '47', 'passage': 'Age 47'}]}}
}}]
fields, sources = case_evidence(links)
with st.form('review'):
    decisions = render_fields(fields, sources, mode='review', key='case', decisions={})
    if st.form_submit_button('Save'):
        st.session_state['saved'] = decisions
''', default_timeout=30).run()
        app.button[0].click().run()
        self.assertFalse(app.exception)
        saved = app.session_state['saved']['Victim Age']
        self.assertEqual(saved['claim_ids'], ['run:claim'])
        self.assertEqual(saved['source_ids'], ['run:src'])
        self.assertEqual(saved['value'], '47')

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
