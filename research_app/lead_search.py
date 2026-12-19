"""Search published victim leads and start shared case investigations."""
from uuid import uuid4

import pandas as pd
import pydeck as pdk
import streamlit as st

from research_app import investigation_tasks
from research_app.cases import case_listing, open_case
from research_app.hosted_session import scoped_session_id
from research_app.issue_reporting import capture_error
from research_app.jurisdiction import STATES, counties
from research_app.lead_geography import boundaries, map_view

ALL = "All counties"
STATUS_COLORS = {"Not Started": "#64748b", "In Review": "#b45309", "Completed": "#15803d"}
PAGE_SIZE = 50


# All signed-in researchers see the same lead queue.
@st.cache_data(ttl=300, max_entries=1, show_spinner=False)
def _available_scopes():
    with investigation_tasks.read_connection() as conn:
        return conn.execute("""
            SELECT state, year, array_agg(DISTINCT county ORDER BY county) AS counties
            FROM research_leads GROUP BY state, year ORDER BY state, year DESC
        """).fetchall()


@st.cache_data(ttl=30, max_entries=128, show_spinner=False)
def _lead_page(state, year, county, page, *, show_map=False):
    county_filter = "AND county = %s" if county != ALL else ""
    filters = (state, year, county) if county_filter else (state, year)
    # The map shows totals for the full state and year, even when the table is filtered by county.
    county_totals = """, (
        SELECT coalesce(jsonb_object_agg(county, total), '{}'::jsonb)
        FROM (SELECT county, count(*) AS total FROM research_leads
              WHERE state = %s AND year = %s GROUP BY county) counts
    ) AS county_counts""" if show_map else ""
    offset = (page - 1) * PAGE_SIZE
    parameters = (*filters, offset, state, year) if show_map else (*filters, offset)
    with investigation_tasks.read_connection() as conn:
        return conn.execute(f"""
            WITH matching AS (
                SELECT lead_id, victim_name, county, status, case_id,
                       CASE status WHEN 'Not Started' THEN 0 WHEN 'In Review' THEN 1 ELSE 2 END AS status_order
                FROM research_lead_queue WHERE state = %s AND year = %s {county_filter}
            ), stats AS (
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE status = 'Not Started') AS not_started,
                       count(*) FILTER (WHERE status = 'In Review') AS in_review,
                       count(*) FILTER (WHERE status = 'Completed') AS completed
                FROM matching
            ), ranked AS (
                SELECT lead_id AS "Lead", victim_name AS "Victim", county AS "County",
                       status AS "Status", case_id, status_order
                FROM matching ORDER BY status_order, lower(victim_name), lead_id
                LIMIT {PAGE_SIZE} OFFSET (
                    SELECT least(%s, greatest(total - 1, 0) / {PAGE_SIZE} * {PAGE_SIZE}) FROM stats
                )
            )
            SELECT stats.*,
                   (SELECT jsonb_agg(to_jsonb(ranked) - 'status_order'
                                    ORDER BY status_order, lower("Victim"), "Lead") FROM ranked) AS leads
                   {county_totals}
            FROM stats
        """, parameters).fetchone()


def _reset_page():
    st.session_state.lead_page = 1


def _county_name(feature):
    # Use the same county-equivalent labels as the publisher, including parishes and cities.
    record = counties().get(feature["id"])
    return record[1].removesuffix(" County") if record else feature["properties"]["NAME"]


@st.cache_data(max_entries=64, show_spinner=False)
def _county_names(state):
    return sorted({_county_name(feature) for feature in boundaries(state)})


def _select_county():
    selection = st.session_state.lead_map.selection.objects.get("counties", [])
    st.session_state.lead_county = selection[0]["properties"]["NAME"] if selection else ALL
    _reset_page()


@st.cache_data(max_entries=32, show_spinner=False)
def _map_deck(state, county, counts):
    features = []
    for feature in boundaries(state):
        name = _county_name(feature)
        count = counts.get(name, 0)
        color = ([220, 142, 49] if name == county else
                 [42, 133, 127] if count else [205, 214, 216])
        features.append({**feature, "properties": {**feature["properties"], "NAME": name, "count": count, "color": color}})
    layer = pdk.Layer("GeoJsonLayer", features, id="counties", pickable=True,
                      stroked=True, get_fill_color="properties.color",
                      get_line_color=[255, 255, 255], line_width_min_pixels=0.5)
    return pdk.Deck(layers=[layer], map_style=None,
                    initial_view_state=pdk.ViewState(**map_view(state)),
                    tooltip={"text": "{NAME} | {count} leads"})


def _submit_query(active, state, year, query_key):
    query = st.session_state[query_key].strip()
    if not query:
        st.session_state["lead_search_error"] = "Enter an investigation query."
        return
    actor = st.session_state["research_user"]
    task_id = str(uuid4())
    task = {"id": task_id, "key": scoped_session_id(task_id, actor), "actor": actor,
            "submitted_by_email": st.session_state.get("research_email", actor),
            "query": f"{active['Victim']} | {active['County']}, {state} | {year}\n{query}"}
    try:
        case_id = investigation_tasks.submit(task, lead_id=active["Lead"])
    except Exception as exc:
        capture_error(exc, "leads.submit")
        st.session_state["lead_search_error"] = "Unable to submit the investigation. Check the case library before retrying."
        return
    _lead_page.clear()
    case_listing.clear()
    st.session_state["case_investigation_" + case_id] = task_id
    open_case(case_id)


