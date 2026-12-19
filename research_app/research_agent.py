"""First research graph: validate a seed, search, and pause for inspection."""
from dataclasses import asdict
from datetime import datetime, timezone
from time import perf_counter
import logging
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from research_app.evidence import ADDITIONAL_DETAIL_FIELD, source_record, attributed_claim
from research_app.providers import search_web
from research_app.search_provider import SearchResponse


PADMINI_QUERY = "padmini waldron ucf"


class ResearchState(TypedDict, total=False):
    query: str
    provider: str
    results: list[dict]
    provider_request_id: str | None
    status: str
    stop_reason: str
    triage: dict
    search_run_id: str | None
    search_count: int
    search_history: list[dict]
    review_history: list[dict]
    researcher: str
    seed_query: str
    profile: dict
    gaps: list[dict]
    field_decisions: list[dict]
    sources: dict
    previous_sources: dict
    collection_review_recommended: bool
    collection_stop_reason: str
    new_source_ids: list[str]
    coded_fields: dict
    coding_review: dict
    automatic_searches: bool
    search_round: int
    round_queries: list[str]
    round_query_targets: dict
    query_plan: dict
    automatic_coded_fields: dict
    extracted_claims: list[dict]
    extracted_source_versions: dict
    extraction_search_count: int
    extraction_issues: list[dict]
    collection_search_count: int
    changed_source_ids: list[str]
    no_gain_searches: int
    research_started_at: str
    research_pass_started_at: str
    validation_cache: dict
    validation_pending: bool
    planning_stalled: str
    planning_retry: bool
    planning_failures: list[dict]
    planning_rejections: list[dict]
    continuation_history: list[dict]
    evidence_stall_searches: int
    evidence_progress_search_count: int
    evidence_progress: dict
    budget_exhausted: str
    stage_timings: list[dict]
    research_mode: str
    field_coverage: dict
    research_assessments: dict
    research_verification: dict
    verify_before_coding: bool
    verification_stop_reason: str
    research_plan: dict
    planning_history: list[dict]
    reread_history: list[dict]


