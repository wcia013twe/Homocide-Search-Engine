"""The investigation workspace inside a case."""
import streamlit as st

from research_app.issue_reporting import capture_error
from research_app.evidence_groups import deduplicate_sources, state_evidence
from research_app.evidence_view import render_fields, render_source_title
from research_app.investigation_progress import activity_label, submitted_text, timing_text


def render_live(task, case_id=None, investigation_number=None, saved_state=None):
    """The case fragment owns polling, so forms have one stable render scope."""
    st.session_state['issue_active_investigation'] = task['id']
    from research_app.hosted_session import open_hosted_session, scoped_session_id
    from research_app.issue_reporting import observe_task_status
    try:
        from research_app.investigation_tasks import get_task, get_case_task
        if task['status'] != 'saved':
            task = get_case_task(task['id'], case_id) if case_id else get_task(task['id'], st.session_state['research_user'])
        observe_task_status(task)
        status = task['status']
        st.subheader(task['query'])
        status_text = status.replace('_', ' ').capitalize()
        number = f'Investigation #{investigation_number}' if investigation_number is not None else ''
        st.caption(' · '.join(part for part in (number, status_text, submitted_text(task)) if part))
        if status in ('queued', 'running'):
            st.write(activity_label(task))
        if task['status'] in ('failed', 'interrupted'):
            from research_app.issue_reporting import sanitize
            st.session_state['issue_last_error'] = {
                'operation': 'Investigation failed', 'error_type': 'InvestigationFailure',
                'message': sanitize(task.get('error') or task['status']),
                'investigation_id': task['id'], 'frames': [],
            }
            st.error('**Investigation stopped**\n\nThe investigation could not finish. Saved findings are available below.')
            from research_app.review_controls import render_retry_controls
            render_retry_controls(task)
        elif task['status'] == 'queued':
            return
        elif task['status'] == 'research_incomplete':
            st.warning('Research is incomplete. Saved findings are preserved; inspect the stopping reason and remaining fields.')
            from research_app.review_controls import render_retry_controls
            render_retry_controls(task)
        elif task['status'] == 'saved' or task.get('stage') == 'codex_import':
            if saved_state:
                _render_research(task, saved_state)
            else:
                st.info('Saved findings are available in the case Review and Sources tabs.')
            return
        key = scoped_session_id(task['id'], task['actor'])
        with open_hosted_session(key, read_only=True) as session:
            snapshot = session.inspect(key, task['actor'])
    except ValueError:
        if saved_state:
            st.info('Showing the last findings saved to this case.')
            _render_research(task, saved_state)
        else:
            st.caption('Preparing the first saved checkpoint. Progress updates automatically.')
        return
    except Exception as exc:
        capture_error(exc, 'investigation_detail.render_live')
        st.error('Investigation details are temporarily unavailable. Saved research is preserved. Reload this view to try again.')
        return
    from research_app.evidence_registry import annotate_state
    try:
        state = annotate_state(task['id'], snapshot.values)
    except Exception as exc:
        capture_error(exc, 'investigation_detail.render_live')
        st.error('Saved evidence references are temporarily unavailable. Reload this view to try again.')
        return
    pending = [item.value for item in snapshot.tasks for item in item.interrupts]
    if task['status'] == 'awaiting_review' and pending:
        st.info('This older investigation can be completed without individual field decisions.' if pending[0].get('stage') == 'final_coding'
                else 'Your input is needed to choose the next research step.')
        if task['actor'] == st.session_state['research_user']:
            from research_app.review_controls import render_review_controls
            render_review_controls(task, snapshot)
        else:
            st.caption('The investigation owner can submit this decision. You can inspect the saved findings below.')
    elif task['status'] == 'finished':
        if state.get('research_verification', {}).get('status') == 'complete':
            st.success('Research verification complete. Review the combined findings before approving the case.')
        else:
            st.warning('Partial results are ready for case review. Research completeness has not been verified. Review the saved findings, unknown fields and stopping reason before approval.')
        if case_id:
            from research_app.cases import _start_investigation, open_case
            with st.container(horizontal=True):
                st.button('Open case review', type='primary', key='review_' + task['id'],
                          on_click=open_case, args=(case_id, 'Review'))
                st.button('Continue research', type='tertiary', key='continue_' + task['id'], on_click=_start_investigation,
                          args=({'id': case_id, 'title': task['query']},),
                          help='Choose a focused follow-up search and add its investigation to this case.')
    _render_research(task, state)


