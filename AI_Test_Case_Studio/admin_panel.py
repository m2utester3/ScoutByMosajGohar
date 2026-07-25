"""Admin Panel module for Scout: approvals, user administration, entitlements, activity log,
and email settings. Split out of app.py so the admin-only surface area lives in one place -
imported and called from app.py's nav router, still the same single Streamlit process/session."""
import pandas as pd
import streamlit as st

import auth

# Fallback only - the real, admin-editable value lives in auth.get_email_config()["app_url"]
# (Admin Panel > Email settings > Application URL, or the SCOUT_APP_URL environment variable).
LOGIN_URL_PLACEHOLDER = auth.DEFAULT_APP_URL

# HTML (not plain text) specifically so the user's name can render in bold, per the welcome
# email's design brief: a bold name, a short "what Scout does for you" bullet list, and a
# clickable login link - none of which plain text can express.
APPROVED_EMAIL_HTML_TEMPLATE = """\
<html><body style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#1f2430;line-height:1.5;">
<p>Hi <b>{full_name}</b>,</p>
<p>Good news &mdash; your <b>Scout</b> account has been approved by {approved_by}, and you're all set to get started.</p>
<p><b>What Scout can do for you:</b></p>
<ul style="margin:0 0 1em 1.2em;padding:0;">
  <li>Generate structured test cases, mind maps, and traceability matrices straight from your BRDs/FRDs/TRDs, Figma exports, diagrams, or source code &mdash; powered by your own choice of AI provider (Anthropic, OpenAI, Gemini, or a custom endpoint)</li>
  <li>Run Automation, Performance, Chaos, API, and Light Security testing modules, all from one place</li>
  <li>Compare AI-generated test cases against your own human-written ones, with an AI-assisted gap analysis</li>
  <li>Track usage, billing estimates, and past project exports from your personal Dashboard and Reports</li>
  <li>Organize your work by Project, scoped to your organization, so your team's data always stays separate from every other organization's</li>
</ul>
<p><b>How to log in:</b></p>
<ol style="margin:0 0 1em 1.2em;padding:0;">
  <li>Open Scout: <a href="{login_url}">{login_url}</a></li>
  <li>Email: {email}</li>
  <li>Password: the one you chose when you registered</li>
</ol>
<p><b>Important:</b> please log in within {window_hours} hours of this email. If you don't log in during
that window, your account will need to be approved again before you can access Scout.</p>
<p>Questions or trouble logging in? Reply to your Scout administrator.</p>
<p>&mdash; The Scout Team</p>
</body></html>"""


USERS_PAGE_SIZE = 10


def filter_users(users, search_text):
    if not search_text or not search_text.strip():
        return users
    s = search_text.strip().lower()
    fields = ("full_name", "email", "company_name", "role", "status")
    return [u for u in users if any(s in (u.get(f) or "").lower() for f in fields)]


def paginated_user_picker(users, key_prefix, help_text=None):
    """Search box + selectbox restricted to manageable (non-Admin) users. Returns the picked
    user dict, or None if there's nothing to manage."""
    manageable = [u for u in users if not auth.is_admin_email(u["email"])]
    search = st.text_input("Search by name, email, or company", key=f"{key_prefix}_search",
                            placeholder="Search by name, email, or company",
                            label_visibility="collapsed", help=help_text)
    filtered = filter_users(manageable, search)
    if not filtered:
        st.caption("No matching users." if search.strip() else "No manageable users yet (only Admin accounts exist).")
        return None
    labels = [f"{u['full_name']} ({u['email']}) - {u['status']}" for u in filtered]
    idx = st.selectbox("Select a user", range(len(filtered)), format_func=lambda i: labels[i],
                        key=f"{key_prefix}_pick")
    return filtered[idx]