def build_research_graph(
    search: Callable[[str, str], SearchResponse] = search_web,
    record_search: Callable[[SearchResponse], object] | None = None,
    checkpointer=None,
    triage=None,
    record_triage=None,
    review: bool = False,
    max_searches: int = 3,
    record_review=None,
    extract_claims=None,
    decide_claims=None,
    record_profile=None,
    collect_sources=None,
    report_stage=None,
    coding_pass=None,
    delivery_seconds: float = 480,
    required_fields: tuple[str, ...] = ("person_identity", "age", "city", "location", "agency", "manner", "medical_cause", "incident_date", "case_number"),
):
    """Dependencies are explicit so tests never need live search credentials."""
    if review and (checkpointer is None or triage is None):
        raise ValueError("Review/resume requires a checkpointer and triage model.")
    if not 1 <= max_searches <= 10:
        raise ValueError("Search budget must be between 1 and 10.")
    if (extract_claims is None) != (decide_claims is None):
        raise ValueError("Profile filling requires both extraction and field decisions.")
    if extract_claims is not None and triage is None:
        raise ValueError("Profile filling requires source triage.")
    def delivery_stop(state):
        started = state.get('research_pass_started_at') or state.get('research_started_at')
        if state.get('research_mode') == 'comprehensive' and started:
            if (datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds() >= delivery_seconds:
                return 'Research pass delivery deadline reached; saving partial results for review. Research completeness is not established.'
        return ''

    def validate_seed(state: ResearchState):
        query = state.get("query", "").strip()
        if not query:
            raise ValueError("A seed query is required.")
        provider = state.get("provider", "Exa")
        if provider not in ("Exa", "Brave"):
            raise ValueError("Provider must be Exa or Brave.")
        updates = {"query": query, "seed_query": state.get("seed_query", query), "provider": provider, "status": "searching",
                   'research_started_at': state.get('research_started_at') or datetime.now(timezone.utc).isoformat()}
        if state.get('research_mode') == 'comprehensive':
            updates['research_pass_started_at'] = state.get('research_pass_started_at') or datetime.now(timezone.utc).isoformat()
            from research_app.research_coverage import coverage_from_profile
            updates['field_coverage'] = coverage_from_profile(state, required_fields)
            updates['research_plan'] = {'action': 'search', 'query': query, 'target_fields': [],
                'source_ids': [], 'reason': 'Initial discovery from the supplied seed; establish incident identity and relevant sources.'}
        return updates

    def discover(state: ResearchState):
        response = search(state["provider"], state["query"])
        audit = None
        if record_search is not None:
            audit = record_search(response)
        result_ids: tuple[str, ...] = getattr(audit, 'search_result_ids', ())
        return {
            "results": [dict(asdict(result), result_rank=rank,
                             search_result_id=(result_ids[rank - 1] if result_ids else None))
                        for rank, result in enumerate(response.results, 1)],
            "provider_request_id": response.provider_request_id,
            "search_run_id": getattr(audit, "search_run_id", None),
            "search_count": state.get("search_count", 0) + 1,
            "search_round": state.get("search_round", 1),
            "search_history": state.get("search_history", []) + [{
                "query": state["query"], "provider": state["provider"],
                "search_round": state.get("search_round", 1),
                "search_run_id": getattr(audit, "search_run_id", None),
                "target_fields": state.get('research_plan', {}).get('target_fields', []),
            }],
            "triage": {},
        }

    def inspect_results(state: ResearchState):
        if triage is not None and state["results"]:
            from research_app.research_triage import validate_triage
            decision = triage(state["query"], state["results"])
            validate_triage(decision if "prompt_version" not in decision else {
                "assessments": decision["assessments"], "next_queries": decision["next_queries"]
            }, state["results"])
            if record_triage is not None:
                record_triage(state, decision)
            return {"triage": decision, "status": "awaiting_review",
                    "stop_reason": "Review result assessments and proposed queries."}
        return {
            "status": "awaiting_inspection" if state["results"] else "no_results",
            "stop_reason": "Review discovery results before adding automated triage.",
        }

    def review_next(state: ResearchState):
        from langgraph.types import Command, interrupt
        from research_app.research_review import ReviewDecision

        terminal = "prepare_coding" if extract_claims is not None else END
        if state.get('research_mode') == 'comprehensive' and extract_claims is not None:
            closing = Command(goto='verify_research', update={'verify_before_coding': True})
            if state.get('budget_exhausted'):
                return closing
            plan = state.get('research_plan', {})
            if state.get('planning_retry'):
                return Command(goto='plan_next_queries')
            if plan.get('action') == 'search':
                return Command(goto='discover', update={'query': plan['query'], 'round_queries': [],
                    'search_round': state.get('search_round', 1) + 1, 'status': 'searching'})
            if plan.get('action') == 'reextract':
                return Command(goto='reread_sources')
            if plan.get('action') == 'fetch':
                return Command(goto='fetch_source')
            return closing
        if state.get('budget_exhausted'):
            return Command(goto=terminal)
        automatic = state.get("automatic_searches", False)
        if automatic and extract_claims is not None:
            started = state.get('research_started_at')
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds() if started else 0
            if elapsed >= 480:
                return Command(goto=terminal, update={'round_queries': [], 'status': 'budget_reached',
                    'stop_reason': 'Research time allowance reached; reserving time for coding and saving.'})
            if state.get('no_gain_searches', 0) >= 2:
                return Command(goto=terminal, update={'round_queries': [], 'status': 'review_recommended',
                    'stop_reason': 'Two searches added no usable evidence. Review findings or explicitly continue research.'})
            # A round can contain several searches. Finish its queue before
            # planning the next pass from the accumulated profile.
            queued = state.get("round_queries", [])
            targets = state.get('round_query_targets', {})
            def still_needed(query):
                target = targets.get(query, '').lower().replace('_', ' ')
                matching = [field for name, field in state.get('profile', {}).items()
                            if name.lower().replace('_', ' ').split('.')[-1] == target]
                return not matching or any(field.get('value') is None or field.get('conflicting') for field in matching)
            queued = [query for query in queued if still_needed(query)]
            if queued:
                return Command(goto="discover", update={"query": queued[0], "round_queries": queued[1:], "status": "searching"})
            round_number = state.get("search_round", 1)
            if round_number >= max_searches:
                return Command(goto=terminal, update={"status": "budget_reached", "stop_reason": "Search round budget reached."})
            searched = {" ".join(item["query"].lower().split()) for item in state.get("search_history", [])}
            queries = []
            for proposal in state.get("triage", {}).get("next_queries", []):
                query = proposal["query"].strip()
                key = " ".join(query.lower().split())
                if key and key not in searched:
                    queries.append(query)
                    searched.add(key)
            if not queries:
                return Command(goto=terminal, update={"status": "no_next_query", "stop_reason": "No unsearched proposed queries remain."})
            return Command(goto="discover", update={"query": queries[0], "round_queries": queries[1:],
                                                     'round_query_targets': {p['query'].strip(): p['target_gap']
                                                         for p in state.get('triage', {}).get('next_queries', [])},
                                                     "search_round": round_number + 1, "status": "searching"})
        if not state["results"]:
            return Command(goto=terminal)
        if state["search_count"] >= max_searches:
            return Command(goto=terminal, update={"status": "budget_reached", "stop_reason": "Search budget reached."})
        proposals = state["triage"].get("next_queries", [])
        pending = {"search_run_id": state["search_run_id"], "query": state["query"],
                   "search_count": state["search_count"], "next_queries": proposals,
                   "collection_review_recommended": state.get("collection_review_recommended", False),
                   "collection_stop_reason": state.get("collection_stop_reason"),
                   "gaps": state.get("gaps", [])}
        automatic = state.get('automatic_searches', False)
        if automatic:
            searched = {' '.join(item['query'].lower().split()) for item in state['search_history']}
            index = next((i for i, proposal in enumerate(proposals)
                          if proposal['query'].strip() and ' '.join(proposal['query'].lower().split()) not in searched), None)
            choice = ReviewDecision.model_validate({'search_run_id': state['search_run_id'],
                'action': 'search' if index is not None else 'stop', 'query_index': index,
                'reason': 'Automatically continue with the first unsearched proposed query.' if index is not None
                          else 'No unsearched proposed query remains.'})
        else:
            choice = ReviewDecision.model_validate(interrupt(pending))
        if choice.search_run_id != state["search_run_id"]:
            raise ValueError("Review does not match the pending search run.")
        event = {**choice.model_dump(), "researcher": state.get("researcher"),
                 "decision_origin": "automatic" if automatic else "researcher",
                 "reviewed_at": datetime.now(timezone.utc).isoformat()}
        if choice.action == "search":
            if choice.query_index is None or choice.query_index >= len(proposals):
                raise ValueError("Select an existing proposed query.")
            selected = proposals[choice.query_index]
            if not selected["query"].strip():
                raise ValueError("The selected query must not be empty.")
            event["selected_proposal"] = selected
        if record_review is not None:
            event["artifact_path"] = record_review(state["search_run_id"], event)
        updates = {"review_history": state.get("review_history", []) + [event]}
        if choice.action == "stop":
            return Command(goto=terminal, update={**updates, "status": "no_next_query" if automatic else "stopped_by_researcher",
                                            "stop_reason": choice.reason})
        query = selected["query"].strip()
        previous = {" ".join(item["query"].lower().split()) for item in state["search_history"]}
        if " ".join(query.lower().split()) in previous:
            return Command(goto=terminal, update={**updates, "status": "repeated_query",
                                            "stop_reason": "The selected query was already searched."})
        return Command(goto="discover", update={**updates, "query": query, "status": "searching"})

    def collect_documents(state: ResearchState):
        if report_stage is not None:
            report_stage('collecting_sources')
        previous_sources = state.get("sources", {})
        eligible = {item["result_rank"] for item in state.get("triage", {}).get("assessments", [])
                    if item["label"] in ("candidate_evidence", "primary_target", "uncertain")}
        if collect_sources is not None:
            sources = collect_sources(state["results"], state.get("triage", {}).get("assessments", []),
                                      state.get("search_run_id") or str(state["search_count"]),
                                      existing_sources=previous_sources)
        else:
            sources = dict(previous_sources)
            for r in state["results"]:
                if r["result_rank"] not in eligible:
                    continue
                source_id = f"{state.get('search_run_id') or state['search_count']}:{r['result_rank']}"
                sources[source_id] = source_record(
                    source_id, url=r["url"], text=r.get("snippet") or "",
                    title=r.get("title"), published_at=r.get("published_date"),
                    search_run_id=state.get("search_run_id"), result_rank=r["result_rank"])
        return {'sources': sources, 'previous_sources': previous_sources,
                'collection_search_count': state['search_count']}

    def collect_and_extract(state: ResearchState):
        if state.get('collection_search_count') != state['search_count']:
            state = {**state, **collect_documents(state)}
        sources, previous_sources = state['sources'], state.get('previous_sources', {})
        seed = state.get("seed_query", state["query"])
        if report_stage is not None:
            report_stage('extracting_claims')
        from research_app.evidence_registry import identity
        versions = {key: identity(source.get('text'), source.get('evidence_kind')) for key, source in sources.items()}
        changed = {key: source for key, source in sources.items()
                   if versions[key] != state.get('extracted_source_versions', {}).get(key)}
        claims = [c for c in state.get('extracted_claims', []) if c['source_id'] in sources and c['source_id'] not in changed]
        usable = {key: source for key, source in changed.items()
                  if source.get('evidence_kind') != 'search_excerpt'}
        if usable:
            contextual = getattr(type(extract_claims), 'extract_new', None)
            extracted = (contextual(extract_claims, seed, usable, state.get('profile', {}),
                                    existing_details=[c for c in claims if c['field'] == ADDITIONAL_DETAIL_FIELD])
                         if contextual else extract_claims(seed, usable))
            claims.extend(attributed_claim(c, usable) for c in extracted)
        issues = [issue for issue in state.get('extraction_issues', []) if issue.get('source_id') not in usable]
        current_issues = getattr(extract_claims, 'extraction_issues', [])
        if usable and isinstance(current_issues, list):
            issues.extend(current_issues)
        return {'sources': sources, 'previous_sources': previous_sources,
                'extraction_issues': issues,
                'extracted_claims': claims, 'extracted_source_versions': versions,
                'changed_source_ids': list(changed), 'extraction_search_count': state['search_count']}

    def fill_profile(state: ResearchState):
        from research_app.research_profile import update_profile, FILL_RUBRIC_VERSION, validation_context

        # Old checkpoints may already point here without an extraction checkpoint.
        if state.get('extraction_search_count') != state['search_count']:
            state = {**state, **collect_and_extract(state)}
        sources, previous_sources = state['sources'], state.get('previous_sources', {})
        claims, versions = state['extracted_claims'], state['extracted_source_versions']
        changed = state.get('changed_source_ids', [])
        seed = state.get('seed_query', state['query'])
        if report_stage is not None:
            report_stage('validating_claims')
        from research_app.evidence_registry import identity
        coded_candidates = [c for c in claims if c['field'] != ADDITIONAL_DETAIL_FIELD]
        new_claims = [c for c in coded_candidates if c['source_id'] in changed]
        affected = {(c['subject_id'], c['field']) for c in new_claims}
        outdated = any(c.get('rubric_version') != FILL_RUBRIC_VERSION
                       for field in state.get('profile', {}).values() for c in field.get('claims', []))
        old_subjects = {c['subject_id'] for c in coded_candidates if c['source_id'] not in changed}
        ambiguous_identity = outdated or any(c['subject_id'] not in old_subjects or 'identity' in c['field'].lower()
                                            for c in new_claims)
        candidates = [c for c in coded_candidates if ambiguous_identity or (c['subject_id'], c['field']) in affected] if changed or outdated else []
        cache = dict(state.get('validation_cache', {}))
        relevant_profile = {key: field for key, field in state.get('profile', {}).items()
                            if ambiguous_identity or any(c['claim_id'] in {x['claim_id'] for x in candidates}
                                for c in field.get('claims', []))}
        batches = [candidates[index:index + 8] for index in range(0, len(candidates), 8)]
        keys = [identity(FILL_RUBRIC_VERSION, seed, batch, validation_context(batch, sources), relevant_profile)
                for batch in batches]
        for batch, key in zip(batches, keys):
            if key not in cache:
                batch_decision = decide_claims(seed, batch, sources, relevant_profile)
                update_profile(state.get('profile', {}), batch, sources, batch_decision['answers'], ())
                artifact = record_profile(state['search_run_id'], batch_decision) if record_profile else None
                cache[key] = {'answers': batch_decision['answers'], 'artifact_path': artifact}
                if any(other not in cache for other in keys):
                    return {'validation_cache': cache, 'validation_pending': True}
                break
        decision = {'answers': {claim_id: answer for key in keys
                               for claim_id, answer in cache[key]['answers'].items()},
                    'batch_artifacts': [cache[key].get('artifact_path') for key in keys]}
        updated = update_profile(state.get("profile", {}), candidates, sources, decision["answers"], required_fields)
        from research_app.collection_planning import plan_collection
        plan = plan_collection(seed, sources, previous_sources, updated["gaps"],
                               state["search_history"], state.get("triage", {}).get("next_queries", []),
                               result_ranks=[r["result_rank"] for r in state["results"]])
        usable_new = [key for key in plan['new_source_ids'] if sources[key].get('evidence_kind') != 'search_excerpt']
        current_urls = {result['url'] for result in state['results']}
        retrieval_failed = any(source.get('retrieval_status') == 'failed' and source['url'] in current_urls
                               for source in sources.values())
        no_gain = 0 if usable_new or retrieval_failed else state.get('no_gain_searches', 0) + 1
        triage_output = {**state.get("triage", {}), "next_queries": plan.pop("next_queries")}
        event = {"search_run_id": state.get("search_run_id"), "claims": claims, "sources": sources, **decision}
        if record_profile is not None and candidates:
            event["artifact_path"] = record_profile(state["search_run_id"], {**event, **updated})
            event = {key: value for key, value in event.items() if key not in ('sources', 'request', 'response', 'claims', 'attempts', 'batches', 'correction_attempts')}
        history = [{key: value for key, value in old.items() if key not in ('sources', 'request', 'response', 'claims', 'attempts', 'batches', 'correction_attempts')}
                   if old.get('artifact_path') else old for old in state.get('field_decisions', [])]
        result = {**updated, **plan, "sources": sources, "previous_sources": {}, "triage": triage_output,
                'no_gain_searches': no_gain,
                'validation_cache': cache,
                'validation_pending': False,
                "extracted_claims": claims, "extracted_source_versions": versions,
                "field_decisions": history + ([event] if candidates else []),
                "status": "awaiting_review",
                "stop_reason": "Review collected evidence and decide whether to continue collection."}
        if state.get('research_mode') == 'comprehensive':
            from research_app.research_coverage import coverage_from_profile
            result['field_coverage'] = coverage_from_profile({**state, **result}, required_fields)
            before = {c['claim_id'] for field in state.get('profile', {}).values() for c in field.get('claims', [])}
            after = {c['claim_id'] for field in updated.get('profile', {}).values() for c in field.get('claims', [])}
            stalled = state.get('evidence_stall_searches', 0)
            from research_app.research_coverage import supported_facts
            new_facts = supported_facts(updated.get('profile', {})) - supported_facts(state.get('profile', {}))
            if new_facts:
                stalled = 0
            elif state.get('evidence_progress_search_count') != state['search_count']:
                stalled += 1
            result.update(evidence_stall_searches=stalled, evidence_progress_search_count=state['search_count'])
            result['evidence_progress'] = {'new_validated_claims': len(after - before),
                'new_supported_facts': len(new_facts),
                'removed_validated_claims': len(before - after), 'search_count': state['search_count']}
        return result

    def plan_next_queries(state: ResearchState):
        if state.get('research_mode') == 'comprehensive':
            return comprehensive_plan(state)
        # Plan at round boundaries, using the evidence accumulated across searches.
        planner = getattr(type(triage), "plan_queries", None)
        if (planner is None or not state.get("automatic_searches") or state.get("round_queries")
                or state.get('no_gain_searches', 0) >= 2
                or state.get("search_round", 1) >= max_searches or not state.get("results")):
            return {}
        context = {
            "seed_query": state.get("seed_query"), "profile": state.get("profile", {}),
            "gaps": state.get("gaps", []), "search_history": state.get("search_history", []),
            "sources": [{key: source.get(key) for key in
                         ("source_id", "title", "url", "publisher", "source_type", "retrieval_status")}
                        for source in state.get("sources", {}).values()],
        }
        decision = planner(triage, state["query"], state["results"], context)
        from research_app.research_triage import validate_query_plan
        validate_query_plan({"next_queries": decision["next_queries"]}, state["results"])
        return {"query_plan": decision, "triage": {**state["triage"], "next_queries": decision["next_queries"]}}

    def comprehensive_plan(state, *, verification=False):
        from research_app.research_coverage import coverage_from_profile, validate_research_plan, work_list, source_version, PlanningRejected, ResearchPlanningStalled
        coverage = coverage_from_profile(state, required_fields)
        planner = getattr(type(triage), 'plan_queries', None)
        if planner is None:
            raise ValueError('Comprehensive research requires a structured planner.')
        processing_keys = ('processed_source_ids', 'pending_source_ids', 'failed_source_ids')
        processing = {key: sorted({source_id for field in coverage.values() for source_id in field.get(key, [])})
                      for key in processing_keys}
        planner_coverage = {name: {key: value for key, value in field.items()
                                  if key not in (*processing_keys, 'assessment')}
                            for name, field in coverage.items()}
        from research_app.research_profile import required_relation, explicit_event_date, explicit_ownership
        decisions = {key: answer for batch in state.get('validation_cache', {}).values()
                     for key, answer in batch.get('answers', {}).items()}
        accepted = {claim['claim_id'] for field in state.get('profile', {}).values() for claim in field.get('claims', [])}
        rejected = {}
        for claim in state.get('extracted_claims', []):
            if claim['claim_id'] in accepted or claim['claim_id'] not in decisions:
                continue
            answer = decisions[claim['claim_id']]
            relation = required_relation(claim['field'])
            reason = answer.get('reason', 'Not accepted by evidence validation.')
            if relation in ('death', 'incident') and not explicit_event_date(claim, state['sources'][claim['source_id']], relation):
                reason = 'No explicit ' + relation + ' event linked to this date in the source context. Human review may be needed.'
            elif relation == 'ownership' and not explicit_ownership(claim['passage']):
                reason = 'Source does not explicitly establish ownership; use or issue is insufficient.'
            item = {'value': claim['value'], 'source_id': claim['source_id'], 'reason': reason}
            entries = rejected.setdefault(claim['field'], [])
            if item not in entries and len(entries) < 3:
                entries.append(item)
        context = {'research_mode': 'comprehensive', 'verification': verification,
            'checkpoint_recovery': True, 'planning_failures': state.get('planning_failures', []),
            'progress_feedback': {'consecutive_searches_without_validated_evidence': state.get('evidence_stall_searches', 0),
                'last_evidence_update': state.get('evidence_progress', {}),
                'last_action': state.get('research_plan'), 'stalled_search_threshold': 3},
            'rejected_candidates': rejected,
            'preceding_stop_reason': state.get('research_plan', {}).get('reason') if verification else None,
            'seed_query': state.get('seed_query'),
            'validated_evidence': {name: {'value': field.get('value'), 'conflicting': field.get('conflicting', False),
                'claims': [{key: claim.get(key) for key in ('value', 'source_id', 'passage')}
                           for claim in field.get('claims', [])]}
                for name, field in state.get('profile', {}).items() if field.get('claims')},
            'required_fields': list(coverage), 'field_coverage': planner_coverage,
            'source_processing': processing,
            'research_assessments': state.get('research_assessments', {}),
            'search_history': state.get('search_history', []), 'reread_history': state.get('reread_history', []),
            'coded_fields': state.get('automatic_coded_fields', {}) if verification else {},
            'extraction_issues': state.get('extraction_issues', []),
            'sources': [{'source_id': key, **{name: source.get(name) for name in
                         ('title', 'url', 'final_url', 'publisher', 'source_type', 'retrieval_status', 'retrieval_error', 'links', 'evidence_kind')},
                         'content_version': source_version(source),
                         'has_text': bool(source.get('text')), 'excerpt': (source.get('text') or '')[:1200]}
                        for key, source in state.get('sources', {}).items()]}
        context['work_list'] = work_list(context)
        decision = None
        try:
            decision = planner(triage, state['query'], state.get('results', []), context)
            plan = validate_research_plan({key: decision[key] for key in
                ('action', 'query', 'target_fields', 'source_ids', 'reason', 'assessments')}, context)
        except ResearchPlanningStalled:
            raise
        except ValueError as exc:
            audit = exc.audit if isinstance(exc, PlanningRejected) else {'proposal': decision, 'validation_error': str(exc)}
            rejection = {'reason': str(exc), 'proposal': audit.get('proposal'), 'verification': verification,
                         'category': audit.get('category', type(exc).__name__)}
            if record_profile is not None:
                rejection['artifact_path'] = record_profile(state.get('search_run_id'), audit)
            failures = state.get('planning_failures', []) + [rejection]
            updates = {'planning_failures': failures, 'planning_retry': len(failures) < 3,
                'planning_rejections': state.get('planning_rejections', []) + [rejection]}
            if len(failures) >= 3:
                reason = 'Planner could not select valid remaining work after two recovery attempts. ' + str(exc)
                updates.update(planning_stalled=reason, stop_reason=reason, research_plan={'action': 'finish', 'reason': reason})
            return updates
        event = {**plan, 'verification': verification, 'search_count': state.get('search_count', 0)}
        if record_profile is not None:
            event['artifact_path'] = record_profile(state.get('search_run_id'), {**decision, 'verification': verification})
        assessments = {**state.get('research_assessments', {}),
                       **{item['field']: {'reason': item['reason'], 'attempt_refs': item['attempt_refs']} for item in plan['assessments']}}
        return {'research_plan': plan, 'research_assessments': assessments, 'planning_failures': [], 'planning_retry': False,
                'field_coverage': coverage_from_profile({**state, 'research_assessments': assessments}, required_fields),
                'planning_history': state.get('planning_history', []) + [event],
                'research_verification': {'status': 'needs_research', 'reason': plan['reason'], 'unaddressed_fields': []}}

    def fetch_source(state: ResearchState):
        plan = state['research_plan']
        results = [dict(result_rank=1, url=plan['query'], title=plan['query'], snippet='', discovered_from=plan['source_ids'])]
        assessments = [dict(result_rank=1, label='primary_target')]
        sources = collect_sources(results, assessments, state['search_run_id'], existing_sources=state['sources'])
        fetched = [key for key in sources if key not in state['sources']]
        return {'sources': sources, 'previous_sources': state['sources'],
            'collection_search_count': state['search_count'],
            'reread_history': state.get('reread_history', []) + [dict(source_ids=fetched, target_fields=plan['target_fields'])]}

    def reread_sources(state: ResearchState):
        plan = state['research_plan']
        selected = {key: state['sources'][key] for key in plan['source_ids']}
        if report_stage is not None:
            report_stage('extracting_claims')
        focused = getattr(type(extract_claims), 'extract_fields', None)
        claims = {c['claim_id']: c for c in state.get('extracted_claims', [])}
        extracted = (focused(extract_claims, state.get('seed_query', state['query']), selected,
                             state.get('profile', {}), plan['target_fields'],
                             existing_details=[c for c in claims.values() if c['field'] == ADDITIONAL_DETAIL_FIELD]) if focused else
                     extract_claims(state.get('seed_query', state['query']), selected))
        for candidate in extracted:
            claim = attributed_claim(candidate, selected)
            claims[claim['claim_id']] = claim
        signature = {'source_ids': sorted(set(plan['source_ids'])), 'target_fields': sorted(set(plan['target_fields']))}
        from research_app.research_coverage import source_version
        signature['source_versions'] = {key: source_version(source) for key, source in selected.items()}
        issues = [issue for issue in state.get('extraction_issues', []) if issue.get('source_id') not in selected]
        current = getattr(extract_claims, 'extraction_issues', [])
        if isinstance(current, list):
            issues.extend(current)
        return {'extracted_claims': list(claims.values()), 'changed_source_ids': list(selected),
                'extraction_issues': issues, 'reread_history': state.get('reread_history', []) + [signature]}

    def verify_research(state: ResearchState):
        from langgraph.types import Command
        if state.get('research_mode') != 'comprehensive':
            return Command(goto='final_coding')
        if report_stage is not None:
            report_stage('verifying_research')
        from research_app.research_coverage import verification_result
        def finish(reason, updates=None):
            updates = dict(updates or {})
            if state.get('verify_before_coding'):
                updates['verification_stop_reason'] = reason
                return Command(goto='prepare_coding', update=updates)
            updates['research_verification'] = verification_result({**state, **updates}, required_fields, reason)
            return Command(goto='final_coding', update=updates)

        deadline = delivery_stop(state)
        if deadline:
            return finish(deadline, {'budget_exhausted': deadline})
        if state.get('planning_stalled'):
            return finish(state['planning_stalled'])
        if state.get('budget_exhausted'):
            return finish(state['budget_exhausted'])
        from research_app.research_coverage import ResearchPlanningStalled
        from research_app.usage_store import ResearchAllowanceReached
        try:
            updates = comprehensive_plan(state, verification=True)
        except ResearchAllowanceReached as exc:
            return finish(str(exc), {'budget_exhausted': str(exc)})
        except ResearchPlanningStalled as exc:
            return finish(str(exc), {'planning_stalled': str(exc), 'stop_reason': str(exc)})
        if updates.get('planning_retry'):
            return Command(goto='verify_research', update=updates)
        if updates.get('planning_stalled'):
            return finish(updates['planning_stalled'], updates)
        plan = updates['research_plan']
        if plan['action'] != 'finish':
            return Command(goto='review_next', update=updates)
        return finish(plan['reason'], updates)

    def prepare_coding(state: ResearchState):
        if coding_pass is None or not state.get('sources'):
            return {'status': 'awaiting_coding_review'}
        if report_stage is not None:
            report_stage('final_coding')
        coded = coding_pass(state.get('seed_query', state['query']), state.get('profile', {}),
                            state['sources'], required_fields)
        return {'automatic_coded_fields': coded, 'coded_fields': coded, 'status': 'awaiting_coding_review'}

    def final_coding(state: ResearchState):
        # Keep this node name so persisted final-coding checkpoints can resume.
        from research_app.coding_review import review_field_names

        if not state.get('sources'):
            return {'status': 'no_evidence', 'stop_reason': state.get('budget_exhausted') or
                    'No source material was collected for coding review.'}
        automatic = state.get('automatic_coded_fields', {})
        event = {'automatic_fields': automatic, 'decision_origin': 'automatic',
                 'unresolved_fields': [name for name in review_field_names(state.get('profile', {}), required_fields)
                                       if name not in automatic],
                 'prepared_at': datetime.now(timezone.utc).isoformat()}
        comprehensive = state.get('research_mode') == 'comprehensive'
        verified = state.get('research_verification', {})
        if comprehensive:
            if state.get('verify_before_coding'):
                from research_app.research_coverage import verification_result
                verified = verification_result(state, required_fields, state['verification_stop_reason'])
            event['field_coverage'] = state.get('field_coverage', {})
            event['research_verification'] = verified
        if record_profile is not None:
            event['artifact_path'] = record_profile(state['search_run_id'], event)
        return {'coded_fields': automatic, 'coding_review': event,
                **({'research_verification': verified} if comprehensive else {}),
                'status': ('research_incomplete' if comprehensive and verified.get('status') != 'complete'
                           and not automatic else 'ready_for_case_review'),
                'stop_reason': (verified.get('reason', 'Research verification is incomplete.') if comprehensive else
                    state.get('stop_reason') or 'Research complete. Resolve coding and approve the case in the case Review tab.')}

    def bounded(node):
        def run(state):
            deadline = delivery_stop(state)
            if deadline:
                if node.__name__ != 'prepare_coding':
                    return {'budget_exhausted': deadline, 'stop_reason': deadline,
                            'planning_retry': False, 'validation_pending': False, 'round_queries': []}
                state = {**state, 'budget_exhausted': deadline}
            if state.get('budget_exhausted') and node.__name__ != 'prepare_coding':
                return {}
            from research_app.usage_store import ResearchAllowanceReached
            from research_app.research_coverage import ResearchPlanningStalled
            started = perf_counter()
            try:
                if report_stage is not None and node.__name__ in ('discover', 'inspect_results', 'plan_next_queries'):
                    report_stage(node.__name__)
                updates = node(state)
                if deadline:
                    updates['budget_exhausted'] = deadline
            except ResearchAllowanceReached as exc:
                updates = {'budget_exhausted': str(exc), 'stop_reason': str(exc), 'round_queries': []}
                if node.__name__ == 'prepare_coding':
                    updates.update(automatic_coded_fields={}, coded_fields={})
            except ResearchPlanningStalled as exc:
                updates = {'planning_stalled': str(exc), 'stop_reason': str(exc), 'planning_retry': False,
                           'research_plan': {'action': 'finish', 'reason': str(exc)}}
            finally:
                logging.getLogger(__name__).info('Research stage %s completed in %.3fs', node.__name__, perf_counter() - started)
            updates['stage_timings'] = state.get('stage_timings', []) + [
                {'stage': node.__name__, 'seconds': round(perf_counter() - started, 3),
                 'search_count': state.get('search_count', 0)}]
            return updates
        return run

    graph = StateGraph(ResearchState)
    graph.add_node("validate_seed", validate_seed)
    graph.add_node("discover", bounded(discover))
    graph.add_node("inspect_results", bounded(inspect_results))
    graph.add_edge(START, "validate_seed")
    graph.add_edge("validate_seed", "discover")
    graph.add_edge("discover", "inspect_results")
    last_node = "inspect_results"
    if extract_claims is not None:
        graph.add_node("fill_profile", bounded(fill_profile))
        graph.add_node("collect_documents", bounded(collect_documents))
        graph.add_node("collect_and_extract", bounded(collect_and_extract))
        graph.add_edge("inspect_results", "collect_documents")
        graph.add_edge("collect_documents", "collect_and_extract")
        graph.add_edge("collect_and_extract", "fill_profile")
        graph.add_node("plan_next_queries", bounded(plan_next_queries))
        graph.add_conditional_edges('fill_profile',
            lambda state: 'fill_profile' if state.get('validation_pending') and not state.get('budget_exhausted') else 'plan_next_queries',
            ['fill_profile', 'plan_next_queries'])
        last_node = "plan_next_queries"
    if review:
        destinations = ("discover", "prepare_coding", 'reread_sources', 'fetch_source', 'plan_next_queries', 'verify_research', END) if extract_claims is not None else ("discover", END)
        graph.add_node("review_next", review_next, destinations=destinations)
        graph.add_edge(last_node, "review_next")
        if extract_claims is not None:
            graph.add_node("prepare_coding", bounded(prepare_coding))
            graph.add_node('reread_sources', bounded(reread_sources))
            graph.add_node('fetch_source', bounded(fetch_source))
            graph.add_edge('fetch_source', 'collect_and_extract')
            graph.add_edge('reread_sources', 'fill_profile')
            graph.add_node('verify_research', verify_research, destinations=('review_next', 'prepare_coding', 'final_coding', 'verify_research'))
            graph.add_conditional_edges('prepare_coding',
                lambda state: 'final_coding' if state.get('verify_before_coding') else 'verify_research',
                ['final_coding', 'verify_research'])
            graph.add_node("final_coding", final_coding)
            graph.add_edge("final_coding", END)
    else:
        graph.add_edge(last_node, END)
    return graph.compile(checkpointer=checkpointer)


def main():
    import argparse
    import json
    from research_app.search_audit import SearchAuditStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("Exa", "Brave"), default="Exa")
    parser.add_argument("--query", default=PADMINI_QUERY)
    parser.add_argument("--actor", required=True, help="Researcher identity for the audit record")
    parser.add_argument("--triage", action="store_true", help="Assess results using the Databricks model endpoint")
    parser.add_argument("--local-audit", help="Use a local SQLite audit database and artifact directory")
    args = parser.parse_args()
    if args.local_audit:
        from research_app.search_audit import SQLiteSearchAuditStore
        store = SQLiteSearchAuditStore(args.local_audit)
    else:
        store = SearchAuditStore.from_environment()
    from research_app.research_triage import DatabricksTriage
    model = DatabricksTriage.from_environment() if args.triage else None
    graph = build_research_graph(
        record_search=lambda response: store.record(response, args.actor), triage=model,
        record_triage=lambda state, decision: store.record_triage(state["search_run_id"], decision),
    )
    for update in graph.stream({"query": args.query, "provider": args.provider}, stream_mode="updates"):
        print(json.dumps(update, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
