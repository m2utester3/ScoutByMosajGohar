"""Report module for Scout: a persistent, per-account view of every project a user has personally
generated test cases/traceability matrix/mind map for. Backed by auth.py's project_history table
(populated each time someone exports a workbook from the main Generate Testcase flow), so this
survives logout/relogin - the same user/admin who created a project can always find it again here,
without needing to remember the exact output folder or project name. Split out of app.py; imported
and called from app.py's nav router. Deliberately does NOT `import app` (see ai_client.py's
docstring for why) - the small amount of path-display/version-log logic needed here is
self-contained instead of shared with app.py."""
import glob
import os

import pandas as pd
import streamlit as st

import auth


def prettify_path(path):
    """Same display logic as app.py's prettify_path (collapses the home directory down to its
    parent + '...' so a real username never shows up in this page) - kept as its own small copy
    here rather than imported, since importing anything from app.py would re-run its entire
    top-level script a second time (see ai_client.py's docstring)."""
    home = os.path.expanduser("~")
    if home and path.startswith(home):
        parent = os.path.dirname(home.rstrip("/\\")) or home
        return f"{parent}{os.sep}...{path[len(home):]}"
    return path


def _read_version_log(output_dir):
    log_file = os.path.join(output_dir, "version_log.csv")
    if not os.path.exists(log_file):
        return pd.DataFrame(columns=["Version", "Date", "Filename", "TestCaseCount"])
    try:
        return pd.read_csv(log_file)
    except Exception:
        return pd.DataFrame(columns=["Version", "Date", "Filename", "TestCaseCount"])


def _stage_project_for_generate_tc(output_dir, project_name, load_path=None):
    """Stages a project pick for the main Generate Testcase page to pick up on its next run (the
    same hand-off pattern app.py's own Step 1 "Your previous projects" list uses) - sets a couple
    of session_state keys and lets app.py's pre-widget staging block apply them, since writing
    straight into the output-folder/project-name widgets' own keys from here would be too late
    (they're created earlier in app.py's script than this page runs)."""
    st.session_state["_apply_project_pick"] = {
        "output_dir": os.path.dirname(output_dir), "project_name": project_name,
    }
    if load_path:
        st.session_state["_apply_project_load_path"] = load_path
    st.session_state["nav_choice"] = "generate_tc"
    st.rerun()


def render_reports_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F5C3️ Report</div>', unsafe_allow_html=True)
    st.caption("Every test case / traceability matrix / mind map export you've personally generated, "
               "in one place - this stays available after you log out and log back in, so you never "
               "have to remember the exact folder or project name you used before.")

    my_email = st.session_state.get("auth_email", "")
    projects = auth.list_user_projects(my_email)

    if not projects:
        st.info("Nothing generated yet. Once you export a workbook from **Generate Testcase**, it "
                 "will show up here.")
        return

    search = st.text_input("Search your projects", placeholder="Search by project name",
                            label_visibility="collapsed")
    if search.strip():
        projects = [p for p in projects if search.strip().lower() in p["project_name"].lower()]
        if not projects:
            st.caption("No projects match that search.")
            return

    for p in projects:
        output_dir = p["output_dir"]
        last_generated = (p.get("last_generated") or "").replace("T", " ")[:16]
        header = f"{p['project_name']} · latest {p['latest_version']} · last generated {last_generated}"
        with st.expander(header):
            st.caption(prettify_path(output_dir))

            if not os.path.isdir(output_dir):
                st.warning("This project's output folder no longer exists on disk (it may have been "
                           "moved, renamed, or deleted outside Scout) - only the history entry "
                           "remains.")
                continue

            version_log = _read_version_log(output_dir)
            if not version_log.empty:
                st.markdown("**Version history**")
                st.dataframe(version_log, width="stretch", hide_index=True)

            xlsx_files = sorted(glob.glob(os.path.join(output_dir, "TestCases_v*.xlsx")))
            mindmap_html = sorted(glob.glob(os.path.join(output_dir, "*_MindMap.html")))
            mindmap_mmd = sorted(glob.glob(os.path.join(output_dir, "*_MindMap.mmd")))
            tm_csv = sorted(glob.glob(os.path.join(output_dir, "*_TraceabilityMatrix.csv")))

            c1, c2 = st.columns([1, 1])
            with c1:
                if xlsx_files:
                    latest_xlsx = xlsx_files[-1]
                    if st.button("\U0001F4E4 Load latest into Generate Testcase",
                                 key=f"load_{output_dir}"):
                        _stage_project_for_generate_tc(output_dir, p["project_name"], latest_xlsx)
                else:
                    st.caption("No saved test case workbook found in this folder.")
            with c2:
                if xlsx_files:
                    with open(xlsx_files[-1], "rb") as fh:
                        st.download_button(
                            "\U0001F4E5 Download latest test cases (.xlsx)", fh,
                            file_name=os.path.basename(xlsx_files[-1]),
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            key=f"dl_xlsx_{output_dir}",
                        )

            if mindmap_html or tm_csv:
                st.markdown("**Other saved outputs**")
                dc1, dc2 = st.columns([1, 1])
                with dc1:
                    if mindmap_html:
                        with open(mindmap_html[-1], "rb") as fh:
                            st.download_button("\U0001F5FA️ Download mind map (.html)", fh,
                                                file_name=os.path.basename(mindmap_html[-1]),
                                                mime="text/html", key=f"dl_mm_html_{output_dir}")
                    if mindmap_mmd:
                        with open(mindmap_mmd[-1], "rb") as fh:
                            st.download_button("\U0001F5FA️ Download mind map (.mmd)", fh,
                                                file_name=os.path.basename(mindmap_mmd[-1]),
                                                mime="text/plain", key=f"dl_mm_mmd_{output_dir}")
                with dc2:
                    if tm_csv:
                        with open(tm_csv[-1], "rb") as fh:
                            st.download_button("\U0001F5C3️ Download traceability matrix (.csv)", fh,
                                                file_name=os.path.basename(tm_csv[-1]),
                                                mime="text/csv", key=f"dl_tm_{output_dir}")

            if xlsx_files and len(xlsx_files) > 1:
                with st.expander("All saved versions in this folder"):
                    for f in reversed(xlsx_files):
                        vc1, vc2 = st.columns([3, 1])
                        with vc1:
                            st.caption(os.path.basename(f))
                        with vc2:
                            with open(f, "rb") as fh:
                                st.download_button(
                                    "Download", fh, file_name=os.path.basename(f),
                                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    key=f"dl_ver_{f}",
                                )
