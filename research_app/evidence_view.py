"""One compact field/value/source presentation for every evidence entry point."""
from datetime import date
from html import escape

import streamlit as st

from research_app.evidence_groups import group_field_sources
from research_app.gold_fields import GOLD_FIELDS, EXCERPT_REQUIRED_FIELDS


def render_fields(fields, sources, mode='live', key='evidence', compact=False, decisions=None, coverage=None):
    names = list(dict.fromkeys([*GOLD_FIELDS, *fields]))
    if decisions is not None:
        return _render_fields(names, fields, sources, mode, key, compact, decisions, coverage)
    populated = [name for name in names if fields.get(name)]
    missing = [name for name in names if name not in populated]
    if populated:
        _render_fields(populated, fields, sources, mode, key, compact)
    else:
        st.caption('No coded findings yet. Fields appear as evidence is reviewed.')
    if missing and not compact:
        with st.expander(f'Uncoded fields ({len(missing)})'):
            _render_fields(missing, fields, sources, mode, key, compact)


def _render_fields(names, fields, sources, mode, key, compact, decisions=None, coverage=None):
    choices = {}
    for name in names:
        field = fields.get(name, {})
        if not isinstance(field, dict):
            field = {'value': field}
        editable = decisions is not None and name in GOLD_FIELDS and name != 'case_id'
        inline_sources = editable or (mode == 'live' and compact)
        field_label = name.replace('_', ' · ')
        if inline_sources:
            st.markdown('**' + field_label + '**')
            if editable and name in EXCERPT_REQUIRED_FIELDS:
                st.caption('A quoted excerpt is required for a reported value.')
            right = st.container()
        else:
            left, right = st.columns([2, 3])
            left.markdown('**' + field_label + '**')
        with right:
            groups = group_field_sources(field.get('claims', []), sources, field.get('claim_ids', []))
            conflicting = _has_conflict(groups)
            decision_slot = st.container() if editable else None
            research = (coverage or {}).get(name, [])
            concerns = list(dict.fromkeys(row['Research coverage'] for row in research
                                         if row['Research coverage'] in ('Blocked', 'Investigated but unresolved', 'Not yet investigated')))
            if concerns:
                st.caption('Research: ' + ' · '.join(concerns))
            if not editable:
                st.write(field.get('value') if field.get('value') is not None else 'Not coded')
                if field.get('manual'):
                    st.caption('Entered by reviewer')
                if mode == 'live' or not compact or field.get('status') or field.get('value') is not None:
                    st.caption(('Conflicting' if conflicting else 'Supported' if groups else 'Missing or unclear')
                               if mode == 'live' else field.get('status') or 'Published')
            if field.get('reason'):
                st.caption(field['reason'])
            if conflicting:
                st.caption('Conflicting reported values retained')
            source_panel = (st.container(key=f'review-sources-{key}-{name}').expander(
                'Sources', expanded=conflicting) if inline_sources and (editable or groups or field.get('evidence'))
                else st.container())
            with source_panel:
                if editable and not groups:
                    st.caption('No supporting sources found.')
                for index, (group, group_label) in enumerate(zip(groups, _group_labels(groups))):
                    source_count = group['source_count']
                    source_summary = f"{source_count} distinct source{'s' if source_count != 1 else ''}"
                    if inline_sources:
                        if index:
                            st.divider()
                        st.markdown(f"**{group_label}**")
                    else:
                        st.write(group_label)
                        st.caption(source_summary)
                    for source in group['sources']:
                        metadata = source['source'] or {}
                        label = metadata.get('title') or metadata.get('url') or source['source_id']
                        source_button = ('Selected · ' if source['selected'] else '') + label
                        with (st.container(gap='xxsmall') if inline_sources else st.popover(
                                source_button, key=f"{key}:{name}:{index}:{source['document_id']}")):
                            source_info = excerpt_info = st
                            if inline_sources and any(claim.get('passage') for claim in source['claims']):
                                source_info, excerpt_info = st.columns([2, 3])
                            if inline_sources:
                                render_source_title(source_info, label, metadata.get('url'))
                                if not editable and source['selected']:
                                    source_info.caption('Selected in this investigation')
                            elif metadata.get('url'):
                                st.write(metadata['url'])
                            for claim in source['claims']:
                                capture = source['captures'].get(claim['source_id']) or {}
                                if not inline_sources:
                                    st.caption(capture.get('evidence_kind', 'Evidence capture'))
                                if claim.get('inferred'):
                                    excerpt_info.caption('Value inferred from source')
                                if claim.get('passage'):
                                    passage = claim['passage']
                                    excerpt_info.text(f'“{passage}”' if inline_sources else passage)
                                elif not inline_sources:
                                    st.text('Supporting passage unavailable')
                                if claim.get('normalized_value') and claim['normalized_value'] != claim['value']:
                                    excerpt_info.caption('Original reported value: ' + str(claim['value']))
                                locator = claim.get('locator')
                                if locator:
                                    excerpt_info.caption(f"Locator: {locator}")
                                if not inline_sources:
                                    st.caption('Claim: ' + claim['claim_id'])
                            if not source['source']:
                                st.caption('Source metadata unavailable; saved claim retained.')
                    if inline_sources:
                        st.caption(f"{source_count} supporting source{'s' if source_count != 1 else ''}")
                if not editable and not groups and field.get('evidence'):
                    st.caption('Checked sources')
                    for source_id in field['evidence']:
                        source = sources.get(source_id, {})
                        label = source.get('title') or source.get('url') or source_id
                        if inline_sources:
                            render_source_title(st, label, source.get('url'))
                        else:
                            with st.popover(label, key=f'{key}:{name}:checked:{source_id}'):
                                st.caption('Checked source · no selected supporting claim')
                                st.write(source.get('url', ''))
                                st.text(source.get('text') or source.get('snippet') or 'Saved capture is available in the document artifact.')
                if editable:
                    choices[name] = _review_choice(name, groups, decisions.get(name), key, decision_slot)
                elif research:
                    with st.expander('Research details'):
                        for row in research:
                            st.write(row['Investigation label'] + ' · ' + row['Research coverage'])
                            if row['Explanation']:
                                st.caption(row['Explanation'])
                            if row['Research assessment']:
                                st.caption(row['Research assessment'])
                            if row['Searches attempted']:
                                st.caption('Recorded searches: ' + row['Searches attempted'].replace('\n', ' · '))
        if not compact:
            st.divider()
    return choices


