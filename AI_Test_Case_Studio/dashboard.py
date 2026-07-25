"""Dashboard module for Scout: admin-level registration/usage charts and per-user usage +
summary-report history. Split out of app.py; imported and called from app.py's nav router."""
import pandas as pd
import streamlit as st

import auth
import ui_theme

USAGE_EVENT_LABELS = {
    "upload_brd": "BRD uploads", "upload_frd": "FRD uploads", "upload_trd": "TRD uploads",
    "upload_figma": "Figma uploads", "upload_arch": "Architecture diagram uploads",
    "upload_seq": "Sequence diagram uploads", "upload_transcript": "Meeting/chat transcript uploads",
    "upload_code": "Source code uploads",
    "kg_generated": "Mind maps generated", "tm_generated": "Traceability matrices generated",
    "tc_generated": "Test case sets generated", "sec_scan_run": "Light security scans run",
}
UPLOAD_EVENT_KEYS = ["upload_brd", "upload_frd", "upload_trd", "upload_figma", "upload_arch",
                     "upload_seq", "upload_transcript", "upload_code"]

# One card per module Scout tracks usage for - (event_type in usage_log, card label, icon,
# icon background color, icon foreground color). "Core" modules (first 3) always show a card even
# at zero, so a brand-new account's dashboard isn't empty; every other module only gets a card once
# it's actually been used at least once, so the grid doesn't fill up with modules nobody touched.
MODULE_CARD_DEFS = [
    ("tc_generated", "Test Cases Generated", "\U0001F9EA", "#EEF2FF", "#4F46E5", True),
    ("kg_generated", "Mind Maps Generated", "\U0001F5FA", "#ECFDF5", "#059669", True),
    ("tm_generated", "Traceability Matrices", "\U0001F517", "#FEF3C7", "#D97706", True),
    ("hva_compared", "AI vs Human Comparisons", "\U0001F465", "#FCE7F3", "#DB2777", False),
    ("chaos_probe_run", "Chaos Experiments Run", "\U0001F300", "#E0E7FF", "#4338CA", False),
    ("automation_run", "Web Automation Runs", "\U0001F916", "#CFFAFE", "#0891B2", False),
    ("mobile_automation_run", "Mobile Automation Runs", "\U0001F4F1", "#CFFAFE", "#0891B2", False),
    ("perf_test_run", "Performance Tests Run", "⚡", "#FEF9C3", "#CA8A04", False),
    ("api_testing_run", "API Tests Run", "\U0001F50C", "#DBEAFE", "#2563EB", False),
    ("sec_scan_run", "Security Scans Run", "\U0001F6E1", "#FEE2E2", "#DC2626", False),
]


def _stat_card(label, value, subtitle, icon, icon_bg, icon_fg):
    return f"""<div class="scout-stat-card">
        <div class="scout-stat-card-top">
            <div class="scout-stat-card-label">{label}</div>
            <div class="scout-stat-card-icon" style="background:{icon_bg};color:{icon_fg};">{icon}</div>
        </div>
        <div class="scout-stat-card-value">{value}</div>
        <div class="scout-stat-card-sub">{subtitle}</div>
    </div>"""


def render_module_summary_cards(totals, recent):
    """totals/recent are {event_type: count} dicts (get_usage_counts()/get_usage_counts_recent()
    for a user, or the *_admin_usage_stats* equivalents org-wide for an Admin)."""
    st.markdown(
        """<style>
        .scout-stat-card {
            background:#FFFFFF; border:1px solid #E2E8F0; border-radius:14px; padding:1.1rem 1.25rem;
            box-shadow:0 1px 2px rgba(15,23,42,0.04);
        }
        .scout-stat-card-top { display:flex; align-items:flex-start; justify-content:space-between; }
        .scout-stat-card-label { color:#64748B; font-size:0.9rem; font-weight:500; }
        .scout-stat-card-icon {
            width:2.1rem; height:2.1rem; border-radius:10px; display:flex; align-items:center;
            justify-content:center; font-size:1.05rem; flex-shrink:0;
        }
        .scout-stat-card-value { color:#0F172A; font-size:1.9rem; font-weight:700; margin-top:0.5rem; }
        .scout-stat-card-sub { color:#16A34A; font-size:0.85rem; font-weight:500; margin-top:0.25rem; }
        </style>""",
        unsafe_allow_html=True,
    )
    cards = [d for d in MODULE_CARD_DEFS if d[5] or totals.get(d[0], 0) > 0]
    for row_start in range(0, len(cards), 4):
        row = cards[row_start:row_start + 4]
        cols = st.columns(4)
        for col, (event_key, label, icon, bg, fg, _always) in zip(cols, row):
            total = totals.get(event_key, 0)
            this_week = recent.get(event_key, 0)
            subtitle = f"+{this_week} this week" if this_week else "No activity this week"
            with col:
                st.markdown(_stat_card(label, total, subtitle, icon, bg, fg), unsafe_allow_html=True)


