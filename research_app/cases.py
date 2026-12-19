"""Case library and the shared Investigations, Review, and Sources workspace."""
from html import escape

import pandas as pd
import streamlit as st
from research_app.issue_reporting import capture_error

from research_app.collaboration import CaseStore
from research_app.evidence import ADDITIONAL_DETAIL_FIELD, detail_key
from research_app.investigation_progress import STAGES, submitted_datetime
from research_app.evidence_groups import case_evidence, deduplicate_sources
from research_app.evidence_view import render_fields, render_source_title
from research_app.investigation_tasks import database_configured, list_case_tasks
from research_app.gold_fields import INCIDENT_COUNTY, INCIDENT_STATE
from research_app.jurisdiction import STATES, incident_year, location_state, state_code
from research_app.repository import ConflictError


@st.cache_data(ttl=15, max_entries=4, scope='session', show_spinner='Loading cases…')
def case_listing(actor, mine=False):
    return CaseStore(actor).list_cases(mine)


def _reset_library_page():
    st.session_state['case_library_page'] = 1


def open_case(case_id, tab='Investigations'):
    st.session_state.pop('case_investigation_form', None)
    st.session_state['case_to_open'] = case_id
    st.session_state['case_tab_to_open'] = tab
    st.session_state['nav_page'] = 'Cases'


def _start_investigation(case=None):
    st.session_state.pop('selected_investigation', None)
    st.session_state['investigation_case_id'] = case['id'] if case else None
    st.session_state['investigation_case_title'] = case['title'] if case else None
    st.session_state['search_target_case'] = None if case else '__new_case__'
    st.session_state['search_live_query'] = ''
    st.session_state['case_investigation_form'] = True
    st.session_state['nav_page'] = 'Cases'


def render(workspace, save):
    if st.session_state.get('case_investigation_form'):
        from research_app.search import render as render_investigation_form
        render_investigation_form(workspace, save)
        return
    if not database_configured():
        st.title('Cases')
        st.info('Connect shared case storage to view team investigations and save reviews.')
        return
    store = CaseStore(st.session_state['research_user'])
    try:
        _render(store)
    except ConflictError as exc:
        st.warning(str(exc))
    except ValueError as exc:
        st.error(str(exc))
    except Exception as issue_exc:
        capture_error(issue_exc, "cases.render")
        st.error('Cases are temporarily unavailable. Check shared storage, then reload.')


def _render(store):
    # A direct case route takes precedence over library filters.
    requested = st.session_state.pop('case_to_open', None)
    if requested:
        st.session_state['case_workspace_id'] = requested
        st.session_state['case_tabs_' + requested] = st.session_state.pop('case_tab_to_open', 'Investigations')
    selected = st.session_state.get('case_workspace_id')
    if selected:
        with st.spinner('Loading case…', show_time=True):
            case = store.get(selected)
        _detail(store, case)
    else:
        _library(store)


_STATUS_COLORS = {'Not Started': '#64748b', 'In Review': '#b45309', 'Completed': '#15803d'}
_ACTIVE_JOB_ICONS = {'running': '▶', 'queued': '◷'}


def _case_investigation_summary(case):
    parts = [str(case['investigations'])]
    for status, icon in _ACTIVE_JOB_ICONS.items():
        count = case.get(f'{status}_jobs', 0)
        if count:
            parts.append(f'{icon} {count} {status}')
    return ' · '.join(parts)


def _case_status(case):
    if case.get('current_published'):
        return 'Completed'
    if case.get('research_started') or any(field != 'case_id' for field in case['fields']):
        return 'In Review'
    return 'Not Started'


def _field_value(fields, name):
    field = fields.get(name)
    return field.get('value') if isinstance(field, dict) else field


