import json
import unittest
from unittest.mock import Mock, patch

from research_app.research_triage import DatabricksTriage, PROMPT_VERSION
from research_app.research_agent import build_research_graph
from research_app.search_provider import SearchResponse, SearchResult


class DatabricksTriageTests(unittest.TestCase):
    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_duplicate_field_recovers_on_second_correction(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        def response(rank):
            value = Mock()
            value.json.return_value = {"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"assessments": [{"result_rank": 1, "label": "uncertain",
                    "reason": "Insufficient excerpt", "duplicate_of_rank": rank}], "next_queries": []})}}]}
            return value
        post.side_effect = [response(0), response(1), response(None)]
        result = DatabricksTriage("model")("seed", [{"result_rank": 1}])
        self.assertEqual(post.call_count, 3)
        self.assertEqual(len(result["correction_attempts"]), 2)
        self.assertIsNone(result["assessments"][0]["duplicate_of_rank"])
        feedback = post.call_args.kwargs["json"]["messages"][-1]["content"]
        self.assertIn("Result rank 1: label=uncertain", feedback)
        self.assertIn("set duplicate_of_rank to null", feedback)

    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_incomplete_assessments_get_one_correction_and_both_calls_are_metered(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        invalid = {"assessments": [], "next_queries": []}
        valid = {"assessments": [{"result_rank": 1, "label": "uncertain", "reason": "Insufficient excerpt",
                                  "duplicate_of_rank": None}], "next_queries": []}
        def response(output):
            value = Mock()
            value.json.return_value = {"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(output)}}], "usage": {"total_tokens": 100}}
            return value
        post.side_effect = [response(invalid), response(valid)]
        usage = Mock()
        search = Mock(return_value=SearchResponse("Exa", "seed", {}, {}, (
            SearchResult("Fixture", "https://example.invalid", "Insufficient excerpt"),)))
        state = build_research_graph(search=search, triage=DatabricksTriage("model", usage=usage)).invoke({"query": "seed"})
        result = state["triage"]
        self.assertEqual(state["status"], "awaiting_review")
        search.assert_called_once()
        self.assertEqual(result["assessments"], valid["assessments"])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(usage.call_count, 2)
        self.assertEqual(usage.return_value.call_count, 2)
        self.assertIn("Missing ranks: [1]", result["correction_attempts"][0]["validation_error"])
        self.assertIn("Missing ranks: [1]", post.call_args.kwargs["json"]["messages"][-1]["content"])
        self.assertEqual(len(result["correction_attempts"][0]["model_input"]["messages"]), 2)

    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_repeated_invalid_output_fails_after_exactly_three_calls(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        post.return_value.json.return_value = {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"assessments": [], "next_queries": []})}}]}
        with self.assertRaisesRegex(ValueError, "after two corrections.*Missing ranks: \\[1\\]"):
            DatabricksTriage("model")("seed", [{"result_rank": 1}])
        self.assertEqual(post.call_count, 3)

    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_transport_errors_are_not_retried(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        post.side_effect = TimeoutError("network timeout")
        with self.assertRaises(TimeoutError):
            DatabricksTriage("model")("seed", [{"result_rank": 1}])
        post.assert_called_once()

    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_planner_accepts_queries_without_reassessing_results(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        response = Mock()
        response.json.return_value = {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"next_queries": [{"query": "later update", "target_gap": "status",
                                                     "reason": "Find updates", "based_on_ranks": [1]}]})}}]}
        post.return_value = response
        result = DatabricksTriage("test-model").plan_queries("seed", [{"result_rank": 1}], {})
        self.assertEqual(result["next_queries"][0]["query"], "later update")
        self.assertNotIn("assessments", result)

    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_real_adapter_validates_response_and_retains_model_exchange(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        client.return_value.config.authenticate.return_value = {"Authorization": "Bearer TEST_ONLY"}
        output = {"assessments": [{"result_rank": 1, "label": "uncertain", "reason": "Insufficient excerpt",
                                   "duplicate_of_rank": None}], "next_queries": [{"query": "ungrounded", "target_gap": "age", "reason": "missing", "based_on_ranks": []}]}
        response = Mock()
        response.json.return_value = {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(output)}}], "model": "test-model", "usage": {"total_tokens": 100}}
        post.return_value = response
        result = DatabricksTriage("test-model")("seed", [{"result_rank": 1, "snippet": "x" * 7000}])
        self.assertEqual(result["prompt_version"], PROMPT_VERSION)
        self.assertEqual(result["next_queries"], [])
        self.assertEqual(result["model_response"], response.json.return_value)
        user_input = json.loads(result["model_input"]["messages"][1]["content"])
        self.assertEqual(len(user_input["results"][0]["excerpt"]), 6000)
        self.assertNotIn("Authorization", json.dumps(result))

    @patch("databricks.sdk.WorkspaceClient")
    @patch("research_app.research_triage.requests.post")
    def test_truncated_output_is_rejected(self, post, client):
        client.return_value.config.host = "https://workspace.example"
        response = Mock()
        response.json.return_value = {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
        post.return_value = response
        with self.assertRaisesRegex(ValueError, "did not finish"):
            DatabricksTriage("test-model")("seed", [])
