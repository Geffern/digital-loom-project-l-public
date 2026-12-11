"""Local password portal. Passwords and session tokens never enter agent chat."""

from pathlib import Path

import psycopg
import streamlit as st

from mass_assistant.auth import (
    authenticate,
    complete_login,
    get_session_resident,
    logout_session,
)

st.set_page_config(page_title="Project L | Demo sign-in", page_icon="🔐")
image_path = Path(__file__).resolve().parent / "Pics" / "mass.png"
if image_path.exists():
    st.image(str(image_path), width=100)
st.title("Project L — RMV demonstration")
st.caption("Synthetic accounts and records. This is not a government sign-in service.")
st.subheader("Sign in")

# Changing a link in an existing browser tab must not retain another request's
# signed-in state. A completed capability cannot be replayed after logout.
request_token = st.query_params.get("request")
if st.session_state.get("request_token") != request_token:
    old_token = st.session_state.pop("session_token", None)
    if old_token:
        try:
            logout_session(old_token)
        except (psycopg.Error, ValueError):
            pass
    st.session_state.request_token = request_token

session_token = st.session_state.get("session_token")
resident_id = None
try:
    if session_token:
        resident_id = get_session_resident(session_token)
        if resident_id is None:
            st.session_state.pop("session_token", None)
            st.info("Your sign-in expired or was revoked. Sign in again.")

    if resident_id:
        st.success(f"Signed in to synthetic resident account {resident_id}.")
        if request_token:
            st.write("Return to your assistant chat and ask it to continue. This chat can now access your mock records.")
        else:
            st.write("To connect an assistant chat, open the sign-in link provided by that chat.")
        if st.button("Log out"):
            logout_session(session_token)
            st.session_state.pop("session_token", None)
            st.rerun()
    else:
        with st.form("user_info_form", clear_on_submit=True):
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in")
        if submitted:
            if not email or not password:
                st.warning("Please fill in both fields.")
            else:
                token = (
                    complete_login(request_token, email, password)
                    if request_token else authenticate(email, password)
                )
                if token:
                    st.session_state.session_token = token
                    st.rerun()
                else:
                    st.error("Sign-in failed. Check your email and password. If you opened a chat sign-in link, request a new link if it expired or was already used.")
except (psycopg.Error, ValueError):
    st.error("The sign-in database is unavailable. Ask the demo operator to check its setup.")