def _library(store):
    heading, action = st.columns([4, 1], vertical_alignment='center')
    heading.title('Cases')
    action.button('New case', icon=':material/add:', on_click=_start_investigation, width='stretch')
    scope, search, status = st.columns([1, 3, 1])
    mine = scope.selectbox('Show', ['All team cases', 'My cases'],
                           on_change=_reset_library_page) == 'My cases'
    term = search.text_input('Search cases', placeholder='Name, location, year, or case ID',
                             on_change=_reset_library_page).strip().casefold()
    status_filter = status.selectbox('Case status', ['All statuses', *_STATUS_COLORS], key='case_status',
                                     on_change=_reset_library_page)
    st.button('Refresh cases', on_click=case_listing.clear)
    cases = case_listing(store.actor, mine)

    visible = []
    for case in cases:
        stage = _case_status(case)
        fields = case['fields']
        location = _field_value(fields, 'Incident Information_Location')
        state = state_code(_field_value(fields, INCIDENT_STATE)) or location_state(location) or case.get('lead_state')
        county_name = _field_value(fields, INCIDENT_COUNTY) or case.get('lead_county') or ''
        year = incident_year(_field_value(fields, 'Date Of Incident')) or case.get('lead_year')
        searchable = ' '.join(str(value) for value in (
            case['title'], location or '', state or '', STATES.get(state, ''), county_name,
            year or '', case['gold_key'], case['id'],
        )).casefold()
        if term in searchable and (status_filter == 'All statuses' or stage == status_filter):
            visible.append((case['id'], {'Case': case['title'], 'Location': location or '',
                                        'State': state or '', 'County': county_name, 'Year': year,
                                        'Status': stage, 'Investigations': _case_investigation_summary(case)}))

    counts = [f"{sum(row['Status'] == stage for _, row in visible)} {stage.lower()}"
              for stage in _STATUS_COLORS]
    st.caption(f"{len(visible)} {'case' if len(visible) == 1 else 'cases'} | " + ' | '.join(counts))
    if not visible:
        st.info('No matching cases.' if cases else 'No cases yet. Start a new case with its first investigation.')
        return

    page_size = 50
    pages = (len(visible) + page_size - 1) // page_size
    if st.session_state.get('case_library_page', 1) > pages:
        st.session_state['case_library_page'] = pages
    page = st.number_input('Page', 1, pages, step=1, key='case_library_page') if pages > 1 else 1
    visible = visible[(page - 1) * page_size:page * page_size]
    case_ids = tuple(case_id for case_id, _ in visible)
    table = pd.DataFrame([row for _, row in visible])
    table['Year'] = table['Year'].astype('Int64')
    if not table['Location'].any():
        table = table.drop(columns='Location')
    table['Case'] = table['Case'] + ' →'
    click_key = f'case_library_open_{case_ids}'

    def open_row():
        click = st.session_state.get(click_key)
        if click is not None and 0 <= click['row'] < len(case_ids):
            open_case(case_ids[click['row']])

    styled = table.style.map(lambda stage: f'color: {_STATUS_COLORS[stage]}', subset=['Status'])
    st.dataframe(
        styled, hide_index=True, width='stretch', height=min(420, 36 + 35 * len(visible)),
        column_config={'Case': st.column_config.ButtonColumn(
            'Case', alignment='left', type='tertiary', on_click=open_row, key=click_key)},
    )


def _back_to_library():
    st.session_state.pop('case_workspace_id', None)
    st.session_state.pop('case_investigation_form', None)
    st.session_state.pop('editing_case_title', None)


def _detail(store, case):
    st.button('← Cases', on_click=_back_to_library)
    if st.session_state.get('editing_case_title') == case['id']:
        title_key = f"case_title_{case['id']}_{case['title']}"
        with st.container(key='case_title_editor'):
            with st.form('rename_case_' + case['id'], border=False):
                st.text_input('Case title', value=case['title'], key=title_key, label_visibility='collapsed')
                with st.container(horizontal=True):
                    st.form_submit_button('Save title', type='primary', on_click=_save_case_title,
                                          args=(store, case['id'], case['title'], title_key))
                    st.form_submit_button('Cancel', on_click=st.session_state.pop,
                                          args=('editing_case_title', None))
    else:
        heading, edit = st.columns([5, 1], vertical_alignment='center')
        heading.title(case['title'])
        edit.button(':material/edit:', help='Edit case title', key='edit_case_title',
                    on_click=st.session_state.__setitem__, args=('editing_case_title', case['id']))
    st.caption(_case_status(case))
    with st.expander('Case details'):
        st.caption(f"Case {case['gold_key']} · Revision {case['revision']}")
    latest = case['publications'][0] if case['publications'] else None
    _case_tabs(store, case, latest)


