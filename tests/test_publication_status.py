import unittest
from unittest.mock import Mock, patch

from research_app.cases import _publication_status


class PublicationStatusTests(unittest.TestCase):
    def test_polling_tracks_publishing_until_terminal_without_resetting_form(self):
        state = {'publication': {'revision': 3, 'status': 'pending'}, 'review_choice': 'Unclear'}
        store = Mock()
        store.latest_publication.side_effect = [
            {'revision': 3, 'status': 'publishing'}, {'revision': 3, 'status': 'published'}]
        with patch('research_app.cases.st.session_state', state), patch('research_app.cases.st.caption') as caption:
            for _ in range(3):
                _publication_status.__wrapped__(store, 'case', 'publication')
        self.assertEqual(store.latest_publication.call_count, 2)
        self.assertEqual(state['review_choice'], 'Unclear')
        self.assertEqual(state['publication']['status'], 'published')
        caption.assert_called_with('Approved revision 3 · Dataset: published')
