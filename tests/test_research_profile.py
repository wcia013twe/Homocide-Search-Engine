import unittest
import json
from pathlib import Path
import tempfile
from uuid import uuid4
from unittest.mock import Mock, patch

from research_app.research_agent import build_research_graph
from research_app.research_profile import DatabricksFieldDecisions, fill_question, update_profile
from research_app.search_provider import SearchResponse, SearchResult


def answer(choice="fill"):
    return {"type": "choice", "choice": choice, "supported_relation": "direct", "probabilities": {
        "fill": .9 if choice == "fill" else .1, "leave_empty": .1 if choice == "fill" else .9}, "confidence": .8}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.sources = {"news": {"url": "https://example.invalid/news", "text": "Padmini Waldron, 47, in DeLand.", "evidence_kind": "source_text"}}
        self.claim = {"claim_id": "age", "field": "age", "value": "47", "source_id": "news", "passage": "Padmini Waldron, 47"}

    def test_retrieved_secondary_source_fills_with_provenance(self):
        result = update_profile({}, [self.claim], self.sources, {"age": answer()}, ("age", "city"))
        self.assertEqual(result["profile"]["age"]["value"], "47")
        saved = result["profile"]["age"]["claims"][0]
        self.assertEqual(saved["passage"], self.claim["passage"])
        self.assertEqual(saved["url"], self.sources["news"]["url"])
        self.assertEqual(saved["decision"]["confidence"], .8)
        self.assertEqual(result["gaps"], [{"field": "city", "reason": "missing"}])
        self.assertNotIn("pending", str(result))

    def test_excerpt_cannot_fill_even_when_model_accepts_it(self):
        self.sources['news']['evidence_kind'] = 'search_excerpt'
        result = update_profile({}, [self.claim], self.sources, {'age': answer()}, ('age',))
        self.assertEqual(result['profile'], {})
        self.assertEqual(result['gaps'], [{'field': 'age', 'reason': 'missing'}])

    def test_date_relation_must_match_and_rejected_claim_is_retracted(self):
        claim = {**self.claim, 'field': 'Date Of Death', 'value': '2025-11-01'}
        self.sources['news']['text'] = 'Padmini Waldron died on November 1, 2025.'
        claim['passage'] = self.sources['news']['text']
        for relation, expected in [('response', False), ('discovery', False), ('death', True)]:
            decisions = {'age': {**answer(), 'supported_relation': relation}}
            result = update_profile({}, [claim], self.sources, decisions, ('Date Of Death',))
            self.assertEqual(bool(result['profile']), expected)
        self.sources['news']['text'] = 'Padmini Waldron, 47, in DeLand.'
        first = update_profile({}, [self.claim], self.sources, {'age': answer()}, ('age',))
        revised = update_profile(first['profile'], [self.claim], self.sources,
                                 {'age': answer('leave_empty')}, ('age',))
        self.assertIsNone(revised['profile']['age']['value'])
        self.assertEqual(revised['profile']['age']['claims'], [])
        self.assertEqual(len(revised['profile']['age']['rejected_claims']), 1)

    def test_translation_preserves_original_and_does_not_create_conflict(self):
        sources = {'s': {'url': 'https://example.com', 'text': 'son arme de service. his duty weapon.'}}
        claims = [dict(claim_id=str(i), field='weapon', value=value, source_id='s', passage=value)
                  for i, value in enumerate(('son arme de service', 'his duty weapon'))]
        result = update_profile({}, claims, sources,
            {c['claim_id']: {**answer(), 'normalized_value': 'duty weapon'} for c in claims}, ())
        self.assertFalse(result['profile']['weapon']['conflicting'])
        self.assertEqual(result['profile']['weapon']['claims'][0]['value'], 'son arme de service')
        self.assertEqual(result['profile']['weapon']['value'], 'duty weapon')

    def test_nationality_and_weapon_possession_do_not_establish_other_relations(self):
        for field, relation in [('Victim Race', 'nationality'), ('Weapon Ownership', 'direct'),
                                ('If a Firearm Was Used, Who Owned It?', 'direct')]:
            result = update_profile({}, [{**self.claim, 'field': field}], self.sources,
                {'age': {**answer(), 'supported_relation': relation}}, (field,))
            self.assertEqual(result['profile'], {})

    def test_ownership_requires_explicit_firearm_ownership_even_if_model_accepts_issue(self):
        for passage, accepted in [('The officer used his duty-issued Glock.', False),
                                  ('The officer owned the Glock.', True),
                                  ('The gun belonged to the officer.', True),
                                  ('The officer owned a house.', False)]:
            sources = {'s': {'url': 'https://example.com', 'text': passage}}
            claim = dict(claim_id='owner', field='If a Firearm Was Used, Who Owned It?', value='officer', source_id='s', passage=passage)
            result = update_profile({}, [claim], sources,
                {'owner': {**answer(), 'supported_relation': 'ownership'}}, ())
            self.assertEqual(bool(result['profile']), accepted)

    def test_confident_model_cannot_relabel_response_or_attack_as_death(self):
        cases = [('On March 4, 2025, officers responded and found Jane dead.', 'Date Of Incident', 'incident'),
                 ('On March 4, 2025, officers responded and found Jane dead.', 'Date Of Death', 'death'),
                 ('Jane was attacked on March 4, 2025 and died on March 5, 2025.', 'Date Of Death', 'death'),
                 ('Jane died. On March 4, 2025, officers responded.', 'Date Of Death', 'death'),
                 ('UPDATE 3/4/2025: Investigators concluded that Jane was killed.', 'Date Of Death', 'death')]
        for passage, field, relation in cases:
            claim = dict(claim_id='date', field=field, value='2025-03-04', source_id='s', passage=passage)
            result = update_profile({}, [claim], {'s': {'url': 'https://example.com', 'text': passage}},
                {'date': {**answer(), 'supported_relation': relation}}, ())
            self.assertEqual(result['profile'], {})

    def test_conflict_preserves_both_values_without_overwrite(self):
        first = update_profile({}, [self.claim], self.sources, {"age": answer()}, ("age",))
        other = {"other": {"url": "https://example.invalid/other", "text": "Age was 48."}}
        claim = {**self.claim, "claim_id": "other-age", "value": "48", "source_id": "other", "passage": "Age was 48."}
        result = update_profile(first["profile"], [claim], other, {"other-age": answer()}, ("age",))
        self.assertIsNone(result["profile"]["age"]["value"])
        self.assertEqual(len(result["profile"]["age"]["claims"]), 2)
        self.assertEqual(first["profile"]["age"]["value"], "47")
        self.assertEqual(result["gaps"], [{"field": "age", "reason": "conflicting"}])

    def test_reconsidering_a_claim_does_not_duplicate_evidence(self):
        first = update_profile({}, [self.claim], self.sources, {'age': answer()}, ('age',))
        second = update_profile(first['profile'], [self.claim], self.sources,
            {'age': {**answer(), 'confidence': .95}}, ('age',))
        self.assertEqual(len(second['profile']['age']['claims']), 1)
        with self.assertRaisesRegex(ValueError, 'different evidence'):
            update_profile(first['profile'], [{**self.claim, 'value': '48'}], self.sources, {'age': answer()}, ('age',))

    def test_unsupported_claim_leaves_existing_data_unchanged(self):
        result = update_profile({}, [self.claim], self.sources, {"age": answer("leave_empty")}, ("age",))
        self.assertEqual(result["profile"], {})
        self.assertEqual(result["gaps"], [{"field": "age", "reason": "missing"}])

    def test_missing_decisions_fabricated_quotes_and_invalid_scores_fail(self):
        for claims, answers in [([self.claim], {}), ([{**self.claim, "passage": "invented"}], {"age": answer()}),
                                ([self.claim], {"age": {**answer(), "confidence": float("nan")}})]:
            with self.subTest(claims=claims, answers=answers), self.assertRaises(ValueError):
                update_profile({}, claims, self.sources, answers, ("age",))

    def test_adapter_batches_claims_and_preserves_exchange(self):
        client = Mock()
        client.api_client.do.return_value = {"response": {"answers": {"age": answer(), "city": answer()}}}
        second = {**self.claim, "claim_id": "city", "field": "city", "value": "DeLand", "passage": "DeLand"}
        result = DatabricksFieldDecisions(client)("seed", [self.claim, second], self.sources, {})
        client.api_client.do.assert_called_once()
        self.assertEqual(set(result["request"]["questions"]), {"age", "city"})
        self.assertEqual(set(fill_question(self.claim)["criteria"]), {"fill", "leave_empty"})

    def test_real_graph_fills_and_proposes_collection_and_remaining_gaps(self):
        from research_app.evidence import source_record
        url = 'https://example.invalid/news'
        passage = 'She tutored classmates on weekends.'
        sources = {'news': source_record('news', url=url, evidence_kind='full_text',
                                         text=f'{self.sources["news"]["text"]} {passage}')}
        search = Mock(return_value=SearchResponse("exa", "seed", {}, {}, (
            SearchResult("Report", url, sources["news"]["text"]),)))
        triage = Mock(return_value={"assessments": [{"result_rank": 1, "label": "candidate_evidence", "reason": "Incident lead", "duplicate_of_rank": None}], "next_queries": []})
        def extract(seed, sources):
            return [{**self.claim, "source_id": next(iter(sources))},
                    {**self.claim, "claim_id": "detail", "field": "additional_detail",
                     "value": passage, "passage": passage}]
        decisions = Mock(return_value={"answers": {"age": answer()}})
        graph = build_research_graph(search=search, triage=triage, extract_claims=extract,
                                     collect_sources=lambda *args, **kwargs: sources,
                                     decide_claims=decisions, required_fields=("age", "city"))
        state = graph.invoke({"query": "seed"})
        self.assertEqual(state["profile"]["age"]["value"], "47")
        self.assertEqual(state["triage"]["next_queries"], [])
        self.assertEqual(state["field_decisions"][0]["claims"][0]["value"], "47")
        self.assertNotIn("additional_detail", state["profile"])
        self.assertEqual([claim["claim_id"] for claim in state["extracted_claims"]], ["age", "detail"])
        self.assertEqual([claim["claim_id"] for claim in decisions.call_args.args[1]], ["age"])
        search.assert_called_once()

    def test_complete_profile_has_no_confirmation_search(self):
        sources = self.sources
        updated = update_profile({}, [self.claim], sources, {"age": answer()}, ("age",))
        self.assertEqual(updated["gaps"], [])

    def test_profile_audit_retains_decisions_without_database_migration(self):
        from research_app.search_audit import SQLiteSearchAuditStore
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteSearchAuditStore(directory)
            path = store.record_profile(str(uuid4()), {"claims": [self.claim], "answers": {"age": answer()}})
            event = json.loads(Path(path).read_text())
            self.assertEqual(event["profile_update"]["claims"][0]["passage"], self.claim["passage"])


