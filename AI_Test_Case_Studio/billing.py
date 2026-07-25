"""Billing module for Scout: AWS-style estimated AI usage cost breakdown plus a plan/seats view.
Split out of app.py; imported and called from app.py's nav router."""
import time
from datetime import datetime

import pandas as pd
import requests
import streamlit as st

import auth
import ui_theme


def fetch_anthropic_cost(admin_key, start_date, end_date):
    """Calls Anthropic's Admin API cost-report endpoint to get actual, provider-reported spend.
    Requires an organization **Admin API key** - a separate, elevated credential from the normal
    API key used for generation, created by an Org Owner/Admin in the Anthropic Console. Endpoint
    shape is per Anthropic's Admin API docs; if this errors, check docs.claude.com for any changes
    since admin/usage endpoints are less stable than the core Messages API. Returns
    (ok, total_usd_or_error_message)."""
    try:
        resp = requests.get(
            "https://api.anthropic.com/v1/organizations/cost_report",
            headers={"x-api-key": admin_key, "anthropic-version": "2023-06-01"},
            params={"starting_at": f"{start_date}T00:00:00Z", "ending_at": f"{end_date}T00:00:00Z"},
            timeout=20,
        )
        if resp.status_code != 200:
            return False, f"Anthropic Admin API error ({resp.status_code}): {resp.text[:300]}"
        data = resp.json()
        total = 0.0
        for bucket in data.get("data", []):
            for result in bucket.get("results", []):
                amt = result.get("amount")
                if amt is not None:
                    total += float(amt)
        return True, total
    except Exception as e:
        return False, str(e)


def fetch_openai_cost(admin_key, start_date, end_date):
    """Calls OpenAI's organization Costs API to get actual, provider-reported spend. Requires an
    **Admin API key** from the organization's settings (separate from a per-project API key).
    Endpoint shape is per OpenAI's Usage/Costs API docs; if this errors, check
    platform.openai.com/docs for any changes. Returns (ok, total_usd_or_error_message)."""
    try:
        start_ts = int(time.mktime(time.strptime(start_date, "%Y-%m-%d")))
        end_ts = int(time.mktime(time.strptime(end_date, "%Y-%m-%d"))) + 86400
        resp = requests.get(
            "https://api.openai.com/v1/organization/costs",
            headers={"Authorization": f"Bearer {admin_key}"},
            params={"start_time": start_ts, "end_time": end_ts, "bucket_width": "1d"},
            timeout=20,
        )
        if resp.status_code != 200:
            return False, f"OpenAI Admin API error ({resp.status_code}): {resp.text[:300]}"
        data = resp.json()
        total = 0.0
        for bucket in data.get("data", []):
            for result in bucket.get("results", []):
                amt = (result.get("amount") or {}).get("value")
                if amt is not None:
                    total += float(amt)
        return True, total
    except Exception as e:
        return False, str(e)


