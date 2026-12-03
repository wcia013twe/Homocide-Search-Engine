"""Small presentation layer; retain native Streamlit controls and semantics."""
import streamlit as st


def apply_theme():
    st.markdown('''<style>
    .stApp { color: #202c35; }
    .block-container { max-width: 1480px; padding-top: 2.5rem; padding-bottom: 3rem; }
    [data-testid="stSidebar"] { border-right: 1px solid #e3e8eb; }
    [data-testid="stSidebar"] .block-container { padding-top: 1.5rem; }
    .st-key-nav_page [data-testid="stRadioGroup"] { align-items: stretch; gap: 0.2rem; }
    .st-key-nav_page [data-testid="stRadioOption"] {
      box-sizing: border-box;
      width: 100%;
      margin: 0;
      padding: 0.45rem 0.65rem;
      border-radius: 0.4rem;
      cursor: pointer;
    }
    .st-key-nav_page [data-testid="stRadioOption"] > div > div:first-child {
      display: none;
    }
    .st-key-nav_page [data-testid="stRadioOption"]:hover { background: #e3e8eb; }
    .st-key-nav_page [data-testid="stRadioOption"][data-selected] { background: #d2ebe5; }
    .st-key-nav_page [data-testid="stRadioOption"][data-selected] p {
      color: #143f39;
      font-weight: 650;
    }
    .st-key-nav_page [data-testid="stRadioOption"][data-focus-visible] {
      outline: 2px solid #16756b;
      outline-offset: 2px;
    }
    h1 { font-size: 2rem !important; font-weight: 650 !important; letter-spacing: -0.025em; }
    h2 { font-size: 1.35rem !important; font-weight: 620 !important; }
    h3 { font-size: 1.1rem !important; font-weight: 600 !important; }
    .st-key-case_title_editor input {
      font-size: clamp(1.25rem, 3vw, 2rem);
      font-weight: 650;
    }
    p, label { line-height: 1.55; }
    h1, h2, h3 { overflow-wrap: anywhere; }
    a { text-underline-offset: .2em; }
    :is([class*="st-key-back_investigations_"],
        [class*="st-key-refresh_investigation_"], [class*="st-key-continue_"],
        .st-key-open_lead_case) button {
      color: var(--st-primary-color, #16756b);
      text-decoration: underline;
      text-underline-offset: .2em;
    }
    [data-testid="stMarkdownContainer"] > p { max-width: 75ch; }
    [class*="st-key-review-sources-"] :is(p, a, pre) {
      font-size: 0.875rem;
      line-height: 1.35;
    }
    [class*="st-key-review-sources-"] [data-testid="stExpanderDetails"] [data-testid="stVerticalBlock"] {
      gap: 0.4rem;
    }
    [class*="st-key-review-sources-"] hr { margin: 0.25rem 0 0.85rem; }
    [data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p,
    [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p { color: #586671 !important; }
    [data-testid="stCaptionContainer"] { opacity: 1 !important; }
    input::placeholder, textarea::placeholder { color: #65717a !important; opacity: 1; }
    button, input, textarea { caret-color: #16756b; }
    button:focus-visible, a:focus-visible, input:focus-visible, textarea:focus-visible {
      outline: 2px solid #16756b !important; outline-offset: 3px;
    }
    ::selection { background: #d2ebe5; color: #143f39; }
    [data-testid="stMetricValue"] { font-size: 1.65rem; font-variant-numeric: tabular-nums; }
    [data-testid="stDataFrame"] { font-variant-numeric: tabular-nums; }
    [class*="st-key-investigation-timeline-"] {
      border-inline-start: 1px solid #d2ebe5;
      padding-inline-start: 0.8rem;
    }
    .st-key-case_review_surface [data-testid="stPopover"] > button {
      border: 1px solid #16756b; border-radius: 999px;
      background: #d2ebe5; color: #143f39;
    }
    .st-key-case_review_surface [data-testid="stPopover"] > button:hover {
      background: #ffffff; border-color: #16756b; color: #143f39;
    }
    [data-baseweb="tab-list"] { gap: 1.4rem; }
    [data-baseweb="tab"] { padding-left: 0; padding-right: 0; }
    @media (max-width: 640px) {
      .block-container { padding-left: 1rem; padding-right: 1rem; padding-top: 1rem; }
      h1 { font-size: 1.65rem !important; }
      [data-baseweb="tab-list"] { gap: 1rem; }
    }
    </style>''', unsafe_allow_html=True)