def render_source_title(container, label, url):
    if url and url.lower().startswith(('https://', 'http://')):
        container.html(
            f'<a style="color: var(--st-primary-color, #16756b); text-decoration: underline;" '
            f'href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f'{escape(label)}</a>'
        )
    else:
        container.write(label)


def _has_conflict(groups):
    from research_app.coding_review import _value_key
    subjects: dict[str, set[str]] = {}
    for group in groups:
        subjects.setdefault(group['subject_id'], set()).add(_value_key(group['value']))
    return any(len(values) > 1 for values in subjects.values())


def _group_labels(groups):
    distinguish_subjects = len({group['subject_id'] for group in groups}) > 1
    return [
        f"{group['value']} · {group['subject_id'].replace('_', ' ')}" if distinguish_subjects
        else str(group['value'])
        for group in groups
    ]


def _review_choice(name, groups, saved, key, decision_slot):
    from research_app.coding_review import _value_key
    options, labels = [], _group_labels(groups)
    for group in groups:
        claims = [claim for source in group['sources'] for claim in source['claims']]
        options.append({'value': group['value'], 'status': 'Reported',
                        'claim_ids': [claim['claim_id'] for claim in claims],
                        'source_ids': list(dict.fromkeys(claim['source_id'] for claim in claims))})
    if not groups:
        options.append({'value': None, 'status': 'Not Reported', 'claim_ids': [], 'source_ids': []})
        labels.append('Not Reported')
    options.append({'value': None, 'status': 'Unclear', 'claim_ids': [], 'source_ids': []})
    labels.append('Unclear')
    manual_index = None
    if name not in EXCERPT_REQUIRED_FIELDS:
        manual_index = len(options)
        labels.append('Enter a different answer')
    index = None
    if saved:
        if saved.get('manual'):
            index = manual_index
        else:
            matches = [i for i, option in enumerate(options) if option['status'] == saved['status']
                       and _value_key(option['value']) == _value_key(saved.get('value'))]
            selected_claims = set(saved.get('claim_ids', []))
            if len(matches) == 1:
                index = matches[0]
            else:
                index = next((i for i in matches if selected_claims.intersection(options[i]['claim_ids'])), None)
    elif len(groups) == 1:
        index = 0
    selected = decision_slot.radio(
        name.replace('_', ' · '), range(len(labels)), format_func=lambda i: labels[i],
        index=index, key=f'{key}:choice:{name}', horizontal=len(groups) <= 1,
        label_visibility='collapsed')
    if selected is None:
        return None
    if selected == manual_index:
        previous = saved['value'] if saved and saved.get('manual') else ''
        typed = _manual_answer(decision_slot, name, previous, f'{key}:typed:{name}')
        decision_slot.caption('Reviewer-entered')
        return {'value': typed, 'status': 'Reported', 'claim_ids': [], 'source_ids': [], 'manual': True} if typed else None
    choice = options[selected]
    # Reopening a review keeps the saved evidence selection as well as its value.
    if saved and index == selected:
        choice = {**choice, 'claim_ids': list(saved.get('claim_ids', [])),
                  'source_ids': list(saved.get('source_ids', saved.get('evidence', [])))}
    return choice


def _manual_answer(container, name, previous, key):
    label = 'Typed answer for ' + name.replace('_', ' · ')
    options = {'label_visibility': 'collapsed', 'key': key}
    if name in ('Date Of Incident', 'Date Of Death'):
        year = (int(previous) or None) if len(previous) == 4 and previous.isascii() and previous.isdecimal() else None
        try:
            parsed = date.fromisoformat(previous)
        except ValueError:
            parsed = None
        legacy = previous if not year and not parsed else ''
        if legacy:
            container.caption(f'Saved date: {legacy}')
        if container.checkbox('Year only', value=year is not None, key=f'{key}:year_only'):
            value = container.number_input('Year', min_value=1, max_value=9999, step=1,
                                           value=year or (parsed.year if parsed else None),
                                           key=f'{key}:year', placeholder='Enter year')
            return f'{value:04d}' if value is not None else legacy
        value = container.date_input(label, value=parsed, min_value=date.min, max_value=date.max,
                                     format='YYYY-MM-DD', **options)
        return value.isoformat() if value is not None else legacy
    if name in ('Victim Age', 'Offender Age'):
        age = int(previous) if previous.isdecimal() else None
        legacy = previous if age is None else ''
        if legacy:
            container.caption(f'Saved age: {legacy}')
        value = container.number_input(label, min_value=0, value=age, step=1, placeholder='Enter age', **options)
        return str(value) if value is not None else legacy
    return container.text_input(label, value=previous, placeholder='Enter your answer', **options).strip()
