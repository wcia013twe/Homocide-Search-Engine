"""Settings and usage for the researcher's investigations."""
from decimal import Decimal

import streamlit as st
from research_app.issue_reporting import capture_error

from research_app.investigation_tasks import database_configured
from research_app import usage_store

PAGE_SIZE = 50


@st.cache_data(ttl=30, max_entries=2, scope='session', show_spinner=False)
def _settings(actor):
    return usage_store.settings(actor)


@st.cache_data(ttl=30, max_entries=2, scope='session', show_spinner=False)
def _prices(actor):
    return usage_store.model_prices(actor)


@st.cache_data(ttl=30, max_entries=16, scope='session', show_spinner=False)
def _runs(actor, days, page):
    return usage_store.runs(actor, days, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)


def _reset_page():
    st.session_state['usage_page'] = 1


def _refresh():
    for read in (_settings, _prices, _runs):
        read.clear()


def cost_label(rows):
    known = sum((row['cost'] or 0) for row in rows)
    incomplete = any(row['calls'] == 0 or row['priced_calls'] < row['calls'] for row in rows)
    if not any(row['priced_calls'] for row in rows):
        return 'Unavailable'
    return f'${known:.4f}' + (' (partial)' if incomplete else '')



def model_cost_label(row, prices):
    if row.get('model_priced_calls'):
        return f"${row['model_recorded_cost']:.4f}" + (' (partial)' if row['model_priced_calls'] < row['model_calls'] else '')
    price = prices.get(row['model_endpoint'])
    if not price or not row['metered_calls']:
        return 'Unavailable'
    cost = (Decimal(row['input_tokens']) * price['input_price'] +
            Decimal(row['output_tokens']) * price['output_price']) / 1_000_000
    return f'${cost:.4f}' + (' (partial)' if row['metered_calls'] < row['model_calls'] else '')


def render(workspace: dict, save):
    st.title('Usage')
    if not database_configured():
        st.info('Live investigation usage is available when the shared database is connected.')
        return
    st.caption('Your investigations and estimated costs.')
    actor = st.session_state['research_user']
    try:
        st.button('Refresh usage', on_click=_refresh)
        config = _settings(actor)
        st.subheader('Settings')
        st.caption('These settings apply to your new investigations. Existing investigations keep their original settings.')
        with st.form('usage_settings'):
            provider = st.selectbox('Search provider', ['Exa', 'Brave'], index=['Exa', 'Brave'].index(config['search_provider']))
            endpoint = st.text_input('Model endpoint', value=config['model_endpoint'])
            if st.form_submit_button('Save settings'):
                if not endpoint.strip():
                    st.error('Enter a model endpoint.')
                else:
                    usage_store.save_settings(actor, provider, endpoint)
                    _settings.clear(actor)
                    config = _settings(actor)
                    st.success('Settings saved for new investigations.')
        st.subheader('Model prices')
        st.caption('Set prices per million tokens. New calls save the rates used at execution; older calls without saved prices use current rates for estimates.')
        prices = _prices(actor)
        price_endpoint = st.text_input('Endpoint for pricing', value=config['model_endpoint'])
        saved_price = prices.get(price_endpoint.strip(), {})
        with st.form('model_prices'):
            input_price = st.text_input('Input price per million tokens (USD)', value=str(saved_price.get('input_price', '')), key=f'input_price_{price_endpoint}')
            output_price = st.text_input('Output price per million tokens (USD)', value=str(saved_price.get('output_price', '')), key=f'output_price_{price_endpoint}')
            if st.form_submit_button('Save model prices'):
                try:
                    usage_store.save_model_price(actor, price_endpoint, input_price, output_price)
                    _prices.clear(actor)
                    prices = _prices(actor)
                    st.success('Model prices saved.')
                except ValueError as exc:
                    st.error(str(exc))
        st.subheader('Investigations')
        days = st.selectbox('Period', [30, 7, 90, 365], format_func=lambda value: f'Last {value} days',
                            on_change=_reset_page)
        page = st.session_state.get('usage_page', 1)
        rows, summary = _runs(actor, days, page)
        pages = max(1, (summary['total'] + PAGE_SIZE - 1) // PAGE_SIZE)
        if page > pages:
            st.session_state['usage_page'] = pages
            rows, summary = _runs(actor, days, pages)
        if pages > 1:
            st.number_input('Page', 1, pages, step=1, key='usage_page')
        completed = summary['completed']
        estimate = 'Unavailable'
        if summary['exa_priced']:
            estimate = f"${summary['exa_cost']:.4f}" + (' (partial)' if summary['exa_partial'] else '')
        a, b, c = st.columns(3)
        a.metric('Exa search estimate', estimate)
        b.metric('Investigations', summary['total'])
        c.metric('Success rate', f"{summary['successes'] / completed:.0%}" if completed else 'Unavailable')
        st.caption('Success means reached review or finished. In-progress investigations are excluded. Exa costs are provider estimates and may be partial; older investigations may have no recorded costs.')
        if rows:
            st.dataframe([{'Started': row['created_at'], 'Investigation': row['query'], 'Status': row['status'].replace('_', ' ').title(),
                           'Provider': row['search_provider'] or 'Unavailable', 'Model endpoint': row['model_endpoint'] or 'Unavailable',
                           'Exa search estimate': cost_label([row]) if row['search_provider'] == 'Exa' else 'Unavailable',
                           'Model estimate': model_cost_label(row, prices)} for row in rows], hide_index=True, width='stretch')
        else:
            st.write('No investigations in this period.')
        st.caption('Model estimates use recorded tokens and saved call prices where available. Missing usage or prices makes estimates unavailable or partial. These are not invoice amounts.')
    except Exception as issue_exc:
        capture_error(issue_exc, "usage.render")
        st.error('Investigation usage is temporarily unavailable. Check the database setup and try again.')
