"""Investigation evidence labels stay separate from final human coding."""
from datetime import date
import unittest
from streamlit.testing.v1 import AppTest
from research_app.gold_fields import EXCERPT_REQUIRED_FIELDS, GOLD_FIELDS


class FieldStatusTests(unittest.TestCase):
    def test_live_labels_expose_support_conflict_and_missing_without_choices(self):
        app = AppTest.from_string('''
from research_app.evidence_view import render_fields
fields = {
    'Victim Age': {'value': '47', 'claims': [
        {'claim_id': 'a', 'source_id': 's', 'value': '47', 'passage': 'Age 47.'}]},
    'Date Of Incident': {'value': None, 'claims': [
        {'claim_id': 'b', 'source_id': 's', 'value': '2020-01-01', 'passage': 'January 1'},
        {'claim_id': 'c', 'source_id': 's', 'value': '2020-01-02', 'passage': 'January 2'}]},
    'Victim Race': {'value': None}}
render_fields(fields, {'s': {'title': 'Synthetic report', 'text': 'Age 47. January 1. January 2'}}, compact=True)
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        captions = [item.value for item in app.caption]
        for label in ('Supported', 'Conflicting', 'Missing or unclear'):
            self.assertIn(label, captions)
        self.assertFalse(app.radio)

    def test_case_review_keeps_multiple_choices_and_final_evidence_statuses(self):
        app = AppTest.from_string('''
import streamlit as st
from research_app.evidence_view import render_fields
with st.form('review'):
    render_fields({'Victim Age': {'claims': [
        {'claim_id': 'a', 'source_id': 's', 'value': '47', 'passage': 'Age 47'},
        {'claim_id': 'b', 'source_id': 't', 'value': '48', 'passage': 'Age 48'}]}},
        {'s': {'title': 'First report'}, 't': {'title': 'Second report'}},
        decisions={}, key='case-review')
    st.form_submit_button('Approve')
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        choice = app.radio(key='case-review:choice:Victim Age')
        self.assertEqual(choice.options, ['47', '48', 'Unclear', 'Enter a different answer'])
        self.assertIsNone(choice.value)
        typed_fields = {field for field in GOLD_FIELDS if any(
            radio.key == f'case-review:choice:{field}' and 'Enter a different answer' in radio.options
            for radio in app.radio)}
        self.assertEqual(typed_fields, set(GOLD_FIELDS) - {'case_id'} - EXCERPT_REQUIRED_FIELDS)

    def test_manual_dates_save_a_selected_date_or_year_as_gold_text(self):
        app = AppTest.from_string('''
import streamlit as st
from research_app.evidence_view import _review_choice
value = _review_choice('Date Of Incident', [], None, 'case-review', st.container())
st.session_state['decision'] = value
''').run()
        app.radio[0].set_value(2).run()
        self.assertFalse(app.exception)
        self.assertIsNone(app.session_state['decision'])
        app.date_input[0].set_value(date(2021, 7, 18)).run()
        self.assertEqual(app.session_state['decision']['value'], '2021-07-18')
        app.checkbox[0].check().run()
        app.number_input[0].set_value(2021).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['decision']['value'], '2021')
