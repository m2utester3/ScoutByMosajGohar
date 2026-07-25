"""Survey module for Scout: an in-app feedback form.

Access model: Admins can view, edit (amend the question set), and download all responses.
Regular users can only fill in and submit the form - they never see the response list, the
question-management screen, or the download control.

Responses are always saved locally, and are also mirrored to a Google Sheet in Drive once an
admin connects one (see gdrive.py / auth.get_gdrive_config).
"""
import os
from datetime import datetime

import pandas as pd
import streamlit as st

import auth
import gdrive

SCREENSHOT_DIR = os.path.join(auth.DATA_DIR, "survey_screenshots")


def _render_admin_gdrive_panel():
    cfg = auth.get_gdrive_config()
    connected = auth.is_gdrive_configured()
    if connected:
        st.success("A Google Sheet is configured - new survey responses are mirrored to it automatically.")
    else:
        st.info("Not connected yet. Survey responses are still saved inside Scout either way.")

    with st.expander("How to connect a Google Sheet", expanded=not connected):
        st.markdown(
            "Scout runs locally with no public web address, so it can't do a live \"Sign in with "
            "Google\" popup. Instead, generate a refresh token once and paste it in below:\n\n"
            "1. Create (or reuse) an OAuth Client ID in Google Cloud Console (APIs & Services > "
            "Credentials), type **Desktop app**.\n"
            "2. Go to Google's [OAuth 2.0 Playground](https://developers.google.com/oauthplayground), "
            "click the gear icon, and enable **Use your own OAuth credentials** with your Client ID/Secret.\n"
            "3. In Step 1, authorize scope `https://www.googleapis.com/auth/spreadsheets`, then in "
            "Step 2 click **Exchange authorization code for tokens** and copy the **Refresh token**.\n"
            "4. Create (or open) the target Google Sheet and copy its **Spreadsheet ID** from the URL "
            "(the long string between `/d/` and `/edit`).\n"
            "5. Paste all four values below and click Save, then Test connection."
        )

    with st.form("gdrive_config_form"):
        client_id = st.text_input("OAuth Client ID", value=cfg.get("client_id", ""))
        client_secret = st.text_input("OAuth Client Secret", value=cfg.get("client_secret", ""), type="password")
        refresh_token = st.text_input("Refresh token", value=cfg.get("refresh_token", ""), type="password")
        spreadsheet_id = st.text_input("Spreadsheet ID", value=cfg.get("spreadsheet_id", ""))
        saved = st.form_submit_button("Save connection", type="primary")
        if saved:
            auth.save_gdrive_config({
                "client_id": client_id.strip(), "client_secret": client_secret.strip(),
                "refresh_token": refresh_token.strip(), "spreadsheet_id": spreadsheet_id.strip(),
            })
            auth.log_event(st.session_state["auth_email"], "gdrive_config_saved",
                            st.session_state["auth_email"], "")
            st.success("Saved. Click Test connection below to verify.")
            st.rerun()

    if st.button("Test connection", disabled=not connected):
        ok, msg = gdrive.test_connection(auth.get_gdrive_config())
        (st.success if ok else st.error)(msg)


def _render_manage_form_tab():
    st.caption("Amend the questions users are asked. Changes apply immediately to new submissions; "
               "past responses keep the answers they were given under the old question set.")
    cfg = auth.get_survey_config()

    intro_text = st.text_area("Intro text shown above the form", value=cfg.get("intro_text", ""), height=60)

    st.markdown("**Questions**")
    questions = cfg.get("questions", [])
    updated_questions = []
    removed_any = False
    for i, q in enumerate(questions):
        with st.container(border=True):
            qc1, qc2, qc3 = st.columns([5, 2, 1])
            with qc1:
                new_label = st.text_input("Question text", value=q["label"], key=f"qlabel_{i}")
            with qc2:
                new_required = st.checkbox("Required", value=q.get("required", True), key=f"qreq_{i}")
            with qc3:
                st.write("")
                remove = st.checkbox("Remove", key=f"qremove_{i}")
            st.caption(f"Type: {q['type']}" + (f" · Options: {', '.join(q.get('options', []))}"
                                                if q.get("options") else ""))
        if not remove:
            updated_questions.append({**q, "label": new_label, "required": new_required})
        else:
            removed_any = True

    with st.expander("Add a new question"):
        new_key = st.text_input("Internal key (short, no spaces)", key="new_q_key")
        new_label_add = st.text_input("Question text", key="new_q_label")
        new_type = st.selectbox("Type", ["text", "rating", "nps", "multiselect"], key="new_q_type")
        new_required_add = st.checkbox("Required", value=True, key="new_q_required")
        new_options = ""
        if new_type == "multiselect":
            new_options = st.text_input("Options (comma-separated)", key="new_q_options")
        if st.button("Add question"):
            if not new_key.strip() or not new_label_add.strip():
                st.error("Both a key and question text are required.")
            else:
                new_q = {"key": new_key.strip(), "label": new_label_add.strip(), "type": new_type,
                          "required": new_required_add}
                if new_options:
                    new_q["options"] = [o.strip() for o in new_options.split(",") if o.strip()]
                updated_questions.append(new_q)
                auth.save_survey_config({**cfg, "intro_text": intro_text, "questions": updated_questions})
                auth.log_event(st.session_state["auth_email"], "survey_config_updated",
                                st.session_state["auth_email"], f"added question {new_key}")
                st.success("Question added.")
                st.rerun()

    ac1, ac2 = st.columns(2)
    with ac1:
        allow_screenshot = st.checkbox("Allow screenshot upload", value=cfg.get("allow_screenshot", True))
    with ac2:
        allow_contact_optin = st.checkbox("Allow \"you may contact me\" opt-in",
                                           value=cfg.get("allow_contact_optin", True))

    if st.button("Save form changes", type="primary"):
        auth.save_survey_config({
            "intro_text": intro_text, "questions": updated_questions,
            "allow_screenshot": allow_screenshot, "allow_contact_optin": allow_contact_optin,
        })
        auth.log_event(st.session_state["auth_email"], "survey_config_updated",
                        st.session_state["auth_email"],
                        f"{len(updated_questions)} question(s)" + (" (1+ removed)" if removed_any else ""))
        st.success("Survey form updated.")
        st.rerun()

    if st.button("Reset to default question set"):
        auth.save_survey_config(auth.DEFAULT_SURVEY_CONFIG)
        st.success("Reset to the default question set.")
        st.rerun()