def render_billing_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F4B3 Billing</div>', unsafe_allow_html=True)
    st.caption("AI usage costs shown here are ESTIMATES based on aggregated public rate cards, not "
               "live provider invoices - verify against Anthropic/OpenAI's own billing dashboards before "
               "relying on these figures financially. Scout itself has no separate license fee in this "
               "self-hosted BYOK deployment.")

    month_prefix = datetime.now().strftime("%Y-%m")

    st.markdown("**Plan & seats**")
    all_users_b = auth.list_all_users()
    seats_used = sum(1 for u in all_users_b if u["status"] == "approved")
    p1, p2, p3, p4 = st.columns(4)
    p1.metric("Plan", auth.PLAN_NAME)
    p2.metric("Monthly plan cost", f"${auth.PLAN_MONTHLY_PRICE_USD:,.2f}")
    p3.metric("Seats used", f"{seats_used} / {auth.PLAN_SEAT_LIMIT}")
    p4.metric("Billing period", datetime.now().strftime("%B %Y"))
    if seats_used > auth.PLAN_SEAT_LIMIT:
        st.warning("Seats used exceeds the illustrative seat limit for this plan - contact your admin "
                   "about upgrading.")

    st.divider()
    st.markdown("**AI usage cost**")

    if st.session_state["auth_role"] == "admin":
        scope = st.radio("Scope", ["This month", "All time"], horizontal=True, key="billing_scope_admin")
        summary = auth.get_admin_billing_summary(month_prefix if scope == "This month" else None)
        m1, m2, m3 = st.columns(3)
        m1.metric("Estimated total spend", f"${summary['total_cost_usd']:,.4f}")
        m2.metric("AI calls", summary["call_count"])
        m3.metric("Users with usage", len(summary["by_user"]))

        if summary["by_user"]:
            st.markdown("**Cost by user**")
            df_bu = pd.DataFrame([
                {"User": email, "Calls": v["calls"], "Input tokens": v["input_tokens"],
                 "Output tokens": v["output_tokens"], "Est. cost ($)": round(v["cost_usd"], 4)}
                for email, v in sorted(summary["by_user"].items(), key=lambda kv: -kv[1]["cost_usd"])
            ])
            st.dataframe(df_bu, width="stretch", hide_index=True)
        if summary["by_model"]:
            st.markdown("**Cost by model**")
            df_bm = pd.DataFrame([
                {"Model": model, "Est. cost ($)": round(v["cost_usd"], 4)}
                for model, v in summary["by_model"].items()
            ]).set_index("Model")
            ui_theme.render_slim_bar_chart(df_bm, color="#4F46E5")
        if not summary["by_user"]:
            st.caption("No AI usage recorded yet for this scope.")
    else:
        scope = st.radio("Scope", ["This month", "All time"], horizontal=True, key="billing_scope_user")
        summary = auth.get_user_billing_summary(st.session_state["auth_email"],
                                                  month_prefix if scope == "This month" else None)
        m1, m2, m3 = st.columns(3)
        m1.metric("Your estimated spend", f"${summary['total_cost_usd']:,.4f}")
        m2.metric("AI calls", summary["call_count"])
        m3.metric("Total tokens", f"{summary['total_input_tokens'] + summary['total_output_tokens']:,}")

        if summary["by_model"]:
            st.markdown("**Your cost by model**")
            df_um = pd.DataFrame([
                {"Model": model, "Input tokens": v["input_tokens"], "Output tokens": v["output_tokens"],
                 "Est. cost ($)": round(v["cost_usd"], 4)}
                for model, v in summary["by_model"].items()
            ])
            st.dataframe(df_um, width="stretch", hide_index=True)
        else:
            st.caption("No AI usage recorded yet for this scope - generate some test cases, a "
                       "mind map, or a traceability matrix to see costs appear here.")

    with st.expander("Rate card used for these estimates"):
        df_rates = pd.DataFrame([
            {"Model": m, "Input $/1M tokens": r[0], "Output $/1M tokens": r[1]}
            for m, r in auth.MODEL_RATE_CARD.items()
        ])
        st.dataframe(df_rates, width="stretch", hide_index=True)
        st.caption("Approximate, aggregated figures as of mid-2026 - not pulled from a live pricing API.")

    if st.session_state["auth_role"] == "admin":
        st.divider()
        st.markdown("**Connect provider billing (optional)**")
        st.caption(
            "To show actual provider-reported spend instead of Scout's estimate above, paste an "
            "organization **Admin API key** here - this is a separate, elevated credential from the "
            "regular API key used for generation (Settings page), created by an Org Owner/Admin in "
            "the Anthropic Console or OpenAI's organization settings. Most individual BYOK users won't "
            "have one; this is for whoever manages the organization's AI provider account."
        )
        bcfg = auth.get_billing_provider_config()
        with st.form("billing_provider_form"):
            anthropic_admin_key = st.text_input("Anthropic Admin API key",
                                                 value=bcfg.get("anthropic_admin_key", ""), type="password")
            openai_admin_key = st.text_input("OpenAI Admin API key",
                                              value=bcfg.get("openai_admin_key", ""), type="password")
            if st.form_submit_button("Save"):
                auth.save_billing_provider_config({
                    "anthropic_admin_key": anthropic_admin_key.strip(),
                    "openai_admin_key": openai_admin_key.strip(),
                })
                st.success("Saved.")
                st.rerun()

        month_start = datetime.now().replace(day=1).strftime("%Y-%m-%d")
        today_str = datetime.now().strftime("%Y-%m-%d")
        fcol1, fcol2 = st.columns(2)
        with fcol1:
            if st.button("Fetch real spend from Anthropic", disabled=not bcfg.get("anthropic_admin_key")):
                ok, result = fetch_anthropic_cost(bcfg["anthropic_admin_key"], month_start, today_str)
                if ok:
                    st.success(f"Anthropic-reported spend this month: ${result:,.2f}")
                else:
                    st.error(result)
        with fcol2:
            if st.button("Fetch real spend from OpenAI", disabled=not bcfg.get("openai_admin_key")):
                ok, result = fetch_openai_cost(bcfg["openai_admin_key"], month_start, today_str)
                if ok:
                    st.success(f"OpenAI-reported spend this month: ${result:,.2f}")
                else:
                    st.error(result)
