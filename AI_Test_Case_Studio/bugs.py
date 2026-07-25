"""Bug reporting module for Scout: submission form for any user, plus tracking/resolution
tools for admins. Split out of app.py; imported and called from app.py's nav router."""
import streamlit as st

import auth

BUG_AREA_OPTIONS = ["Generate Testcase", "AI vs Human", "Mind Map", "Traceability Matrix",
                    "Light Security Scan", "API Testing", "Performance Testing", "Automation Testing",
                    "Chaos Testing", "Dashboard", "Bug Reporting", "Billing", "Settings",
                    "Admin Panel", "Login / Registration", "Other"]


def render_bug_report_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F41B Bug Reporting</div>', unsafe_allow_html=True)
    st.caption("Found something broken? Log it here. Admins can track status and resolution below.")

    with st.form("bug_report_form", clear_on_submit=True):
        title = st.text_input("Short summary *")
        fc1, fc2 = st.columns(2)
        with fc1:
            area = st.selectbox("Area affected", BUG_AREA_OPTIONS)
        with fc2:
            severity = st.selectbox("Severity", auth.BUG_SEVERITIES, index=1)
        description = st.text_area("What happened? Steps to reproduce, expected vs. actual, etc. *", height=140)
        submitted = st.form_submit_button("Submit bug report", type="primary")
        if submitted:
            if not title.strip() or not description.strip():
                st.error("Summary and description are both required.")
            else:
                auth.create_bug_report(
                    st.session_state["auth_email"], st.session_state.get("auth_full_name"),
                    st.session_state.get("auth_company"), title, description, severity, area,
                )
                auth.log_event(st.session_state["auth_email"], "bug_reported",
                                st.session_state["auth_email"], f"{severity} - {title}")
                st.success("Thanks — your bug report has been logged.")

    if st.session_state["auth_role"] == "admin":
        st.markdown('<div class="tcs-section">All bug reports</div>', unsafe_allow_html=True)
        reports = auth.list_bug_reports()
        if not reports:
            st.caption("No bug reports yet.")
        for r in reports:
            with st.container(border=True):
                st.write(f"**[{r['severity']}] {r['title']}** — {r['area'] or 'Unspecified'} · reported by "
                         f"{r['reporter_name'] or r['reporter_email']} ({r['reporter_email']}) · {r['ts']}")
                st.caption(r["description"])
                rc1, rc2 = st.columns([3, 1])
                with rc1:
                    new_status = st.selectbox("Status", auth.BUG_STATUSES,
                                               index=auth.BUG_STATUSES.index(r["status"]),
                                               key=f"bug_status_{r['id']}")
                    notes = st.text_input("Admin notes", value=r["admin_notes"] or "", key=f"bug_notes_{r['id']}")
                with rc2:
                    st.write("")
                    if st.button("Save", key=f"bug_save_{r['id']}", type="primary"):
                        auth.set_bug_report_status(r["id"], new_status, st.session_state["auth_email"], notes)
                        auth.log_event(st.session_state["auth_email"], "bug_status_updated",
                                        r["reporter_email"], f"#{r['id']} -> {new_status}")
                        st.success("Updated.")
                        st.rerun()
    else:
        st.markdown('<div class="tcs-section">Your bug reports</div>', unsafe_allow_html=True)
        my_reports = auth.list_bug_reports(reporter_email=st.session_state["auth_email"])
        if not my_reports:
            st.caption("You haven't reported any bugs yet.")
        for r in my_reports:
            with st.container(border=True):
                st.write(f"**[{r['severity']}] {r['title']}** — {r['area'] or 'Unspecified'} · {r['ts']}")
                st.write(f"Status: **{r['status'].replace('_', ' ').title()}**")
                if r["admin_notes"]:
                    st.caption(f"Admin notes: {r['admin_notes']}")
