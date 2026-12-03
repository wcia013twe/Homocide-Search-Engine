"""Require an approved OpenID Connect account on the Render deployment."""
import streamlit as st


def researcher_identity():
    if not getattr(st.user, "is_logged_in", False):
        st.title("Homicide Research")
        st.button("Sign in with Google", on_click=st.login)
        st.stop()

    subject = st.user.get("sub")
    email = st.user.get("email")
    actor = st.secrets.get("researchers", {}).get(subject)
    if not actor or not email or st.user.get("email_verified") is not True:
        st.error("This account is not approved for the research workspace.")
        if subject and email and st.user.get("email_verified") is True:
            st.text(f"Account ID to share with the workspace administrator: {subject}")
        st.button("Sign out", on_click=st.logout)
        st.stop()

    st.sidebar.button("Sign out", on_click=st.logout)
    return actor, email