def _save_case_title(store, case_id, expected_title, title_key):
    try:
        store.rename(case_id, expected_title, st.session_state[title_key])
    except (ConflictError, ValueError) as exc:
        st.session_state['workspace_error'] = str(exc)
    except Exception as exc:
        capture_error(exc, 'cases.rename')
        st.session_state['workspace_error'] = 'Could not save the case title. Try again.'
    else:
        case_listing.clear()
        st.session_state.pop('editing_case_title', None)
        st.session_state['workspace_notice'] = 'Case title saved.'


@st.fragment
def _case_tabs(store, case, latest):
    tabs = st.tabs(['Investigations', 'Review', 'Sources'], key='case_tabs_' + case['id'], on_change='rerun')
    if tabs[0].open:
        with tabs[0]:
            _investigations(case, active=True)
    review_key = 'case_review_visited_' + case['id']
    if tabs[1].open:
        st.session_state[review_key] = True
    # Keep a visited review form mounted so unsaved choices survive tab switches.
    if not (st.session_state.get(review_key) or tabs[2].open):
        return
    fields, sources = case_evidence(case['investigations'], case['fields'])
    fields.setdefault('case_id', {}).update(value=case['gold_key'], status='Case identifier')
    if st.session_state.get(review_key):
        with tabs[1]:
            if st.button('Refresh case', key='refresh_review_' + case['id']):
                st.rerun()
            _review(store, case, fields, sources, latest)
    if tabs[2].open:
        with tabs[2]:
            if st.button('Refresh case', key='refresh_sources_' + case['id']):
                st.rerun()
            _sources(sources, fields, _investigation_numbers(case['investigations']))


def _investigation_numbers(links):
    return {link['investigation_id']: link.get('investigation_number') or number
            for number, link in enumerate(links, 1)}


def _investigations(case, active):
    tasks = list_case_tasks(case['id'])
    key = 'case_investigation_' + case['id']
    selected = next((task for task in tasks if task['id'] == st.session_state.get(key)), None)
    polling = active and any(task['status'] in _ACTIVE_JOB_ICONS for task in ([selected] if selected else tasks))
    first_render = True

    @st.fragment(run_every='2s' if polling else None)
    def content():
        nonlocal first_render
        current_tasks = tasks if first_render else list_case_tasks(case['id'])
        first_render = False
        key = 'case_investigation_' + case['id']
        by_id = {task['id']: task for task in current_tasks}
        numbers = _investigation_numbers(case.get('investigations', []))
        for task in reversed(current_tasks):
            if task['id'] not in numbers:
                # A link can be created while the in-page investigation list is polling.
                numbers[task['id']] = task.get('investigation_number')
        selected = st.session_state.get(key)
        if selected not in by_id:
            st.session_state.pop(key, None)
            selected = None
        if not selected:
            _investigation_timeline(current_tasks, numbers, key)
            if polling != (active and any(task['status'] in _ACTIVE_JOB_ICONS for task in current_tasks)):
                st.rerun()
            return
        back, utilities = st.columns([2, 1], vertical_alignment='center')
        if back.button('← All investigations', type='tertiary', key='back_investigations_' + case['id']):
            st.session_state.pop(key, None)
            st.rerun()
        with utilities:
            with st.container(horizontal=True, horizontal_alignment='right'):
                with st.popover(':material/more_horiz:', help='Investigation actions'):
                    if st.button('Refresh investigation', icon=':material/refresh:', type='tertiary',
                                 key='refresh_investigation_' + case['id']):
                        st.rerun()
                    archive = st.button('Archive investigation', icon=':material/archive:', key='archive_investigation_' + case['id'],
                                        help='Hide this investigation for the team and exclude its evidence from Review. Saved data is retained.')
        if archive:
            try:
                CaseStore(st.session_state['research_user']).archive_investigation(case['id'], selected, case['revision'])
            except (ConflictError, ValueError) as exc:
                st.warning(str(exc))
                return
            except Exception as exc:
                capture_error(exc, 'cases.archive_investigation')
                st.error('Unable to archive this investigation. Refresh and try again.')
                return
            st.session_state['workspace_notice'] = 'Investigation archived and removed from case review.'
            case_listing.clear()
            st.session_state.pop(key, None)
            st.rerun()
        needs_polling = bool(active and by_id[selected]['status'] in ('queued', 'running'))
        if polling != needs_polling:
            st.rerun()
        if active:
            from research_app.investigation_detail import render_live
            saved_state = next((link.get('snapshot') for link in case.get('investigations', [])
                                if link['investigation_id'] == selected), None)
            render_live(by_id[selected], case_id=case['id'], investigation_number=numbers[selected],
                        saved_state=saved_state)
    content()


