from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from research_app import render_identity


class SessionStopped(Exception):
    pass


class Claims(dict):
    is_logged_in = True


class RenderIdentityTest(TestCase):
    def setUp(self):
        patcher = patch.object(render_identity, "st")
        streamlit = patcher.start()
        self.addCleanup(patcher.stop)
        self.streamlit = streamlit
        streamlit.stop.side_effect = SessionStopped
        streamlit.secrets = {"researchers": {"approved-id": "existing-actor"}}

    def test_anonymous_session_stops_before_reading_claims(self):
        self.streamlit.user = SimpleNamespace(is_logged_in=False)
        with self.assertRaises(SessionStopped):
            render_identity.researcher_identity()
        self.streamlit.button.assert_called_once_with("Sign in with Google", on_click=self.streamlit.login)

    def test_verified_subject_keeps_existing_actor(self):
        self.streamlit.user = Claims(sub="approved-id", email="researcher@example.com", email_verified=True)
        self.assertEqual(render_identity.researcher_identity(), ("existing-actor", "researcher@example.com"))

    def test_unknown_subject_and_unverified_email_are_denied(self):
        for subject, verified in (("other-id", True), ("approved-id", False)):
            with self.subTest(subject=subject, verified=verified):
                self.streamlit.user = Claims(sub=subject, email="researcher@example.com", email_verified=verified)
                with self.assertRaises(SessionStopped):
                    render_identity.researcher_identity()