def render(workspace, save):
    st.title("Search")
    if not investigation_tasks.database_configured():
        st.info("Connect shared case storage to view published leads.")
        return
    scopes = _available_scopes()
    if not scopes:
        st.info("No leads have been published.")
        return
    state_col, county_col, year_col = st.columns([1, 1.4, 1])
    states = sorted({row["state"] for row in scopes}, key=lambda code: STATES.get(code, code))
    state = state_col.selectbox("State", states, format_func=lambda code: STATES.get(code, code),
                                key="lead_state", on_change=_reset_page)
    years = [row["year"] for row in scopes if row["state"] == state]
    year = year_col.selectbox("Year", years, key="lead_year", on_change=_reset_page)
    published_counties = next(row["counties"] for row in scopes if row["state"] == state and row["year"] == year)
    names = sorted(set(_county_names(state)).union(published_counties))
    county = county_col.selectbox("County", [ALL, *names], key="lead_county", on_change=_reset_page)

    page = st.session_state.get("lead_page", 1)
    results = _lead_page(state, year, county, page, show_map=st.session_state.get("lead_show_map", False))
    pages = max(1, (results["total"] + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > pages:
        st.session_state.lead_page = pages
    st.caption(f'{results["total"]} leads | {results["not_started"]} not started | '
               f'{results["in_review"]} in review | {results["completed"]} completed')

    show_map = st.toggle("Show county map", key="lead_show_map")
    if show_map:
        lead_col, map_col = st.columns([1.35, 1])
    else:
        lead_col = st.container()
    active = None
    with lead_col:
        st.markdown("**Leads**")
        if pages > 1:
            st.number_input("Page", 1, pages, step=1, key="lead_page")
        ranked = results["leads"]
        if ranked:
            table = pd.DataFrame(ranked, columns=["Victim", "Status", "County", "Lead"]).style.map(
                lambda status: f"color: {STATUS_COLORS[status]}", subset=["Status"]
            )
            ids = tuple(row["Lead"] for row in ranked)
            selected = st.dataframe(
                table, hide_index=True, width="stretch", height=240,
                column_config={"Lead": "Lead ID"},
                key=f"leads_{state}_{year}_{county}_{ids}", selection_mode="single-row", on_select="rerun",
            ).selection.rows
            if selected and 0 <= selected[0] < len(ranked):
                active = ranked[selected[0]]
        else:
            st.info("No matching leads.")

    if show_map:
        with map_col:
            st.pydeck_chart(_map_deck(state, county, results["county_counts"]), key="lead_map", on_select=_select_county,
                            selection_mode="single-object", height=275)

    name_col, query_col = st.columns([1, 2.5])
    if active and active["case_id"]:
        name_col.caption("Selected victim")
        name_col.button(active["Victim"], type="tertiary", icon=":material/arrow_forward:",
                        icon_position="right", help="Open linked case", key="open_lead_case",
                        on_click=open_case, args=(active["case_id"],))
    else:
        name_col.text_input("Selected victim", value=active["Victim"] if active else "",
                            placeholder="Select a row", disabled=True)
    with query_col:
        if not active:
            st.text_input("Search for evidence", placeholder="Select a lead above.", disabled=True)
            return
        query_key = "lead_query_text_" + active["Lead"]
        if error := st.session_state.pop("lead_search_error", None):
            st.error(error)
        with st.container(key="lead_query_bar"):
            st.html("""
                <style>
                .st-key-lead_query_bar [data-testid="stForm"] {
                    position: relative;
                }
                .st-key-lead_query_bar [data-testid="stForm"] [data-testid="stVerticalBlock"] {
                    gap: 0;
                }
                .st-key-lead_query_bar [data-testid="stTextInputRootElement"] {
                    box-sizing: border-box;
                    min-height: 2.75rem;
                    padding-inline-end: 6rem;
                    border: 1px solid #8b98a3;
                    background: #fff;
                }
                .st-key-lead_query_bar [data-testid="stTextInputRootElement"]:focus-within {
                    border-color: #16756b;
                    box-shadow: 0 0 0 1px #16756b;
                }
                .st-key-lead_query_bar [data-testid="stWidgetInstructions"] { display: none; }
                .st-key-lead_query_bar .stElementContainer:has([data-testid="stFormSubmitButton"]),
                .st-key-lead_query_bar [data-testid="stFormSubmitButton"] {
                    display: contents;
                }
                .st-key-lead_query_bar [data-testid="stFormSubmitButton"] button {
                    position: absolute;
                    inset-inline-end: 5px;
                    bottom: 5px;
                    z-index: 1;
                    min-height: 0;
                    height: 2rem;
                    width: 5.5rem;
                    padding-inline: 0.65rem;
                }
                </style>
            """)
            with st.form("lead_query_" + active["Lead"], border=False, enter_to_submit=True):
                st.text_input("Search for evidence", key=query_key,
                              placeholder="Enter a name, location, or incident detail")
                st.form_submit_button(
                    "Search", type="primary", icon=":material/search:", icon_position="left",
                    help="Start an investigation for this lead", on_click=_submit_query,
                    args=(active, state, year, query_key),
                )