def render_admin_panel():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F6E1️ Admin Panel</div>', unsafe_allow_html=True)
    (tab_approvals, tab_users, tab_admin_ops, tab_entitlements, tab_reset_pw, tab_activity,
     tab_demos, tab_email) = st.tabs([
        "✅ Approvals", "\U0001F465 All Users", "\U0001F6E1️ User Administration",
        "\U0001F511 User Entitlements", "\U0001F513 Reset Password", "\U0001F4CB Activity Log",
        "\U0001F4C5 Demo Requests", "\U0001F4E7 Email settings",
    ])

    with tab_approvals:
        st.markdown('<div class="tcs-section">Pending registrations</div>', unsafe_allow_html=True)
        pending = auth.list_users_by_status("pending")
        if not pending:
            st.info("No pending registrations.")
        for u in pending:
            with st.container(border=True):
                st.write(f"**{u['full_name']}** — {u['email']}")
                st.caption(f"{u['company_name']} · {u['phone_country_code']} {u['phone_number']} · "
                           f"Registered {u['created_at']}")
                st.write(f"**Role / persona:** {u.get('role_title') or '(not specified)'}")
                st.write(f"**Purpose:** {u['purpose']}")
                with st.container(border=True):
                    st.markdown("**Feature access to grant** (also editable later under User Entitlements)")
                    feat_cols = st.columns(len(auth.FEATURE_DEFS))
                    selected_features = []
                    for (fkey, flabel), fcol in zip(auth.FEATURE_DEFS, feat_cols):
                        with fcol:
                            checked = st.checkbox(flabel, value=(fkey in auth.DEFAULT_APPROVAL_FEATURES),
                                                   key=f"feat_{fkey}_{u['id']}")
                            if checked:
                                selected_features.append(fkey)
                    if "api" in selected_features:
                        st.caption("Note: API Testing has no module in this version yet - granting it has "
                                   "no visible effect until that feature ships.")
                    grant_org_super = st.checkbox(
                        "Grant organization super-user access (sees & can access every Project "
                        f"created by anyone at @{auth.get_user_domain(u['email'])})",
                        key=f"org_super_{u['id']}",
                    )

                bc1, bc2 = st.columns(2)
                with bc1:
                    if st.button("Approve", key=f"approve_{u['id']}", type="primary"):
                        auth.set_user_status(u["email"], "approved", st.session_state["auth_email"],
                                              features=selected_features)
                        if grant_org_super:
                            auth.set_org_super(u["email"], True, st.session_state["auth_email"])
                        auth.log_event(st.session_state["auth_email"], "approved", u["email"],
                                        f"Features granted: {', '.join(selected_features) or '(none)'}"
                                        + (" · org super-user granted" if grant_org_super else ""))
                        login_url = auth.get_email_config().get("app_url") or LOGIN_URL_PLACEHOLDER
                        sent, err = auth.send_email(
                            u["email"], "You're approved — log in to Scout",
                            APPROVED_EMAIL_HTML_TEMPLATE.format(
                                full_name=u["full_name"], approved_by=st.session_state["auth_email"],
                                email=u["email"], login_url=login_url,
                                window_hours=auth.LOGIN_WINDOW_HOURS,
                            ),
                            is_html=True,
                        )
                        st.success(f"Approved {u['email']}." + ("" if sent else f" (email not sent: {err})"))
                        st.rerun()
                with bc2:
                    if st.button("Reject", key=f"reject_{u['id']}"):
                        auth.set_user_status(u["email"], "rejected", st.session_state["auth_email"])
                        auth.log_event(st.session_state["auth_email"], "rejected", u["email"], "")
                        sent, err = auth.send_email(
                            u["email"], "Your Scout registration was not approved",
                            f"Hi {u['full_name']},\n\nYour registration for Scout was not approved. "
                            "Contact your admin for details.\n\n- Scout Admin",
                        )
                        st.warning(f"Rejected {u['email']}." + ("" if sent else f" (email not sent: {err})"))
                        st.rerun()

    with tab_users:
        st.markdown('<div class="tcs-section">All users</div>', unsafe_allow_html=True)
        all_users = auth.list_all_users()
        search = st.text_input("Search by name, email, company, role, or status", key="users_search",
                                placeholder="Search by name, email, company, role, or status",
                                label_visibility="collapsed")
        if st.session_state.get("_users_search_prev") != search:
            st.session_state["users_page"] = 1
            st.session_state["_users_search_prev"] = search
        filtered = filter_users(all_users, search)

        total = len(filtered)
        total_pages = max(1, (total + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE)
        st.session_state["users_page"] = min(st.session_state.get("users_page", 1), total_pages)

        pc1, pc2, pc3 = st.columns([1, 2, 1])
        with pc1:
            if st.button("← Previous", disabled=st.session_state["users_page"] <= 1, key="users_prev"):
                st.session_state["users_page"] -= 1
                st.rerun()
        with pc3:
            if st.button("Next →", disabled=st.session_state["users_page"] >= total_pages, key="users_next"):
                st.session_state["users_page"] += 1
                st.rerun()
        with pc2:
            st.markdown(f"<div style='text-align:center;padding-top:8px;'>Page "
                        f"{st.session_state['users_page']} of {total_pages} ({total} user(s))</div>",
                        unsafe_allow_html=True)

        start = (st.session_state["users_page"] - 1) * USERS_PAGE_SIZE
        page_rows = filtered[start:start + USERS_PAGE_SIZE]
        if page_rows:
            df_users = pd.DataFrame(page_rows)
            df_users["enabled_features"] = df_users["enabled_features"].fillna("").apply(
                lambda s: ", ".join(auth.FEATURE_LABELS.get(f, f) for f in s.split(",") if f) or "(role default)"
            )
            df_users = df_users[["email", "full_name", "company_name", "role", "status", "enabled_features",
                                  "created_at", "approved_at", "approved_by"]]
            st.dataframe(df_users, width="stretch", height=(min(len(df_users), USERS_PAGE_SIZE) * 35 + 40))
        else:
            st.caption("No matching users.")

    with tab_admin_ops:
        st.markdown('<div class="tcs-section">Accounts deactivated by failed logins</div>', unsafe_allow_html=True)
        st.caption(f"Any account is automatically deactivated after {auth.MAX_FAILED_ATTEMPTS} consecutive "
                   "failed login attempts, as brute-force protection. Reactivate here once you've confirmed "
                   "it's the real account owner.")
        locked_accounts = auth.list_deactivated_by_reason("failed_login_attempts")
        if not locked_accounts:
            st.caption("No accounts currently deactivated for this reason.")
        else:
            for u in locked_accounts:
                with st.container(border=True):
                    lc1, lc2 = st.columns([3, 1])
                    with lc1:
                        st.write(f"**{u['full_name']}** ({u['email']}) — {u['company_name']}")
                        st.caption(f"Deactivated at {u['approved_at']} after {u['failed_attempts']} "
                                   "failed attempts.")
                    with lc2:
                        if st.button("Reactivate", key=f"reactivate_lockout_{u['id']}", type="primary"):
                            auth.reactivate_user(u["email"], st.session_state["auth_email"])
                            auth.log_event(st.session_state["auth_email"], "reactivated", u["email"],
                                           "Reactivated after failed-login deactivation.")
                            st.success(f"Reactivated {u['email']}.")
                            st.rerun()

        st.markdown('<div class="tcs-section">User Administration</div>', unsafe_allow_html=True)
        st.caption("Deactivate (reversible) or permanently delete an account. Either action blocks login "
                   "immediately - even for an already-open session. Admin accounts can't be managed here. "
                   "Tick Select on one or more rows, then use an action button below the table.")
        all_users_ops = [u for u in auth.list_all_users() if not auth.is_admin_email(u["email"])]

        ops_search = st.text_input("Search by name, email, company, role, or status", key="admin_ops_search",
                                    placeholder="Search by name, email, company, role, or status",
                                    label_visibility="collapsed")
        if st.session_state.get("_admin_ops_search_prev") != ops_search:
            st.session_state["admin_ops_page"] = 1
            st.session_state["_admin_ops_search_prev"] = ops_search
        filtered_ops = filter_users(all_users_ops, ops_search)

        total_ops = len(filtered_ops)
        total_ops_pages = max(1, (total_ops + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE)
        st.session_state["admin_ops_page"] = min(st.session_state.get("admin_ops_page", 1), total_ops_pages)

        opc1, opc2, opc3 = st.columns([1, 2, 1])
        with opc1:
            if st.button("← Previous", disabled=st.session_state["admin_ops_page"] <= 1, key="admin_ops_prev"):
                st.session_state["admin_ops_page"] -= 1
                st.rerun()
        with opc3:
            if st.button("Next →", disabled=st.session_state["admin_ops_page"] >= total_ops_pages,
                         key="admin_ops_next"):
                st.session_state["admin_ops_page"] += 1
                st.rerun()
        with opc2:
            st.markdown(f"<div style='text-align:center;padding-top:8px;'>Page "
                        f"{st.session_state['admin_ops_page']} of {total_ops_pages} ({total_ops} user(s))</div>",
                        unsafe_allow_html=True)

        start_o = (st.session_state["admin_ops_page"] - 1) * USERS_PAGE_SIZE
        page_ops_users = filtered_ops[start_o:start_o + USERS_PAGE_SIZE]

        if not page_ops_users:
            st.caption("No matching users.")
        else:
            df_ops = pd.DataFrame([{
                "Select": False, "Email": u["email"], "Name": u["full_name"], "Company": u["company_name"],
                "Status": u["status"], "Created": u["created_at"], "Approved At": u["approved_at"] or "",
            } for u in page_ops_users])
            edited_ops = st.data_editor(
                df_ops,
                column_config={
                    "Select": st.column_config.CheckboxColumn("Select"),
                    "Email": st.column_config.TextColumn(disabled=True),
                    "Name": st.column_config.TextColumn(disabled=True),
                    "Company": st.column_config.TextColumn(disabled=True),
                    "Status": st.column_config.TextColumn(disabled=True),
                    "Created": st.column_config.TextColumn(disabled=True),
                    "Approved At": st.column_config.TextColumn(disabled=True),
                },
                hide_index=True, width="stretch",
                key=f"admin_ops_editor_page{st.session_state['admin_ops_page']}",
            )
            selected_emails = edited_ops.loc[edited_ops["Select"], "Email"].tolist()
            st.caption(f"{len(selected_emails)} user(s) selected." if selected_emails
                       else "Select one or more rows to enable the actions below.")

            ac1, ac2, ac3 = st.columns(3)
            with ac1:
                if st.button("Deactivate selected", key="bulk_deactivate", disabled=not selected_emails):
                    n = 0
                    for email in selected_emails:
                        u = auth.get_user_by_email(email)
                        if u and u["status"] == "approved":
                            ok, msg = auth.deactivate_user(email, st.session_state["auth_email"])
                            if ok:
                                auth.log_event(st.session_state["auth_email"], "deactivated", email, "")
                                n += 1
                    st.success(f"Deactivated {n} account(s). They can no longer log in or continue any "
                               "active session.")
                    st.rerun()
            with ac2:
                if st.button("Reactivate selected", key="bulk_reactivate", disabled=not selected_emails):
                    n = 0
                    for email in selected_emails:
                        u = auth.get_user_by_email(email)
                        if u and u["status"] == "deactivated":
                            auth.reactivate_user(email, st.session_state["auth_email"])
                            auth.log_event(st.session_state["auth_email"], "reactivated", email, "")
                            n += 1
                    st.success(f"Reactivated {n} account(s).")
                    st.rerun()
            with ac3:
                confirm_bulk_delete = st.checkbox("Confirm permanent delete", key="admin_ops_confirm_delete")
                if st.button("Delete selected permanently", key="bulk_delete",
                             disabled=not selected_emails or not confirm_bulk_delete):
                    n = 0
                    for email in selected_emails:
                        u = auth.get_user_by_email(email)
                        if u:
                            ok, msg = auth.delete_user(email)
                            if ok:
                                auth.log_event(st.session_state["auth_email"], "deleted", email,
                                               f"{u['full_name']} / {u['company_name']}")
                                n += 1
                    st.success(f"Deleted {n} account(s).")
                    st.rerun()

    with tab_entitlements:
        st.markdown('<div class="tcs-section">Pending access requests</div>', unsafe_allow_html=True)
        pending_requests = auth.list_feature_requests("pending")
        if not pending_requests:
            st.caption("No pending access requests.")
        for req in pending_requests:
            requester = auth.get_user_by_email(req["user_email"])
            label = auth.FEATURE_LABELS.get(req["feature_key"], req["feature_key"])
            with st.container(border=True):
                name = requester["full_name"] if requester else req["user_email"]
                st.write(f"**{name}** ({req['user_email']}) is requesting **{label}** access — {req['ts']}")
                rc1, rc2 = st.columns(2)
                with rc1:
                    if st.button("Approve request", key=f"approve_req_{req['id']}", type="primary"):
                        if requester:
                            current = auth.get_user_features(requester)
                            auth.set_user_features(req["user_email"], sorted(current | {req["feature_key"]}))
                        auth.set_feature_request_status(req["id"], "approved", st.session_state["auth_email"])
                        auth.log_event(st.session_state["auth_email"], "feature_request_approved",
                                       req["user_email"], req["feature_key"])
                        st.success(f"Granted {label} to {req['user_email']}.")
                        st.rerun()
                with rc2:
                    if st.button("Reject request", key=f"reject_req_{req['id']}"):
                        auth.set_feature_request_status(req["id"], "rejected", st.session_state["auth_email"])
                        auth.log_event(st.session_state["auth_email"], "feature_request_rejected",
                                       req["user_email"], req["feature_key"])
                        st.warning(f"Rejected {label} request from {req['user_email']}.")
                        st.rerun()

        st.markdown('<div class="tcs-section">User Entitlements</div>', unsafe_allow_html=True)
        st.caption("Add or remove feature access for any existing user at any time - an ongoing "
                   "operational/administrative control, independent of the approval step. One row "
                   "per user, one checkbox column per feature; edit any cell, then Update features.")
        all_users_ent = [u for u in auth.list_all_users() if not auth.is_admin_email(u["email"])]

        ent_search = st.text_input("Search by name, email, company, or status", key="entitlements_search",
                                    placeholder="Search by name, email, company, or status",
                                    label_visibility="collapsed")
        if st.session_state.get("_ent_search_prev") != ent_search:
            st.session_state["entitlements_page"] = 1
            st.session_state["_ent_search_prev"] = ent_search
        filtered_ent = filter_users(all_users_ent, ent_search)

        total_ent = len(filtered_ent)
        total_ent_pages = max(1, (total_ent + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE)
        st.session_state["entitlements_page"] = min(st.session_state.get("entitlements_page", 1), total_ent_pages)

        epc1, epc2, epc3 = st.columns([1, 2, 1])
        with epc1:
            if st.button("← Previous", disabled=st.session_state["entitlements_page"] <= 1, key="ent_prev"):
                st.session_state["entitlements_page"] -= 1
                st.rerun()
        with epc3:
            if st.button("Next →", disabled=st.session_state["entitlements_page"] >= total_ent_pages, key="ent_next"):
                st.session_state["entitlements_page"] += 1
                st.rerun()
        with epc2:
            st.markdown(f"<div style='text-align:center;padding-top:8px;'>Page "
                        f"{st.session_state['entitlements_page']} of {total_ent_pages} ({total_ent} user(s))</div>",
                        unsafe_allow_html=True)

        start_e = (st.session_state["entitlements_page"] - 1) * USERS_PAGE_SIZE
        page_users = filtered_ent[start_e:start_e + USERS_PAGE_SIZE]

        if not page_users:
            st.caption("No matching users.")
        else:
            feature_labels = [flabel for _, flabel in auth.FEATURE_DEFS]
            ORG_SUPER_COL = "Org Super User"
            rows = []
            for u in page_users:
                current = auth.get_user_features(u)
                row = {"Email": u["email"], "Name": u["full_name"], "Company": u["company_name"],
                       "Status": u["status"]}
                for fkey, flabel in auth.FEATURE_DEFS:
                    row[flabel] = fkey in current
                row[ORG_SUPER_COL] = bool(u.get("is_org_super"))
                rows.append(row)
            df_ent = pd.DataFrame(rows)

            column_config = {
                "Email": st.column_config.TextColumn(disabled=True),
                "Name": st.column_config.TextColumn(disabled=True),
                "Company": st.column_config.TextColumn(disabled=True),
                "Status": st.column_config.TextColumn(disabled=True),
            }
            for flabel in feature_labels:
                column_config[flabel] = st.column_config.CheckboxColumn(flabel)
            column_config[ORG_SUPER_COL] = st.column_config.CheckboxColumn(
                ORG_SUPER_COL, help="Sees and can access every Project created by anyone in this "
                                    "user's organization (domain of their email) - not just their own.")

            edited = st.data_editor(
                df_ent, column_config=column_config, hide_index=True, width="stretch",
                key=f"entitlements_editor_page{st.session_state['entitlements_page']}",
            )
            if st.button("Update features", key="update_features_table", type="primary"):
                changed = 0
                for _, row in edited.iterrows():
                    new_feats = [fkey for fkey, flabel in auth.FEATURE_DEFS if row[flabel]]
                    existing_user = auth.get_user_by_email(row["Email"])
                    if existing_user and bool(existing_user.get("is_org_super")) != bool(row[ORG_SUPER_COL]):
                        auth.set_org_super(row["Email"], bool(row[ORG_SUPER_COL]), st.session_state["auth_email"])
                        changed += 1
                    if existing_user and auth.get_user_features(existing_user) != set(new_feats):
                        auth.set_user_features(row["Email"], new_feats)
                        auth.log_event(st.session_state["auth_email"], "features_updated", row["Email"],
                                        f"Features set to: {', '.join(new_feats) or '(none)'}")
                        changed += 1
                if changed:
                    st.success(f"Updated feature access for {changed} user(s). Takes effect on their "
                               "next refresh.")
                else:
                    st.info("No changes to apply.")
                st.rerun()

    with tab_reset_pw:
        st.markdown('<div class="tcs-section">Reset a user\'s password</div>', unsafe_allow_html=True)
        st.caption("For when a user is locked out of Forgot Password (e.g. they've already used "
                   f"their {auth.RESET_REQUESTS_PER_DAY} self-service reset requests for today, or "
                   "email isn't configured for them to receive a code) - this bypasses that "
                   "self-service flow entirely. Applies immediately: the previous password stops "
                   "working the instant you click Reset, everywhere, with no approval delay.")
        reset_user = paginated_user_picker(auth.list_all_users(), "reset_pw",
                                            help_text="Admin accounts aren't managed here.")
        if reset_user:
            with st.form("admin_reset_password_form"):
                new_pw = st.text_input("New password *", type="password", key="admin_reset_new_pw")
                confirm_pw = st.text_input("Confirm new password *", type="password", key="admin_reset_confirm_pw")
                submitted = st.form_submit_button("Reset password now", type="primary")
            if submitted:
                pw_errors = auth.password_policy_errors(new_pw)
                if pw_errors:
                    st.error("New password must include " + ", ".join(pw_errors) + ".")
                elif new_pw != confirm_pw:
                    st.error("Passwords do not match.")
                else:
                    auth.admin_reset_password(st.session_state["auth_email"], reset_user["email"], new_pw)
                    st.success(f"Password reset for {reset_user['email']}. They can log in "
                               "immediately with the new password - their previous password no "
                               "longer works.")

    with tab_activity:
        st.markdown('<div class="tcs-section">Activity log</div>', unsafe_allow_html=True)
        st.caption("Registrations, approvals/rejections, logins/logouts, lockouts, idle timeouts, and "
                   "expired approval windows - most recent first.")
        events = auth.list_audit_log()
        if events:
            df_events = pd.DataFrame(events)[["ts", "action", "actor_email", "target_email", "details"]]
            log_col, dl_col = st.columns([3, 1])
            with log_col:
                log_search = st.text_input(
                    "Search activity log", key="activity_log_search",
                    placeholder="Search by user, action, or details...", label_visibility="collapsed",
                )
            with dl_col:
                st.download_button("Export Report", df_events.to_csv(index=False).encode("utf-8"),
                                    file_name="scout_activity_log.csv", mime="text/csv", width="stretch")
            action_filter = st.multiselect("Filter by action", sorted(df_events["action"].unique()),
                                            default=sorted(df_events["action"].unique()))
            df_events = df_events[df_events["action"].isin(action_filter)]
            if log_search.strip():
                s = log_search.strip().lower()
                df_events = df_events[df_events.apply(
                    lambda r: s in str(r["actor_email"]).lower() or s in str(r["target_email"]).lower()
                              or s in str(r["action"]).lower() or s in str(r["details"]).lower(), axis=1)]
            st.dataframe(df_events, width="stretch", height=420)
        else:
            st.caption("No activity recorded yet.")

    with tab_demos:
        st.markdown('<div class="tcs-section">Demo / appointment requests</div>', unsafe_allow_html=True)
        st.caption("Submitted from the public login screen's \"Book an appointment\" link - no account "
                   "needed to submit one.")
        demos = auth.list_demo_requests()
        if not demos:
            st.caption("No demo requests yet.")
        else:
            df_demos = pd.DataFrame(demos)[["ts", "name", "company", "phone", "role_title", "interest",
                                             "preferred_date", "status"]]
            st.dataframe(df_demos, width="stretch", height=420)
            st.download_button("\U0001F4E5 Download demo requests (CSV)",
                                df_demos.to_csv(index=False).encode("utf-8"),
                                file_name="scout_demo_requests.csv", mime="text/csv")
            st.divider()
            st.markdown("**Update status**")
            demo_ids = [d["id"] for d in demos]
            labels = [f"#{d['id']} - {d['name']} ({d['company']}) - {d['preferred_date']}" for d in demos]
            picked_idx = st.selectbox("Request", range(len(demos)), format_func=lambda i: labels[i])
            new_status = st.selectbox("Status", ["new", "contacted", "scheduled", "completed", "declined"])
            if st.button("Update status", type="primary"):
                auth.set_demo_request_status(demo_ids[picked_idx], new_status)
                st.success("Updated.")
                st.rerun()

    with tab_email:
        st.markdown('<div class="tcs-section">Email settings (for approval notifications)</div>', unsafe_allow_html=True)
        cfg = auth.get_email_config()
        with st.form("email_settings_form"):
            smtp_host = st.text_input("SMTP host", value=cfg.get("smtp_host", ""),
                                       placeholder="e.g. smtp.gmail.com or smtp.office365.com")
            smtp_port = st.number_input("SMTP port", value=int(cfg.get("smtp_port", 587)), step=1)
            smtp_user = st.text_input("SMTP username", value=cfg.get("smtp_user", ""))
            smtp_password = st.text_input("SMTP password / app password", type="password",
                                           value=cfg.get("smtp_password", ""))
            from_email = st.text_input("From email address", value=cfg.get("from_email", ""))
            use_tls = st.checkbox("Use STARTTLS", value=cfg.get("use_tls", True))
            app_url = st.text_input(
                "Application URL", value=cfg.get("app_url", auth.DEFAULT_APP_URL),
                help="Embedded as the \"Open Scout\" login link in the approval welcome email. "
                     "Update this to wherever your team actually reaches Scout (e.g. "
                     "http://localhost:8501 for a local run, or your real deployed domain) - "
                     "the built-in default is a placeholder and won't work for your users.",
            )
            submitted = st.form_submit_button("Save email settings")
        if submitted:
            auth.save_email_config({"smtp_host": smtp_host, "smtp_port": int(smtp_port), "smtp_user": smtp_user,
                                     "smtp_password": smtp_password, "from_email": from_email, "use_tls": use_tls,
                                     "app_url": app_url.strip() or auth.DEFAULT_APP_URL})
            st.success("Email settings saved.")
        st.caption("Stored locally in `~/.scout/email_config.json`, outside the shared project folder. For "
                   "Gmail/Google Workspace, use an App Password (not your normal password) with host "
                   "smtp.gmail.com, port 587.")