if __name__ == "__main__":
    unittest.main()

class ChatFieldDecisionTests(unittest.TestCase):
    @patch('research_app.model_request.requests.post')
    def test_large_batch_avoids_provider_enum_limit_and_repairs_invalid_relation(self, post):
        from research_app.research_profile import DatabricksChatFieldDecisions
        client = Mock()
        client.config.host = 'https://workspace.example'
        claims = [dict(claim_id=str(i), field='age', value=47, source_id='s', passage='47') for i in range(38)]
        sizes = []
        def respond(*args, **kwargs):
            schema = kwargs['json']['response_format']['json_schema']['schema']
            ids = schema['properties']['answers']['required']
            sizes.append(len(ids))
            answers = {key: answer() for key in ids}
            if len(sizes) == 1:
                answers['0']['supported_relation'] = 'invented'
            response = Mock()
            response.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {
                'content': json.dumps({'answers': answers})}}]}
            return response
        post.side_effect = respond
        result = DatabricksChatFieldDecisions('endpoint', client)('seed', claims,
            {'s': {'url': 'https://example.com', 'text': '47'}}, {})
        schema = post.call_args.kwargs['json']['response_format']['json_schema']['schema']
        self.assertNotIn('"enum"', json.dumps(schema))
        self.assertEqual(len(result['answers']), 38)
        self.assertEqual(sizes, [16, 16, 16, 6])
        self.assertIn('Invalid supported_relation', result['batches'][0]['correction_attempts'][0]['error'])

    @patch('research_app.model_request.requests.post')
    def test_invalid_decisions_are_corrected_without_reextracting(self, post):
        from research_app.research_profile import DatabricksChatFieldDecisions
        client = Mock()
        client.config.host = 'https://workspace.example'
        def response(answers):
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({'answers': answers})}}]}
        post.return_value.json.side_effect = [response({}), response({'c': answer()})]
        claim = dict(claim_id='c', field='age', value=47, source_id='s', passage='47')
        result = DatabricksChatFieldDecisions('endpoint', client)('seed', [claim], {'s': {'url': 'https://example.com', 'text': '47'}}, {})
        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(result['correction_attempts']), 1)

    @patch('research_app.model_request.requests.post')
    def test_uses_configured_endpoint_and_existing_validated_rubric(self, post):
        from research_app.research_profile import DatabricksChatFieldDecisions
        client = Mock()
        client.config.host = 'https://workspace.example'
        post.return_value.json.return_value = {'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps({'answers': {'c': answer()}})}}]}
        claim = dict(claim_id='c', field='age', value=47, source_id='s', passage='47')
        sources = {'s': {'text': '47', 'url': 'https://example.invalid'}}
        result = DatabricksChatFieldDecisions('configured-model', client)('seed', [claim], sources, {})
        self.assertEqual(post.call_args.args[0], 'https://workspace.example/serving-endpoints/configured-model/invocations')
        self.assertEqual(post.call_args.kwargs['timeout'], (10, 90))
        updated = update_profile({}, [claim], sources, result['answers'], ('age',))
        self.assertEqual(updated['profile']['age']['value'], 47)


class ClaimExtractionTests(unittest.TestCase):
    @patch('research_app.model_request.requests.post')
    def test_additional_details_use_exact_passages_and_skip_prior_duplicates(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        first = 'Maya tutored classmates.'
        second = 'Her sister said Maya hoped to become a teacher.'
        claims = [dict(subject_id='victim_1', field='additional_detail', value=value, passage_id='p0')
                  for value in (first.upper(), second)]
        post.return_value.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {
            'content': json.dumps({'claims': claims})}}]}
        client = Mock()
        client.config.host = 'https://workspace.example'
        with patch('databricks.sdk.WorkspaceClient', return_value=client):
            extractor = DatabricksClaimExtractor('endpoint', ['age'])
            result = extractor.extract_new('seed', {'s': {'text': f'{first} {second}'}}, {},
                                           existing_details=[{'value': first}])
        request = post.call_args.kwargs['json']
        self.assertIn('family lives', request['messages'][0]['content'])
        self.assertEqual(json.loads(request['messages'][1]['content'])['existing_details'], [first])
        self.assertEqual([(claim['value'], claim['passage']) for claim in result], [(second, f'{first} {second}')])

    @patch('research_app.model_request.requests.post')
    def test_empty_candidate_is_repaired_before_field_validation(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        claim = dict(subject_id='victim_1', field='age', value='', passage_id='p0')
        def response(value):
            return {'choices': [{'finish_reason': 'stop', 'message': {
                'content': json.dumps({'claims': [{**claim, 'value': value}]})}}]}
        post.return_value.json.side_effect = [response(''), response('47')]
        client = Mock()
        client.config.host = 'https://workspace.example'
        with patch('databricks.sdk.WorkspaceClient', return_value=client):
            extractor = DatabricksClaimExtractor('endpoint', ['age'])
            result = extractor('seed', {'s': {'text': 'She was 47.', 'url': 'https://example.com'}})
        self.assertEqual([item['value'] for item in result], ['47'])
        self.assertEqual(extractor.extraction_issues, [])
        self.assertEqual(post.call_count, 2)

    @patch('research_app.model_request.requests.post')
    def test_repairs_bad_reference_and_keeps_previously_valid_claims(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        age = dict(subject_id='victim_1', field='age', value='47', source_id='s', passage_id='p0')
        nature = dict(subject_id='incident', field='nature', value='murder-suicide', source_id='s', passage_id='missing')
        def response(claims):
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({'claims': claims})}}]}
        post.return_value.json.side_effect = [response([age, nature]), response([{**nature, 'passage_id': 'p0'}])]
        client = Mock()
        client.config.host = 'https://workspace.example'
        with patch('databricks.sdk.WorkspaceClient', return_value=client):
            result = DatabricksClaimExtractor('endpoint', ['age', 'nature'])('seed',
                {'s': {'text': 'She was 47.\nIt was a murder-suicide.', 'url': 'https://example.com'}})
        self.assertEqual({claim['field'] for claim in result}, {'age', 'nature'})
        self.assertEqual(post.call_count, 2)

    @patch('research_app.model_request.requests.post')
    def test_repeated_passage_preserves_selected_original_offsets(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        claim = dict(subject_id='victim_1', field='age', value='47', source_id='s', passage_id='p1')
        post.return_value.json.return_value = {'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps({'claims': [claim, {**claim, 'passage_id': 'p0'}]})}}]}
        client = Mock()
        client.config.host = 'https://workspace.example'
        spans = [{'text': 'She was 47.', 'start': 0, 'end': 11},
                 {'text': 'She was 47.', 'start': 12, 'end': 23}]
        with patch('databricks.sdk.WorkspaceClient', return_value=client), \
                patch('research_app.research_profile.source_passages', return_value=spans):
            result = DatabricksClaimExtractor('endpoint', ['age'])('seed',
                {'s': {'text': 'She was 47.\nShe was 47.', 'url': 'https://example.com'}})
        self.assertEqual(result[0]['passage'], 'She was 47.')
        self.assertEqual(result[0]['locator']['start'], len('She was 47.\n'))
        self.assertEqual(result[0]['locator']['end'], len('She was 47.\nShe was 47.'))
        self.assertEqual(len(result), 1)

    @patch('research_app.model_request.requests.post')
    def test_unicode_evidence_is_attached_without_model_transcription(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        claim = dict(subject_id='incident', field='nature', value='murder-suicide',
                     source_id='s', passage_id='p0')
        post.return_value.json.return_value = {'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps({'claims': [claim]})}}]}
        client = Mock()
        client.config.host = 'https://workspace.example'
        with patch('databricks.sdk.WorkspaceClient', return_value=client):
            result = DatabricksClaimExtractor('endpoint', ['nature'])('seed',
                {'s': {'text': 'It\u00a0was a murder\u2011suicide.', 'url': 'https://example.com'}})
        self.assertEqual(result[0]['passage'], 'It\u00a0was a murder\u2011suicide.')
        post.assert_called_once()
        schema = post.call_args.kwargs['json']['response_format']['json_schema']['schema']
        self.assertNotIn('passage', schema['properties']['claims']['items']['properties'])
        self.assertNotIn('source_id', schema['properties']['claims']['items']['properties'])

    @patch('research_app.model_request.requests.post')
    def test_global_passage_reference_derives_its_source(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        selected = dict(subject_id='victim_1', field='age', value='47', passage_id='p1')
        post.return_value.json.return_value = {'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps({'claims': [selected]})}}]}
        client = Mock()
        client.config.host = 'https://workspace.example'
        with patch('databricks.sdk.WorkspaceClient', return_value=client):
            result = DatabricksClaimExtractor('endpoint', ['age'])('seed', {
                'first': {'text': 'Unrelated text.', 'url': 'https://example.com/first'},
                'second': {'text': 'She was 47.', 'url': 'https://example.com/second'}})
        self.assertEqual(result[0]['source_id'], 'second')
        self.assertEqual(result[0]['passage'], 'She was 47.')

    @patch('research_app.model_request.requests.post')
    def test_boolean_reference_is_rejected_without_losing_supported_claims(self, post):
        from research_app.research_profile import DatabricksClaimExtractor
        valid = dict(claim_id='a', subject_id='victim_1', field='age', value='47',
                     source_id='s', passage_id='p0')
        invalid = {**valid, 'claim_id': 'b', 'passage_id': True}
        client = Mock()
        client.config.host = 'https://workspace.example'
        post.return_value.json.return_value = {'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps({'claims': [invalid, valid]})}}]}
        with patch('databricks.sdk.WorkspaceClient', return_value=client):
            result = DatabricksClaimExtractor('configured-model', ['age'])(
                'seed', {'s': {'text': 'She was 47.', 'url': 'https://example.invalid'}})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['passage'], 'She was 47.')
        self.assertEqual(result[0]['locator']['end'], len('She was 47.'))

    def test_long_passages_are_bounded_without_changing_original_text(self):
        from research_app.research_profile import source_passages
        text = ('word ' * 800) + '\n' + ('x' * 3201)
        spans = source_passages(text)
        self.assertTrue(all(len(p['text']) <= 1600 for p in spans))
        self.assertTrue(all(text[p['start']:p['end']] == p['text'] for p in spans))
        self.assertEqual(''.join(p['text'] for p in spans), text)
        self.assertLess(len(source_passages('Menu item\n' * 600)), 10)
