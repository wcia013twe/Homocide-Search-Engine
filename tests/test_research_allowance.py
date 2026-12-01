import tempfile
import unittest
from unittest.mock import Mock, patch

from research_app.usage_store import check_allowance, ResearchAllowanceReached
import test_collection_workflow
from research_app.research_session import open_session


class AllowanceTests(unittest.TestCase):
    @patch('research_app.usage_store.read_connection')
    def test_preflight_reserves_output_and_accounts_for_prior_calls(self, connection):
        row = connection.return_value.__enter__.return_value.execute.return_value.fetchone
        row.side_effect = [{'calls': 22, 'tokens': 0}, None]
        check_allowance('case', 'model', {'max_tokens': 16000})
        row.side_effect = [{'calls': 24, 'tokens': 0}, None]
        with self.assertRaises(ResearchAllowanceReached):
            check_allowance('case', 'model', {})
        row.side_effect = [{'calls': 1, 'tokens': 490000}, None]
        with self.assertRaises(ResearchAllowanceReached):
            check_allowance('case', 'model', {'max_tokens': 16000})

    def test_budget_exhaustion_preserves_collected_documents_for_review(self):
        search, triage, options = test_collection_workflow.CollectionWorkflowTests().services()
        options['extract_claims'] = Mock(side_effect=ResearchAllowanceReached('Allowance reached'))
        with tempfile.TemporaryDirectory() as directory:
            with open_session(directory, triage, search, **options) as session:
                state = session.start('limited', 'alice', 'seed', automatic_searches=True)
                self.assertEqual(state['status'], 'ready_for_case_review')
                self.assertTrue(state['sources'])
                self.assertEqual(state['stop_reason'], 'Allowance reached')
                self.assertFalse(session.inspect('limited', 'alice').next)
        search.assert_called_once()