def _render_responses_tab():
    responses = auth.list_survey_responses()
    if not responses:
        st.caption("No survey responses yet.")
        return
    rows = []
    for r in responses:
        row = {
            "When": r["ts"], "User": r["user_email"], "Company": r["company_name"],
            "Satisfaction (1-5)": r["rating"], "NPS (0-10)": r["nps"],
            "Screenshot": "Yes" if r.get("screenshot_path") else "No",
            "Synced to Drive": "Yes" if r["synced_to_drive"] else "No",
        }
        for k, v in (r.get("answers") or {}).items():
            row[k] = ", ".join(v) if isinstance(v, list) else v
        rows.append(row)
    df = pd.DataFrame(rows)
    st.dataframe(df, width="stretch", hide_index=True)
    st.download_button("\U0001F4E5 Download responses (CSV)", df.to_csv(index=False).encode("utf-8"),
                        file_name="scout_survey_responses.csv", mime="text/csv")


def _render_user_form():
    cfg = auth.get_survey_config()
    st.caption(cfg.get("intro_text", ""))

    my_email = st.session_state["auth_email"]
    company = st.session_state.get("auth_company") or ""

    with st.form("survey_form", clear_on_submit=True):
        answers = {}
        rating_val, nps_val = None, None
        for q in cfg.get("questions", []):
            label = q["label"] + (" *" if q.get("required") else "")
            if q["type"] == "rating":
                answers[q["key"]] = st.slider(label, 1, 5, 4)
                rating_val = answers[q["key"]]
            elif q["type"] == "nps":
                answers[q["key"]] = st.slider(label, 0, 10, 8)
                nps_val = answers[q["key"]]
            elif q["type"] == "multiselect":
                answers[q["key"]] = st.multiselect(label, q.get("options", []))
            else:
                answers[q["key"]] = st.text_area(label, height=70)

        screenshot = None
        if cfg.get("allow_screenshot", True):
            screenshot = st.file_uploader("Attach a screenshot to illustrate your feedback (optional)",
                                           type=["png", "jpg", "jpeg"])
        contact_optin = False
        if cfg.get("allow_contact_optin", True):
            contact_optin = st.checkbox("You may contact me for follow-up about this feedback")

        submitted = st.form_submit_button("Submit feedback", type="primary")
        if submitted:
            missing = [q["label"] for q in cfg.get("questions", [])
                       if q.get("required") and not answers.get(q["key"])]
            if missing:
                st.error("Please answer all required questions: " + "; ".join(missing))
            else:
                answers["contact_optin"] = contact_optin
                screenshot_path = None
                if screenshot is not None:
                    os.makedirs(SCREENSHOT_DIR, exist_ok=True)
                    fname = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{my_email.replace('@', '_at_')}_{screenshot.name}"
                    screenshot_path = os.path.join(SCREENSHOT_DIR, fname)
                    with open(screenshot_path, "wb") as f:
                        f.write(screenshot.getbuffer())

                synced = False
                if auth.is_gdrive_configured():
                    row_values = [datetime.now().isoformat(timespec="seconds"), my_email, company,
                                  rating_val, nps_val] + [
                        (", ".join(v) if isinstance(v, list) else v) for v in answers.values()
                    ]
                    ok, err = gdrive.append_row(auth.get_gdrive_config(), row_values)
                    synced = ok
                    if not ok:
                        st.warning(f"Saved in Scout, but couldn't sync to Google Drive: {err}")

                auth.create_survey_response(my_email, company, rating_val, nps_val, answers,
                                             screenshot_path=screenshot_path, synced_to_drive=synced)
                auth.log_event(my_email, "survey_submitted", my_email,
                                f"rating={rating_val} nps={nps_val}")
                st.success("Thanks for the feedback!" + (" Synced to Google Drive." if synced else ""))


def render_survey_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F4DD Feedback Survey</div>', unsafe_allow_html=True)

    if st.session_state["auth_role"] == "admin":
        tab_form, tab_responses, tab_drive = st.tabs(
            ["\U0001F4DD Manage form", "\U0001F4CA Responses", "\U0001F517 Google Drive"]
        )
        with tab_form:
            _render_manage_form_tab()
        with tab_responses:
            _render_responses_tab()
        with tab_drive:
            _render_admin_gdrive_panel()
    else:
        _render_user_form()
