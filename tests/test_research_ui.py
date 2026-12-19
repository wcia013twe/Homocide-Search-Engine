import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class ResearchUITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"HR_DATA_DIR": directory.name, "HR_REQUIRE_PROXY_IDENTITY": "false",
            "HR_RESEARCH_CHECKPOINT_DSN": "test-only", "HR_SEARCH_AUDIT_VOLUME": "test-only",
            "HR_SEARCH_AUDIT_WAREHOUSE_ID": "test-only", "HR_RESEARCH_MODEL_ENDPOINT": "test-only"})
        env.start()
        self.addCleanup(env.stop)
        listing = patch("research_app.search.investigation_tasks.list_tasks", return_value=[])
        self.listing = listing.start()
        self.addCleanup(listing.stop)
        case_listing = patch("research_app.collaboration.CaseStore.list_cases", return_value=[])
        self.cases = case_listing.start()
        self.addCleanup(case_listing.stop)
        scopes = patch("research_app.lead_search._available_scopes", return_value=[
            {"state": "TX", "year": 2021, "counties": ["Anderson", "Historic District"]}])
        scopes.start()
        self.addCleanup(scopes.stop)
        self.lead_results = {"total": 1, "not_started": 1, "in_review": 0, "completed": 0, "leads": [
            {"Lead": "test-1", "Victim": "Test Victim", "County": "Anderson", "Status": "Not Started", "case_id": None}]}
        empty = {"total": 0, "not_started": 0, "in_review": 0, "completed": 0, "leads": None}
        def lead_page(state, year, county, page, *, show_map):
            result = empty if county == "Travis" else self.lead_results
            return {**result, "county_counts": {"Anderson": 1}} if show_map else result
        rows = patch("research_app.lead_search._lead_page", side_effect=lead_page)
        self.leads = rows.start()
        self.addCleanup(rows.stop)
        self.app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()

    def open_investigation_form(self):
        self.app.radio(key='nav_page').set_value('Cases').run()
        next(button for button in self.app.button if button.label == 'New case').click().run()

    def test_search_is_the_texas_leads_page_without_tabs(self):
        self.assertEqual(list(self.app.radio(key="nav_page").options),
                         ["Search", "Cases", "Dataset", "Usage", "User Guide"])
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.tabs)
        self.assertEqual(self.app.title[0].value, "Search")
        self.assertTrue(self.app.dataframe)
        self.leads.assert_called_once_with("TX", 2021, "All counties", 1, show_map=False)
        self.assertFalse(self.app.get("deck_gl_json_chart"))
        self.assertIn("Historic District", self.app.selectbox(key="lead_county").options)
        self.assertNotIn("Refresh leads", [button.label for button in self.app.button])
        self.assertNotIn('search_live_query', [field.key for field in self.app.text_area])

    def test_county_map_and_dropdown_filter_same_queue(self):
        import json
        self.app.toggle(key="lead_show_map").set_value(True).run()
        self.leads.assert_called_with("TX", 2021, "All counties", 1, show_map=True)
        chart = self.app.get("deck_gl_json_chart")[0].proto
        features = json.loads(chart.json)["layers"][0]["data"]
        anderson = next(f for f in features if f["properties"]["NAME"] == "Anderson")
        self.assertEqual(anderson["properties"]["count"], 1)
        self.assertEqual(sum(f["properties"]["count"] for f in features), 1)
        states = self.app._tree.get_widget_states()
        clicked = states.widgets.add(id=chart.id)
        clicked.string_value = json.dumps({"selection": {"objects": {"counties": [anderson]},
                                                         "indices": {"counties": [0]}}})
        self.app._run(states)
        self.assertEqual(self.app.selectbox(key="lead_county").value, "Anderson")
        self.assertEqual(self.app.dataframe[0].value["County"].tolist(), ["Anderson"])
        self.app.selectbox(key="lead_county").select("Travis").run()
        self.assertFalse(self.app.dataframe)
        self.assertTrue(any(el.value == "No matching leads." for el in self.app.info))

    def select_first_lead(self):
        # Streamlit AppTest exposes the dataframe but has no row-selection method.
        states = self.app._tree.get_widget_states()
        selected = states.widgets.add(id=self.app.dataframe[0].proto.id)
        selected.string_value = '{"selection":{"rows":[0],"columns":[],"cells":[]}}'
        self.app._run(states)

    def test_lead_pagination_uses_results_total_and_resets_on_filter_change(self):
        self.lead_results.update(total=51, not_started=51)
        self.app.run()
        self.app.number_input(key="lead_page").set_value(2).run()
        self.leads.assert_called_with("TX", 2021, "All counties", 2, show_map=False)
        self.app.selectbox(key="lead_county").select("Anderson").run()
        self.leads.assert_called_with("TX", 2021, "Anderson", 1, show_map=False)

    def test_lead_pagination_returns_to_last_page_when_results_shrink(self):
        self.lead_results.update(total=51, not_started=51)
        self.app.run()
        self.app.number_input(key="lead_page").set_value(2).run()
        self.leads.reset_mock()
        self.lead_results.update(total=1, not_started=1)
        self.app.run()
        self.leads.assert_called_once_with("TX", 2021, "All counties", 2, show_map=False)
        self.assertFalse(self.app.number_input)
        self.assertTrue(self.app.dataframe)

    def test_lead_query_starts_investigation_and_opens_linked_case(self):
        self.select_first_lead()
        self.assertEqual(next(field.value for field in self.app.text_input if field.label == "Selected victim"),
                         "Test Victim")
        with patch("research_app.lead_search.investigation_tasks.submit", return_value="linked-case") as submit, \
             patch("research_app.cases.render"):
            self.app.text_input(key="lead_query_text_test-1").set_value("Find public records")
            next(button for button in self.app.button if button.label == "Search").click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual(submit.call_args.kwargs["lead_id"], "test-1")
        self.assertIn("Test Victim | Anderson, TX | 2021", submit.call_args.args[0]["query"])
        self.assertIn("Find public records", submit.call_args.args[0]["query"])
        self.assertEqual(self.app.session_state["nav_page"], "Cases")
        self.assertEqual(self.app.session_state["case_to_open"], "linked-case")

    def test_completed_lead_opens_linked_case_without_new_investigation(self):
        self.lead_results["leads"][0].update(Status="Completed", case_id="existing")
        self.app.run()
        self.select_first_lead()
        self.assertEqual(self.app.button(key="open_lead_case").label, "Test Victim")
        self.assertFalse(self.app.text_input(key="lead_query_text_test-1").disabled)
        with patch("research_app.cases.render"), patch("research_app.lead_search.investigation_tasks.submit") as submit:
            self.app.button(key="open_lead_case").click().run()
        submit.assert_not_called()
        self.assertEqual(self.app.session_state["case_to_open"], "existing")

    def test_submission_is_persisted_for_backend_execution(self):
        self.open_investigation_form()
        calls = []
        with patch("research_app.search.investigation_tasks.submit", side_effect=lambda task: calls.append(("saved", task))):
            self.app.selectbox(key="search_target_case").select("__new_case__")
            self.app.text_area(key="search_live_query").set_value(" homicide Florida ")
            self.app.button(key="search_live_submit").click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual([x[0] for x in calls], ["saved"])
        self.assertEqual(calls[0][1]["query"], "homicide Florida")
        self.assertEqual(calls[0][1]["actor"], self.app.session_state["research_user"])

    def test_submission_requires_case_choice(self):
        self.open_investigation_form()
        self.app.selectbox(key='search_target_case').set_value(None)
        with patch('research_app.search.investigation_tasks.submit') as submit:
            self.app.text_area(key='search_live_query').set_value('additional search')
            self.app.button(key='search_live_submit').click().run()
        submit.assert_not_called()
        self.assertTrue(any('Choose a case' in item.value for item in self.app.error))

    def test_submission_can_add_investigation_to_existing_case(self):
        self.cases.return_value = [{'id': 'case-1', 'title': 'Padmini Devi', 'gold_key': 'case-1'}]
        self.open_investigation_form()
        with patch('research_app.search.investigation_tasks.submit', return_value='case-1') as submit:
            with patch('research_app.cases.open_case'):
                self.app.selectbox(key='search_target_case').select('case-1')
                self.app.text_area(key='search_live_query').set_value('additional search')
                self.app.button(key='search_live_submit').click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual(submit.call_args.kwargs['target_case'], 'case-1')

    def test_case_listing_failure_disables_submission(self):
        self.app.radio(key='nav_page').set_value('Cases').run()
        self.cases.side_effect = RuntimeError('unavailable')
        next(button for button in self.app.button if button.label == 'Refresh cases').click().run()
        next(button for button in self.app.button if button.label == 'New case').click().run()
        self.assertTrue(self.app.button(key='search_live_submit').disabled)

    def test_investigation_started_within_case_is_linked(self):
        self.open_investigation_form()
        self.app.session_state['investigation_case_id'] = 'case-1'
        self.app.session_state['investigation_case_title'] = 'Example case'
        self.app.run()
        with patch('research_app.search.investigation_tasks.submit', return_value='case-1') as submit:
            with patch('research_app.cases.open_case'):
                self.app.text_area(key='search_live_query').set_value('additional search')
                self.app.button(key='search_live_submit').click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual(submit.call_args.kwargs['target_case'], 'case-1')

    def test_missing_configuration_disables_submission(self):
        self.open_investigation_form()
        with patch.dict(os.environ, {"HR_RESEARCH_CHECKPOINT_DSN": ""}):
            self.app.text_area(key="search_live_query").set_value("Florida").run()
            self.assertTrue(self.app.button(key="search_live_submit").disabled)

    def test_search_does_not_read_or_render_investigation_progress(self):
        with patch('research_app.search.investigation_tasks.list_tasks') as listing:
            self.app.run()
        listing.assert_not_called()
        self.assertFalse(self.app.exception)
        self.assertNotIn('Investigations', [item.value for item in self.app.subheader])