def _investigation_timeline(tasks, numbers, selection_key):
    st.subheader('Investigations')
    if not tasks:
        st.info('No investigations yet.')
        return

    current = [task for task in tasks if task['status'] in _ACTIVE_JOB_ICONS]
    past = [task for task in tasks if task['status'] not in _ACTIVE_JOB_ICONS]
    if current:
        st.markdown('**Active work**')
    last_day = None
    for task in current + past:
        status = task['status']
        local_time = submitted_datetime(task)
        if status not in _ACTIVE_JOB_ICONS:
            day = local_time.date() if local_time else 'Date unavailable'
            if day != last_day:
                st.markdown(f"**{day.strftime('%b %d, %Y') if local_time else day}**")
                last_day = day
        with st.container(key=f'investigation-timeline-{task["id"]}', gap='xxsmall'):
            title, action = st.columns([4, 1], vertical_alignment='center')
            number = numbers[task['id']]
            prefix = f'#{number} · ' if number is not None else ''
            title.markdown(f"**{prefix}{escape(task['query'])}**")
            status_label = status.replace('_', ' ').capitalize()
            if status in _ACTIVE_JOB_ICONS:
                status_label = f'{_ACTIVE_JOB_ICONS[status]} {status_label}'
            stage = STAGES.get(task.get('stage')) if status == 'running' else None
            title.caption(' · '.join(part for part in (
                status_label, stage,
                local_time.strftime('%I:%M %p %Z').lstrip('0') if local_time else '',
                task.get('submitted_by_email') or task.get('actor', '')) if part))
            if action.button('View details', icon=':material/arrow_forward:', icon_position='right',
                             key='open_investigation_' + task['id']):
                st.session_state[selection_key] = task['id']
                st.rerun()


@st.fragment
def _publication_status(store, case_id, state_key):
    current = st.session_state[state_key]
    if current['status'] in ('pending', 'publishing'):
        current = store.latest_publication(case_id) or current
        st.session_state[state_key] = current
    st.caption(f"Approved revision {current['revision']} · Dataset: {current['status']}")


