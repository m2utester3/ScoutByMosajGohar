"""Jira integration for Scout: push generated test cases to Jira as issues, and pull Jira
tickets in as reference requirements. Uses the Jira Cloud REST API v3 directly (basic auth
with an API token) rather than a heavier SDK.

Connecting is self-serve: clicking "Jira Integration" in the sidebar prompts for the Jira site
URL, account email, API token, and project key right there on the page (see render_jira_page).
"""
import pandas as pd
import requests
import streamlit as st

import auth

API_TIMEOUT = 20


def _auth_headers(cfg):
    return {"Accept": "application/json", "Content-Type": "application/json"}


def _base(cfg):
    return (cfg.get("base_url") or "").rstrip("/")


def test_connection(cfg):
    """Confirms the site URL/email/API token are valid by calling /rest/api/3/myself.
    Returns (ok, message)."""
    try:
        resp = requests.get(
            f"{_base(cfg)}/rest/api/3/myself",
            auth=(cfg.get("email", ""), cfg.get("api_token", "")),
            headers=_auth_headers(cfg), timeout=API_TIMEOUT,
        )
        if resp.status_code != 200:
            return False, f"Jira connection failed ({resp.status_code}): {resp.text[:300]}"
        name = resp.json().get("displayName", cfg.get("email", ""))
        return True, f"Connected as {name}."
    except Exception as e:
        return False, str(e)


def push_test_case(cfg, summary, description, issue_type="Task"):
    """Creates one Jira issue for a single test case. Returns (ok, issue_key_or_error)."""
    payload = {
        "fields": {
            "project": {"key": cfg.get("project_key", "")},
            "summary": summary[:250],
            "description": {
                "type": "doc", "version": 1,
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": description or ""}]}],
            },
            "issuetype": {"name": issue_type},
        }
    }
    try:
        resp = requests.post(
            f"{_base(cfg)}/rest/api/3/issue",
            auth=(cfg.get("email", ""), cfg.get("api_token", "")),
            headers=_auth_headers(cfg), json=payload, timeout=API_TIMEOUT,
        )
        if resp.status_code not in (200, 201):
            return False, f"({resp.status_code}) {resp.text[:300]}"
        return True, resp.json().get("key", "")
    except Exception as e:
        return False, str(e)


def pull_issues(cfg, jql=None, max_results=50):
    """Fetches issues via JQL search. Returns (ok, list_of_dicts_or_error_message)."""
    jql = jql or f'project = "{cfg.get("project_key", "")}" ORDER BY created DESC'
    try:
        resp = requests.get(
            f"{_base(cfg)}/rest/api/3/search",
            auth=(cfg.get("email", ""), cfg.get("api_token", "")),
            headers=_auth_headers(cfg),
            params={"jql": jql, "maxResults": max_results, "fields": "summary,status,issuetype"},
            timeout=API_TIMEOUT,
        )
        if resp.status_code != 200:
            return False, f"({resp.status_code}) {resp.text[:300]}"
        issues = []
        for it in resp.json().get("issues", []):
            f = it.get("fields", {})
            issues.append({
                "key": it.get("key"), "summary": f.get("summary", ""),
                "status": (f.get("status") or {}).get("name", ""),
                "type": (f.get("issuetype") or {}).get("name", ""),
            })
        return True, issues
    except Exception as e:
        return False, str(e)


def _render_connection_form(cfg):
    st.info("Connect Scout to your Jira Cloud site to push generated test cases as issues, and "
            "pull existing tickets in as reference requirements.")
    with st.form("jira_config_form"):
        base_url = st.text_input("Jira site URL", value=cfg.get("base_url", ""),
                                  placeholder="https://your-domain.atlassian.net")
        email = st.text_input("Jira account email", value=cfg.get("email", ""))
        api_token = st.text_input(
            "API token", value=cfg.get("api_token", ""), type="password",
            help="Create one at id.atlassian.com/manage-profile/security/api-tokens",
        )
        project_key = st.text_input("Project key", value=cfg.get("project_key", ""),
                                     placeholder="e.g. SCOUT")
        saved = st.form_submit_button("Save connection", type="primary")
        if saved:
            auth.save_jira_config({
                "base_url": base_url.strip(), "email": email.strip(),
                "api_token": api_token.strip(), "project_key": project_key.strip(),
            })
            auth.log_event(st.session_state["auth_email"], "jira_config_saved",
                            st.session_state["auth_email"], "")
            st.success("Saved. Click Test connection below to verify.")
            st.rerun()


def render_jira_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F517 Jira Integration</div>', unsafe_allow_html=True)
    cfg = auth.get_jira_config()
    configured = auth.is_jira_configured()

    if not configured:
        _render_connection_form(cfg)
        return

    cc1, cc2 = st.columns([3, 1])
    with cc1:
        st.success(f"Connected to {cfg['base_url']} · project **{cfg['project_key']}**")
    with cc2:
        if st.button("Test connection"):
            ok, msg = test_connection(cfg)
            (st.success if ok else st.error)(msg)
    with st.expander("Edit connection"):
        _render_connection_form(cfg)

    st.divider()
    tab_push, tab_pull = st.tabs(["\U0001F4E4 Push test cases to Jira", "\U0001F4E5 Pull tickets from Jira"])

    with tab_push:
        rows = st.session_state.get("rows")
        if not rows:
            st.caption("Generate some test cases first (Generate Testcase in the sidebar) - they'll "
                       "show up here to push to Jira.")
        else:
            st.caption(f"{len(rows)} generated test case(s) available this session.")
            labels = [f"{r.get('id', i)} - {r.get('title', r.get('scenario', 'Test case'))}"
                      for i, r in enumerate(rows)]
            picked = st.multiselect("Test cases to push as Jira issues", range(len(rows)),
                                     format_func=lambda i: labels[i])
            issue_type = st.selectbox("Jira issue type", ["Task", "Bug", "Story"])
            if st.button("Push selected to Jira", type="primary", disabled=not picked):
                results = []
                for i in picked:
                    r = rows[i]
                    summary = r.get("title") or r.get("scenario") or f"Test case {i + 1}"
                    description = "\n".join(f"{k}: {v}" for k, v in r.items() if v)
                    ok, key_or_err = push_test_case(cfg, summary, description, issue_type)
                    results.append({"Test case": summary, "Result": key_or_err if ok else f"Failed: {key_or_err}"})
                st.dataframe(pd.DataFrame(results), width="stretch", hide_index=True)
                auth.log_event(st.session_state["auth_email"], "jira_pushed",
                                st.session_state["auth_email"], f"{len(picked)} test case(s)")

    with tab_pull:
        jql = st.text_input("JQL filter (optional)",
                             placeholder=f'project = "{cfg["project_key"]}" ORDER BY created DESC')
        if st.button("Fetch from Jira", type="primary"):
            ok, issues = pull_issues(cfg, jql.strip() or None)
            if not ok:
                st.error(issues)
            elif not issues:
                st.caption("No issues found.")
            else:
                st.session_state["jira_pulled_issues"] = issues
                auth.log_event(st.session_state["auth_email"], "jira_pulled",
                                st.session_state["auth_email"], f"{len(issues)} issue(s)")
        if st.session_state.get("jira_pulled_issues"):
            st.dataframe(pd.DataFrame(st.session_state["jira_pulled_issues"]), width="stretch", hide_index=True)
            st.caption("Copy the summaries you want into the \"paste additional context\" box on the "
                       "Generate Testcase page to ground test case generation in these tickets.")