def _render_research(task, state):
    fields, sources = state_evidence(state)
    documents = deduplicate_sources(sources)
    history = state.get('search_history') or []
    gaps = state.get('gaps') or []
    supported = sum(bool(field.get('claims')) for field in fields.values())
    searches = state.get('search_count') or len(history)
    st.caption(f'{supported} fields with evidence · {len(documents)} sources · {searches} searches')

    findings, attention = st.columns([2, 1], gap='large')
    with findings:
        st.markdown('**Findings**')
        st.caption('Evidence from this investigation. Confirm case-wide decisions in Review.')
        render_fields(fields, sources, mode='live', key='investigation_' + task['id'], compact=True)
    with attention:
        st.markdown('**Needs attention**')
        if state.get('stop_reason') and task['status'] not in ('queued', 'running'):
            st.write(state['stop_reason'])
        for gap in gaps:
            st.markdown('**' + gap['field'].replace('_', ' ') + '**')
            st.write(gap['reason'])
        if not gaps:
            st.caption('No unresolved fields were recorded.' if 'gaps' in state else 'No field assessment has been saved yet.')
        if state.get('research_mode') == 'comprehensive':
            from research_app.coverage_view import render_coverage
            render_coverage([{'investigation_id': task['id'], 'snapshot': state}])

    if history:
        with st.expander(f'Search history ({len(history)})'):
            index = st.selectbox(
                'Search', range(len(history)), index=len(history) - 1,
                format_func=lambda i: f"Search {i + 1}: {history[i]['query']}",
                key='investigation_search_history_' + task['id'],
            )
            search = history[index]
            run_id = search.get('search_run_id')
            if search.get('provider') or state.get('provider'):
                st.caption(search.get('provider') or state['provider'])
            if run_id:
                for source in sources.values():
                    if source.get('search_run_id') == run_id:
                        render_source_title(st, source.get('title') or source.get('url') or 'Saved source', source.get('url'))
                for event in state.get('review_history', []):
                    if event.get('search_run_id') == run_id:
                        proposal = event.get('selected_proposal', {})
                        st.write('Continue: ' + proposal['query'] if proposal else 'Stop collection')
                        if event.get('reason'):
                            st.caption(event['reason'])
    if documents:
        with st.expander(f'Saved sources ({len(documents)})'):
            index = st.selectbox(
                'Source', range(len(documents)),
                format_func=lambda i: documents[i]['source'].get('title') or documents[i]['source'].get('url') or 'Saved source',
                key='investigation_source_' + task['id'],
            )
            document = documents[index]
            source = document['source']
            render_source_title(st, source.get('title') or source.get('url') or 'Saved source', source.get('url'))
            passages = dict.fromkeys(claim['passage'] for field in fields.values() for claim in field.get('claims', [])
                                     if claim.get('source_id') in document['captures'] and claim.get('passage'))
            if passages:
                for passage in passages:
                    st.text(f'“{passage}”')
            else:
                st.text(source.get('snippet') or 'No saved excerpt is available.')
            if source.get('text') and st.checkbox('Show full saved text', key=f'investigation_source_text_{task["id"]}_{index}'):
                st.text(source['text'])

    with st.expander('Investigation details'):
        if timing := timing_text(task):
            st.caption(timing)
        if task.get('error'):
            st.caption(task['error'])
        if state.get('extraction_issues'):
            st.caption(f"{len(state['extraction_issues'])} candidate evidence references could not be verified and were excluded.")