def _review(store, case, fields, sources, latest):
    st.subheader('Review case evidence')
    st.caption('Compare findings across investigations. Choose conflicting values before approving this case for Dataset.')
    from research_app.coverage_view import case_coverage
    investigations, rows = case_coverage(case['investigations'])
    active_links = [link for link in case['investigations'] if not link.get('archived_at')]
    labels = {link['investigation_id']: (link['snapshot'].get('query') or f'Investigation {index}')
              for index, link in enumerate(active_links, 1)}
    coverage = {}
    for row in rows:
        if row['Explanation'] == 'No field coverage assessment has been saved.':
            continue
        row['Investigation label'] = labels[row['Investigation']]
        coverage.setdefault(row['Field'], []).append(row)
    if investigations:
        incomplete = sum(item['status'] != 'complete' for item in investigations)
        if incomplete:
            st.info(f'{incomplete} of {len(investigations)} investigations have incomplete or unrecorded research verification. You can still review saved evidence.')
        else:
            st.success('Research verification is complete for all investigations.')
        with st.expander('Research history'):
            for item in investigations:
                st.write(labels[item['investigation_id']] + ' · ' + item['status'].replace('_', ' ').capitalize())
                if item['reason']:
                    st.caption(item['reason'])
    if latest:
        state_key = f"case_publication_{case['id']}_{latest['revision']}"
        st.session_state[state_key] = latest
        _publication_status(store, case['id'], state_key)
    if not sources:
        st.info('No saved sources yet. Review becomes available when an investigation saves evidence.')
        return
    key = f"case_review_{case['id']}_{case['revision']}"
    with st.container(key='case_review_surface'):
        decisions = render_fields(fields, sources, mode='review', key=key, decisions=case['fields'], coverage=coverage)
        _additional_details(active_links, key)
        submitted = st.button('Approve & add to Dataset', type='primary', key=key + ':approve')
    if submitted:
        missing = [name for name, choice in decisions.items() if choice is None]
        if missing:
            st.warning('Choose or enter an answer for: ' + ', '.join(missing))
        else:
            revision = store.review_and_approve(case['id'], case['revision'], decisions)
            case_listing.clear()
            if latest and latest['revision'] == revision and latest['status'] == 'published':
                st.session_state['workspace_notice'] = 'Case review is already approved.'
            else:
                _queue_publication(case, revision, store.actor)
                st.session_state['workspace_notice'] = 'Case approved. Dataset update queued.'
            st.rerun()
    if latest and latest['revision'] == case['revision'] and latest['status'] in ('pending', 'failed'):
        st.caption('Approval saved. Dataset update ' + latest['status'] + '.')
        if st.button('Retry Dataset update', key='case_retry_' + case['id']):
            _queue_publication(case, latest['revision'], store.actor)
            st.session_state['workspace_notice'] = 'Dataset update queued.'
            st.rerun()
    with st.expander('Review history'):
        for event in case['history']:
            st.write(f"Revision {event['revision']} · {event['action']} · {event['actor']}")
            st.write(event['reason'])


def _additional_details(links, key):
    st.subheader('Additional Details')
    seen = set()
    for link in links:
        snapshot = link['snapshot']
        for claim in snapshot.get('extracted_claims', []):
            if claim.get('field') != ADDITIONAL_DETAIL_FIELD:
                continue
            source = snapshot.get('sources', {}).get(claim['source_id'])
            if not source or not claim.get('passage') or detail_key(claim) in seen:
                continue
            seen.add(detail_key(claim))
            with st.container(horizontal=True, vertical_alignment='center', gap='small'):
                st.html(f"<ul style='margin:0'><li>{escape(claim['value'])}</li></ul>", width='content')
                with st.popover('Source', key=f"{key}:detail:{link['investigation_id']}:{claim['claim_id']}"):
                    render_source_title(st, source.get('title') or source.get('url') or 'Saved source',
                                        source.get('url'))
                    st.text(claim['passage'])
    if not seen:
        st.caption('No additional details have been saved.')


def _sources(sources, fields, investigation_numbers):
    documents = deduplicate_sources(sources)
    st.subheader(f'{len(documents)} sources')
    if not documents:
        st.info('No sources have been saved for this case yet.')
    passages = {}
    for field in fields.values():
        for claim in field.get('claims', []):
            if claim.get('passage'):
                passages.setdefault(claim['source_id'], {})[claim['passage']] = None
    for document in documents:
        source, captures = document['source'], document['captures']
        with st.container(border=True):
            render_source_title(st, source.get('title') or source.get('url') or 'Saved source', source.get('url'))
            numbers = sorted({investigation_numbers[run] for source_id in captures
                              if (run := source_id.split(':', 1)[0]) in investigation_numbers})
            if numbers:
                label = 'Investigation' if len(numbers) == 1 else 'Investigations'
                st.caption(f"{label} {', '.join(f'#{number}' for number in numbers)}")
            with st.expander('Open source text'):
                excerpts = dict.fromkeys(passage for source_id in captures for passage in passages.get(source_id, {}))
                if not excerpts:
                    excerpts = dict.fromkeys(capture['snippet'] for capture in captures.values() if capture.get('snippet'))
                for excerpt in excerpts:
                    st.text(f'“{excerpt}”')
                if not excerpts:
                    st.caption('No saved excerpt is available.')


def _queue_publication(case, revision, actor):
    from research_app.investigation_tasks import enqueue_publication
    enqueue_publication(case['id'], revision, actor)
