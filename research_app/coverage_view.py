"""Research coverage is distinct from the human's coding decisions."""
from research_app.gold_fields import GOLD_FIELDS, gold_field
from research_app.evidence_groups import case_evidence, group_field_sources


LABELS = {
    'supported': 'Supported', 'conflicting': 'Conflicting',
    'unresolved': 'Investigated but unresolved', 'blocked': 'Blocked',
    'not_investigated': 'Not yet investigated', 'unrecorded': 'Coverage not recorded',
}


def case_coverage(links):
    """Keep each investigation's coverage attribution, including missing records."""
    active = [link for link in links if not link.get('archived_at')]
    evidence, sources = case_evidence(active)
    conflicts = set()
    for name, field in evidence.items():
        groups = group_field_sources(field.get('claims', []), sources)
        subjects = [group['subject_id'] for group in groups]
        if len(subjects) != len(set(subjects)):
            conflicts.add(name)
    rows, investigations = [], []
    for link in active:
        state = link['snapshot']
        verification = state.get('research_verification', {})
        investigations.append({
            'investigation_id': link['investigation_id'],
            'status': verification.get('status', 'unrecorded'),
            'reason': verification.get('reason') or state.get('stop_reason', ''),
        })
    for name in GOLD_FIELDS:
        if name == 'case_id':
            continue
        for link in active:
            state = link['snapshot']
            entries = [(original, item) for original, item in state.get('field_coverage', {}).items()
                       if (gold_field(original) or original) == name]
            if not entries:
                status = 'not_investigated' if state.get('research_mode') == 'comprehensive' else 'unrecorded'
                entries = [(name, {'status': status, 'reason': 'No field coverage assessment has been saved.'})]
            for original, item in entries:
                rows.append({
                    'Field': name, 'Investigation': link['investigation_id'],
                    'Subject field': original,
                    'Research coverage': LABELS.get(item.get('status'), 'Coverage not recorded'),
                    'Case evidence': 'Competing values; review evidence below' if name in conflicts else '',
                    'Explanation': item.get('reason', ''),
                    'Research assessment': (state.get('research_assessments', {}).get(original) or {}).get('reason', ''),
                    'Searches attempted': '\n'.join(item.get('search_queries', [])),
                    'Evidence references': '\n'.join(link['investigation_id'] + ':' + source_id
                                                    for source_id in item.get('source_ids', [])),
                })
    return investigations, rows


def render_coverage(links):
    import streamlit as st

    investigations, rows = case_coverage(links)
    if not investigations:
        return
    complete = sum(item['status'] == 'complete' for item in investigations)
    if complete == len(investigations):
        st.success('Research verification complete for all included investigations.')
    else:
        st.warning('Research coverage is incomplete or not yet verified. Saved findings can still be reviewed.')
    st.caption('Research coverage describes the work performed. It does not replace your evidence status or approval decisions.')
    with st.expander('Field coverage across investigations', expanded=complete != len(investigations)):
        for item in investigations:
            label = {'complete': 'Verified complete', 'incomplete': 'Incomplete',
                     'needs_research': 'Further research needed', 'unrecorded': 'Verification not recorded'}.get(
                         item['status'], item['status'].replace('_', ' ').capitalize())
            st.write(item['investigation_id'] + ' · ' + label)
            if item['reason']:
                st.caption(item['reason'])
        st.dataframe(rows, hide_index=True, width='stretch')
        st.caption('Evidence references identify the investigation and saved source. Inspect supporting passages in the field evidence below or the Sources tab.')