def render_dashboard():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F4CA Dashboard</div>', unsafe_allow_html=True)
    if st.session_state["auth_role"] == "admin":
        st.markdown("**Summary by module**")
        render_module_summary_cards(auth.get_admin_usage_stats()["usage_by_type"],
                                     auth.get_admin_usage_stats_recent())
        st.divider()
        stats = auth.get_admin_usage_stats()
        m1, m2, m3 = st.columns(3)
        m1.metric("Registered users", sum(stats["by_status"].values()))
        m2.metric("Pending approvals", stats["by_status"].get("pending", 0))
        m3.metric("Active (approved)", stats["by_status"].get("approved", 0))

        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Users by company**")
            if stats["by_company"]:
                ui_theme.render_slim_bar_chart(
                    pd.DataFrame(list(stats["by_company"].items()),
                                 columns=["Company", "Users"]).set_index("Company"),
                    color="#4F46E5")
            else:
                st.caption("No data yet.")
        with c2:
            st.markdown("**Users by persona / role**")
            if stats["by_persona"]:
                ui_theme.render_slim_bar_chart(
                    pd.DataFrame(list(stats["by_persona"].items()),
                                 columns=["Persona", "Users"]).set_index("Persona"),
                    color="#8B5CF6")
            else:
                st.caption("No data yet.")

        st.markdown("**Overall product usage**")
        if stats["usage_by_type"]:
            df_usage = pd.DataFrame(
                [(USAGE_EVENT_LABELS.get(k, k), v) for k, v in stats["usage_by_type"].items()],
                columns=["Event", "Count"],
            ).set_index("Event")
            ui_theme.render_slim_bar_chart(df_usage, color="#06B6D4")
        else:
            st.caption("No usage recorded yet.")
    else:
        counts = auth.get_usage_counts(st.session_state["auth_email"])
        counts_recent = auth.get_usage_counts_recent(st.session_state["auth_email"])
        st.markdown("**Summary by module**")
        render_module_summary_cards(counts, counts_recent)
        st.divider()

        st.markdown("**Uploads by document type**")
        upload_data = {USAGE_EVENT_LABELS[k]: counts.get(k, 0) for k in UPLOAD_EVENT_KEYS}
        if any(upload_data.values()):
            ui_theme.render_slim_bar_chart(
                pd.DataFrame(list(upload_data.items()), columns=["Type", "Count"]).set_index("Type"),
                color="#4F46E5")
        else:
            st.caption("No uploads yet.")
        st.caption("Tracks only these usage counts - never the content of what you uploaded or generated.")

    st.divider()
    st.markdown('<div class="tcs-section">Recent summary reports</div>', unsafe_allow_html=True)
    if st.session_state["auth_role"] == "admin":
        reports = auth.list_summary_reports(limit=25)
        st.caption("Most recent runs across all users. Each user also gets these emailed to their "
                   "registered address (if email is configured) and sees only their own on their Dashboard.")
    else:
        reports = auth.list_summary_reports(user_email=st.session_state["auth_email"], limit=25)
        st.caption("A copy of each of these is also emailed to your registered address, if your admin "
                   "has configured email delivery.")
    if not reports:
        st.caption("No summary reports yet - generate some test cases, a mind map, or a "
                   "traceability matrix to see a report appear here.")
    else:
        df_reports = pd.DataFrame([{
            **({"User": r["user_email"]} if st.session_state["auth_role"] == "admin" else {}),
            "Project": r["project_name"], "Test cases": r["tc_count"],
            "Mind map": "Yes" if r["kg_generated"] else "No",
            "Traceability matrix": "Yes" if r["tm_generated"] else "No",
            "Coverage %": round(r["coverage_pct"], 1), "When": r["ts"],
        } for r in reports])
        st.dataframe(df_reports, width="stretch", hide_index=True)

