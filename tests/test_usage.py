import unittest
from decimal import Decimal
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from research_app.usage import cost_label


class UsageCostTests(unittest.TestCase):
    def test_complete_reported_cost(self):
        self.assertEqual(cost_label([{'cost': Decimal('0.004'), 'calls': 1, 'priced_calls': 1}]), '$0.0040')

    def test_missing_cost_is_partial(self):
        self.assertEqual(cost_label([{'cost': Decimal('0.004'), 'calls': 2, 'priced_calls': 1}]), '$0.0040 (partial)')

    def test_unrecorded_is_unavailable(self):
        self.assertEqual(cost_label([{'cost': None, 'calls': 0, 'priced_calls': 0}]), 'Unavailable')

    def test_usage_pages_keep_period_totals_and_reuse_cached_reads(self):
        summary = dict(total=51, completed=10, successes=8, exa_cost=Decimal('0.25'),
                       exa_priced=1, exa_partial=True)
        row = dict(created_at=None, query='Investigation', status='finished', search_provider='Brave',
                   model_endpoint='test', metered_calls=0)
        with patch('research_app.usage.database_configured', return_value=True), \
                patch('research_app.usage_store.settings', return_value={'search_provider': 'Brave', 'model_endpoint': 'test'}), \
                patch('research_app.usage_store.model_prices', return_value={}), \
                patch('research_app.usage_store.runs', return_value=([row], summary)) as read:
            app = AppTest.from_string("""
import streamlit as st
from research_app.usage import render
st.session_state['research_user'] = 'usage-page-test'
render({}, lambda: None)
""", default_timeout=30).run()
            self.assertFalse(app.error)
            self.assertEqual([metric.value for metric in app.metric], ['$0.2500 (partial)', '51', '80%'])
            app.run()
            read.assert_called_once_with('usage-page-test', 30, limit=50, offset=0)
            app.number_input(key='usage_page').set_value(2).run()
            read.assert_called_with('usage-page-test', 30, limit=50, offset=50)
            self.assertEqual(app.metric[1].value, '51')
            app.selectbox[1].select(7).run()
            read.assert_called_with('usage-page-test', 7, limit=50, offset=0)
