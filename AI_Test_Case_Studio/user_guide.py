"""User Guide module for Scout: admin-uploaded, versioned documentation. Admins can upload a new
doc or a new version of an existing one (PDF, image, Word, or Excel); all users can view/download
the current version of each. Split out as its own file; imported and called from app.py's nav
router."""
import os
import shutil
from datetime import datetime

import streamlit as st

import auth

SEED_GUIDES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed_guides")
SEED_GUIDES = [
    ("Scout_Feature_Guide.pdf", "Scout Feature Guide", "Features"),
    ("Scout_Billing_Guide.pdf", "Billing Guide", "Billing"),
    ("Scout_API_Keys_Guide.pdf", "API Keys Guide", "Configuration"),
    ("Scout_Architecture_Guide.pdf", "Architecture & Technical Guide", "Technical"),
]


def seed_default_guides():
    """One-time bootstrap: if no guide docs have ever been registered, copy the bundled seed
    PDFs into ~/.scout/guide_docs and register them. A no-op on every run after the first."""
    if auth.list_guide_docs(current_only=False):
        return
    os.makedirs(auth.GUIDE_DOCS_DIR, exist_ok=True)
    for filename, title, category in SEED_GUIDES:
        src = os.path.join(SEED_GUIDES_DIR, filename)
        if not os.path.exists(src):
            continue
        dest = os.path.join(auth.GUIDE_DOCS_DIR, filename)
        try:
            shutil.copyfile(src, dest)
            auth.create_guide_doc(title, category, dest, "system")
        except Exception:
            pass


def render_user_guide_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F4D8 User Guide</div>', unsafe_allow_html=True)
    seed_default_guides()

    if st.session_state["auth_role"] == "admin":
        st.markdown("**Upload a new document (or a new version of an existing one)**")
        st.caption("Use the exact same title as an existing document to upload a new version of "
                   "it - the previous version is kept in its history, not deleted.")
        with st.form("guide_upload_form", clear_on_submit=True):
            title = st.text_input("Document title")
            category = st.selectbox("Category", ["Features", "Billing", "Configuration", "Technical", "Other"])
            uploaded = st.file_uploader("File (PDF, image, Word, or Excel)",
                                         type=["pdf", "png", "jpg", "jpeg", "docx", "xlsx"])
            submitted = st.form_submit_button("Upload", type="primary")
            if submitted:
                if not title.strip() or uploaded is None:
                    st.error("A title and a file are both required.")
                else:
                    os.makedirs(auth.GUIDE_DOCS_DIR, exist_ok=True)
                    safe_title = "".join(c if c.isalnum() or c in " _-" else "_" for c in title.strip())
                    ext = uploaded.name.rsplit(".", 1)[-1].lower()
                    dest_name = f"{safe_title}_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}"
                    dest_path = os.path.join(auth.GUIDE_DOCS_DIR, dest_name)
                    with open(dest_path, "wb") as f:
                        f.write(uploaded.getbuffer())
                    auth.create_guide_doc(title.strip(), category, dest_path,
                                           st.session_state["auth_email"])
                    auth.log_event(st.session_state["auth_email"], "guide_doc_uploaded",
                                    st.session_state["auth_email"], title.strip())
                    st.success(f"Uploaded '{title.strip()}'.")
                    st.rerun()
        st.divider()

    st.markdown("**Available guides**")
    docs = auth.list_guide_docs(current_only=True)
    if not docs:
        st.caption("No guides available yet.")
        return

    by_category = {}
    for d in docs:
        by_category.setdefault(d["category"] or "Other", []).append(d)

    for category, items in by_category.items():
        st.markdown(f"**{category}**")
        for d in items:
            with st.container(border=True):
                cc1, cc2, cc3 = st.columns([4, 1, 1])
                with cc1:
                    st.write(f"**{d['title']}** (v{d['version']})")
                    st.caption(f"Uploaded {d['uploaded_at']} by {d['uploaded_by']}")
                with cc2:
                    if os.path.exists(d["file_path"]):
                        with open(d["file_path"], "rb") as f:
                            st.download_button("\U0001F4E5 Download", f.read(),
                                                file_name=os.path.basename(d["file_path"]),
                                                key=f"dl_{d['id']}")
                    else:
                        st.caption("File missing")
                with cc3:
                    if st.session_state["auth_role"] == "admin":
                        versions = auth.list_guide_doc_versions(d["title"])
                        if len(versions) > 1:
                            with st.expander(f"History ({len(versions)})"):
                                for v in versions:
                                    st.caption(f"v{v['version']} - {v['uploaded_at']} by {v['uploaded_by']}")
