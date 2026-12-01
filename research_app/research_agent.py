"""First research graph: validate a seed, search, and pause for inspection."""
from dataclasses import asdict
from datetime import datetime, timezone
from time import perf_counter
import logging
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from research_app.evidence import source_record, attributed_claim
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
    validation_cache: dict
    budget_exhausted: str
    stage_timings: list[dict]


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
    def validate_seed(state: ResearchState):
        query = state.get("query", "").strip()
        if not query:
            raise ValueError("A seed query is required.")
        provider = state.get("provider", "Exa")
        if provider not in ("Exa", "Brave"):
            raise ValueError("Provider must be Exa or Brave.")
        return {"query": query, "seed_query": state.get("seed_query", query), "provider": provider, "status": "searching",
                'research_started_at': state.get('research_started_at') or datetime.now(timezone.utc).isoformat()}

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
            extracted = (contextual(extract_claims, seed, usable, state.get('profile', {}))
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
        new_claims = [c for c in claims if c['source_id'] in changed]
        affected = {(c['subject_id'], c['field']) for c in new_claims}
        outdated = any(c.get('rubric_version') != FILL_RUBRIC_VERSION
                       for field in state.get('profile', {}).values() for c in field.get('claims', []))
        old_subjects = {c['subject_id'] for c in claims if c['source_id'] not in changed}
        ambiguous_identity = outdated or any(c['subject_id'] not in old_subjects or 'identity' in c['field'].lower()
                                            for c in new_claims)
        candidates = [c for c in claims if ambiguous_identity or (c['subject_id'], c['field']) in affected] if changed or outdated else []
        cache = dict(state.get('validation_cache', {}))
        relevant_profile = {key: field for key, field in state.get('profile', {}).items()
                            if ambiguous_identity or any(c['claim_id'] in {x['claim_id'] for x in candidates}
                                for c in field.get('claims', []))}
        cache_key = identity(FILL_RUBRIC_VERSION, seed, candidates, validation_context(candidates, sources), relevant_profile)
        decision = cache.get(cache_key)
        if decision is None:
            decision = decide_claims(seed, candidates, sources, relevant_profile) if candidates else {'answers': {}}
        updated = update_profile(state.get("profile", {}), candidates, sources, decision["answers"], required_fields)
        if candidates:
            cache[cache_key] = {'answers': decision['answers']}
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
            event = {key: value for key, value in event.items() if key not in ('sources', 'request', 'response', 'claims', 'attempts')}
        history = [{key: value for key, value in old.items() if key not in ('sources', 'request', 'response', 'claims', 'attempts')}
                   if old.get('artifact_path') else old for old in state.get('field_decisions', [])]
        return {**updated, **plan, "sources": sources, "previous_sources": {}, "triage": triage_output,
                'no_gain_searches': no_gain,
                'validation_cache': cache,
                "extracted_claims": claims, "extracted_source_versions": versions,
                "field_decisions": history + ([event] if candidates else []),
                "status": "awaiting_review",
                "stop_reason": "Review collected evidence and decide whether to continue collection."}

    def plan_next_queries(state: ResearchState):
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
            return {'status': 'no_evidence', 'stop_reason': 'No source material was collected for coding review.'}
        automatic = state.get('automatic_coded_fields', {})
        event = {'automatic_fields': automatic, 'decision_origin': 'automatic',
                 'unresolved_fields': [name for name in review_field_names(state.get('profile', {}), required_fields)
                                       if name not in automatic],
                 'prepared_at': datetime.now(timezone.utc).isoformat()}
        if record_profile is not None:
            event['artifact_path'] = record_profile(state['search_run_id'], event)
        return {'coded_fields': automatic, 'coding_review': event, 'status': 'ready_for_case_review',
                'stop_reason': state.get('stop_reason') or 'Research complete. Resolve coding and approve the case in the case Review tab.'}

    def bounded(node):
        def run(state):
            if state.get('budget_exhausted') and node.__name__ != 'prepare_coding':
                return {}
            from research_app.usage_store import ResearchAllowanceReached
            started = perf_counter()
            try:
                if report_stage is not None and node.__name__ in ('discover', 'inspect_results', 'plan_next_queries'):
                    report_stage(node.__name__)
                updates = node(state)
            except ResearchAllowanceReached as exc:
                updates = {'budget_exhausted': str(exc), 'stop_reason': str(exc), 'round_queries': []}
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
        graph.add_edge("fill_profile", "plan_next_queries")
        last_node = "plan_next_queries"
    if review:
        destinations = ("discover", "prepare_coding", END) if extract_claims is not None else ("discover", END)
        graph.add_node("review_next", review_next, destinations=destinations)
        graph.add_edge(last_node, "review_next")
        if extract_claims is not None:
            graph.add_node("prepare_coding", bounded(prepare_coding))
            graph.add_edge("prepare_coding", "final_coding")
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
