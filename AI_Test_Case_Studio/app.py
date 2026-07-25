"""
Scout
-----
A local GUI (Streamlit) application that turns requirement documents, diagrams/Figma
exports, and source code (any language, including COBOL/mainframe/SAP text files) into
a knowledge graph, a requirement-level traceability matrix, and categorized, exportable
test cases - using either Anthropic or OpenAI (BYOK - bring your own key).

Run with:  streamlit run app.py
"""

import base64
import difflib
import glob
import io
import json
import os
import re
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import auth
import admin_panel
import api_testing
import architecture
import automation
import bg_jobs
import billing
from widget_persist import persist_widget, save_widget
import bugs
import chaos
import dashboard
import jira_integration
import pentest
import perf_testing
import releases
import reports
import survey
import ui_theme
import user_guide
import local_llm
from ai_client import call_model_text, extract_json_array, extract_json_object, to_openai_content

try:
    import docx  # python-docx
except ImportError:
    docx = None

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

# =====================================================================================
# CONSTANTS
# =====================================================================================
APP_TITLE = "Scout"
APP_VERSION = "5.13.0"
# Versioning policy (semantic-ish major.minor.patch): bump the RIGHTMOST (patch) number for
# small changes - UI/layout tweaks, copy edits, bug fixes. Bump the MIDDLE (minor) number for
# medium changes - a meaningfully reworked existing feature, a new setting/control (this release:
# every long-running action (test case generation, AI vs Human comparison, load tests, automation
# runs, chaos probes, security scans) now executes on a background thread instead of inline in the
# script run, so switching sidebar tabs mid-run no longer silently kills it - previously Streamlit
# tore down whatever was in progress the moment the user navigated elsewhere. Also bundles the
# earlier AI vs Human comparison rework (batching, multi-file upload, module-level analytics) and
# fixes for an overlapping-icon-text CSS
# regression, an Excel export table-name collision, a dataframe/Arrow display error, and a stray
# Streamlit auto-display bug). Bump the LEFTMOST (major) number whenever a brand-new module/feature
# is added to the product, and reset the numbers to its right back to 0. Update this constant by
# hand for each release.
CATEGORIES = [
    "Functional",
    "Positive / Happy Flow",
    "Negative",
    "Regression - Full Suite",
    "UI/UX",
    "Boundary Value",
    "Edge Scenario (Industry Practice)",
    "Regression - Quick Smoke Suite",
]
DOC_EXTS = {"docx"}
PDF_EXTS = {"pdf"}
SHEET_EXTS = {"xlsx", "xls", "csv"}
IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp"}
# Everything else (java, js, ts, py, cob, cbl, abap, jcl, sql, cs, go, rb, txt, md, ...)
# is treated as plain-text source code / notes.
MAX_CHARS_PER_FILE = 20000
FONT_NAME = "Arial"

PROVIDERS = ["Anthropic (Claude)", "OpenAI (GPT)", "Gemini (Google)", "Local LLM (Ollama)",
             "Other (OpenAI-compatible endpoint)"]
ANTHROPIC_MODELS = ["claude-sonnet-5", "claude-opus-4-8", "claude-haiku-4-5-20251001"]
OPENAI_MODELS = ["gpt-4o", "gpt-4o-mini", "gpt-4.1"]
GEMINI_MODELS = ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash"]
OTHER_MODELS = ["custom"]  # "Other" providers type their own model name (see render_byok_fields)


def default_model_for(provider):
    if provider.startswith("Anthropic"):
        return ANTHROPIC_MODELS[0]
    if provider.startswith("Gemini"):
        return GEMINI_MODELS[0]
    if provider.startswith("Local LLM"):
        return local_llm.DEFAULT_MODEL
    if provider.startswith("Other"):
        return ""
    return OPENAI_MODELS[0]

UPLOAD_CATEGORIES = [
    ("brd", "\U0001F4C4", "Business requirement doc", "Word / PDF / Excel / any format"),
    ("frd", "\U0001F4CB", "Functional requirement doc", "Word / PDF / Excel / any format"),
    ("trd", "\U0001F529", "Technical requirement doc", "Word / PDF / Excel / any format"),
    ("figma", "\U0001F3A8", "Figma", "Exported screens: PNG / JPG / SVG"),
    ("arch", "\U0001F4D0", "Architecture diagram", "PNG / JPG / SVG / PDF"),
    ("seq", "\U0001F500", "Sequence diagram", "PNG / JPG / SVG / PDF"),
    ("transcript", "\U0001F5E3️", "Meeting/chat transcript", "Word / PDF / Text / VTT / SRT - treated as a source of user requirements"),
    ("code", "\U0001F4BB", "Source code", "Java, Node/JS, Python, COBOL, SAP ABAP, etc."),
]
CATEGORY_LABELS = {
    "brd": "Business Requirement Doc", "frd": "Functional Requirement Doc",
    "trd": "Technical Requirement Doc", "figma": "Figma Export",
    "arch": "Architecture Diagram", "seq": "Sequence Diagram",
    "transcript": "Meeting/Chat Transcript (user requirement source)", "code": "Source Code",
}


# =====================================================================================
# FILE PARSERS
# =====================================================================================
def parse_docx_file(uploaded_file, category_label=None):
    tag = f"{category_label} - " if category_label else ""
    if docx is None:
        return f"[{uploaded_file.name}] python-docx not installed - cannot parse. Run: pip install python-docx"
    document = docx.Document(uploaded_file)
    parts = [f"=== {tag}FILE: {uploaded_file.name} (Word document) ==="]
    for p in document.paragraphs:
        if p.text.strip():
            parts.append(p.text.strip())
    for t_idx, table in enumerate(document.tables):
        parts.append(f"[Table {t_idx + 1}]")
        for row in table.rows:
            parts.append(" | ".join(c.text.strip().replace("\n", " ") for c in row.cells))
    text = "\n".join(parts)
    return text[:MAX_CHARS_PER_FILE]


def parse_pdf_file(uploaded_file, category_label=None):
    tag = f"{category_label} - " if category_label else ""
    if pdfplumber is None:
        return f"[{uploaded_file.name}] pdfplumber not installed - cannot parse. Run: pip install pdfplumber"
    parts = [f"=== {tag}FILE: {uploaded_file.name} (PDF) ==="]
    with pdfplumber.open(uploaded_file) as pdf:
        for i, page in enumerate(pdf.pages):
            page_text = page.extract_text() or ""
            if page_text.strip():
                parts.append(f"[Page {i + 1}]\n{page_text.strip()}")
            for table in page.extract_tables() or []:
                parts.append("[Table on page %d]" % (i + 1))
                for row in table:
                    parts.append(" | ".join((c or "").strip() for c in row))
    text = "\n".join(parts)
    return text[:MAX_CHARS_PER_FILE]


def parse_sheet_file(uploaded_file, ext, category_label=None):
    tag = f"{category_label} - " if category_label else ""
    parts = [f"=== {tag}FILE: {uploaded_file.name} (Spreadsheet) ==="]
    try:
        if ext == "csv":
            df = pd.read_csv(uploaded_file)
            parts.append(df.head(200).to_markdown(index=False))
        else:
            xls = pd.ExcelFile(uploaded_file)
            for sheet_name in xls.sheet_names:
                df = xls.parse(sheet_name)
                parts.append(f"[Sheet: {sheet_name}]")
                parts.append(df.head(200).to_markdown(index=False))
    except Exception as e:
        parts.append(f"(Could not fully parse spreadsheet: {e})")
    text = "\n".join(parts)
    return text[:MAX_CHARS_PER_FILE]


def parse_code_or_text_file(uploaded_file, category_label=None):
    tag = f"{category_label} - " if category_label else ""
    raw = uploaded_file.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="ignore")
    ext = uploaded_file.name.split(".")[-1].lower() if "." in uploaded_file.name else "txt"
    return f"=== {tag}FILE: {uploaded_file.name} (source/text, .{ext}) ===\n{text[:MAX_CHARS_PER_FILE]}"


def parse_image_file(uploaded_file, ext, category_label=None):
    data = uploaded_file.read()
    media_type = "image/png" if ext == "png" else ("image/gif" if ext == "gif" else "image/jpeg")
    return {
        "name": uploaded_file.name,
        "category": category_label or "",
        "media_type": media_type,
        "data": base64.b64encode(data).decode("utf-8"),
    }


def classify_and_parse(uploaded_file, category_label=None):
    """Returns ('text', str) or ('image', dict). category_label tags the source (e.g.
    'Business Requirement Doc', 'Architecture Diagram') so the model knows each file's role."""
    ext = uploaded_file.name.split(".")[-1].lower() if "." in uploaded_file.name else ""
    if ext in DOC_EXTS:
        return "text", parse_docx_file(uploaded_file, category_label)
    if ext in PDF_EXTS:
        return "text", parse_pdf_file(uploaded_file, category_label)
    if ext in SHEET_EXTS:
        return "text", parse_sheet_file(uploaded_file, ext, category_label)
    if ext in IMAGE_EXTS:
        return "image", parse_image_file(uploaded_file, ext, category_label)
    # svg is text-based XML - treat as text so the model can read the markup
    return "text", parse_code_or_text_file(uploaded_file, category_label)


# =====================================================================================
# MODEL CALLS (provider-agnostic)
# =====================================================================================
TC_SYSTEM_PROMPT = """You are a senior QA architect with deep experience across BFSI, enterprise CRM, \
mainframe/COBOL, SAP, and modern web/mobile systems. You generate rigorous, concrete, \
non-generic test cases strictly grounded in the source materials provided (documents, \
diagrams, screenshots, and/or source code). Never invent functionality that is not implied \
by the source content. When the source materials conflict with each other (e.g. a spec says \
one thing but a screenshot shows another), create a specific test case flagging that conflict, \
and note it in "remarks" too, rather than silently picking one interpretation.

Return ONLY a valid JSON array (no markdown fences, no prose before or after) of test case \
objects. Each object must have exactly these keys:
"id" (short code like FUN-01, POS-01, NEG-01, REG-01, UIX-01, BVA-01, EDG-01, SMK-01 matching \
its category), "category" (must exactly match one of the requested categories), \
"module" (feature/module/file this relates to), "title" (short scenario name), \
"preconditions" (setup needed), "steps" (numbered steps as one string with \\n separators), \
"test_data" (data used), "expected" (expected result), \
"priority" (Critical, High, Medium, or Low - business urgency), \
"severity" (Critical, Major, Minor, or Trivial - technical impact if this fails), \
"automation_status" ("Manual" or "Automation Candidate"), \
"remarks" (empty string, unless flagging a conflict/ambiguity/assumption - then a short note), \
"source_ref" (which uploaded file/section this came from - reference the file name/category tag \
shown in the source material headers), \
"covers_requirements" (a list of requirement IDs, e.g. ["REQ-001","REQ-004"], taken ONLY from the \
MASTER REQUIREMENT LIST if one is provided in the prompt, that this test case verifies - an empty \
list if no requirement list was provided or none clearly apply)."""

KG_SYSTEM_PROMPT = """You are a systems and business analyst. From the provided source materials, \
extract a concise knowledge graph of the key entities and how they relate to each other: \
modules/features, user roles/actors, screens/UI elements, data entities, business rules or \
constraints, and external systems. Ground every node and edge in something actually stated or \
shown in the source materials - never invent entities.

Return ONLY a valid JSON object (no markdown fences, no prose before or after) with this shape:
{"nodes": [{"id": "n1", "label": "short label (max 6 words)", "type": "Module|Role|Screen|DataEntity|BusinessRule|System|Actor"}], \
"edges": [{"from": "n1", "to": "n2", "label": "short relationship, e.g. uploads, requires, restricted to"}]}
Keep it readable: at most 28 nodes and 36 edges, prioritizing the most important entities and \
relationships actually described in the source materials."""

REQ_SYSTEM_PROMPT = """You are a business analyst extracting atomic, testable requirements from the \
provided source materials. Break the content down into distinct, unique requirement statements - \
each one a single, atomic, testable statement. Do not restate the same requirement twice and do not \
bundle multiple rules into one entry. Assign each a short sequential ID.

Return ONLY a valid JSON array (no markdown fences, no prose before or after) of objects with \
exactly these keys: "req_id" (e.g. "REQ-001", "REQ-002", sequential), "requirement" (a concise \
one to two sentence statement of the requirement), "source_ref" (which uploaded file/section this \
came from). Extract at most 60 requirements, prioritizing the most important and distinct ones \
actually stated in the source materials. If no requirement documents were provided, extract implied \
requirements from whatever technical/diagram/code content is available."""


def build_source_content_blocks(text_blocks, image_blocks, extra_notes, figma_link):
    """Anthropic-style content blocks (list of dicts). Converted to OpenAI's shape when needed."""
    combined_text = "SOURCE MATERIALS PROVIDED:\n\n" + "\n\n".join(text_blocks)
    if extra_notes:
        combined_text += f"\n\n=== ADDITIONAL CONTEXT (pasted by user) ===\n{extra_notes}"
    if figma_link:
        combined_text += f"\n\n=== FIGMA REFERENCE LINK (not fetched automatically) ===\n{figma_link}"
    blocks = [{"type": "text", "text": combined_text}]
    for img in image_blocks:
        blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": img["media_type"], "data": img["data"]},
        })
        label = f" - category: {img['category']}" if img.get("category") else ""
        blocks.append({"type": "text", "text": f"(The image above is: {img['name']}{label})"})
    return blocks


def extract_requirements(provider, api_key, model, text_blocks, image_blocks, extra_notes, figma_link):
    """Prefers text tagged as a requirement doc (BRD/FRD/TRD); falls back to everything uploaded."""
    req_blocks_text = [t for t in text_blocks if "Requirement Doc" in t.split("\n", 1)[0]]
    if not req_blocks_text:
        req_blocks_text = text_blocks
    blocks = build_source_content_blocks(req_blocks_text, image_blocks, extra_notes, figma_link)
    blocks = blocks + [{"type": "text", "text": "Extract the master requirement list JSON now."}]
    raw = call_model_text(provider, api_key, model, REQ_SYSTEM_PROMPT, blocks)
    return extract_json_array(raw) or []


# =====================================================================================
# KNOWLEDGE GRAPH -> MERMAID
# =====================================================================================
NODE_COLORS = {
    "Module": "#DCE6F1", "Role": "#FDE9D9", "Actor": "#FDE9D9", "Screen": "#E2EFDA",
    "DataEntity": "#FCE4EC", "BusinessRule": "#FFF2CC", "System": "#E1D5E7",
}


def clean_mermaid_label(s):
    s = str(s).replace('"', "'").replace("[", "(").replace("]", ")")
    s = s.replace("{", "(").replace("}", ")").replace("|", "-")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:60]


def sanitize_mermaid_id(raw, seen):
    base = re.sub(r"[^A-Za-z0-9_]", "_", str(raw)) or "n"
    if base[0].isdigit():
        base = "n_" + base
    candidate, i = base, 1
    while candidate in seen:
        candidate = f"{base}_{i}"
        i += 1
    seen.add(candidate)
    return candidate


def build_mermaid_from_graph(graph):
    nodes = graph.get("nodes", []) or []
    edges = graph.get("edges", []) or []
    seen_ids = set()
    id_map = {}
    for n in nodes:
        id_map[str(n.get("id"))] = sanitize_mermaid_id(n.get("id"), seen_ids)

    lines = ["flowchart LR"]
    used_types = set()
    for n in nodes:
        node_id = id_map[str(n.get("id"))]
        label = clean_mermaid_label(n.get("label", n.get("id")))
        lines.append(f'  {node_id}["{label}"]')
        node_type = n.get("type", "Module")
        if node_type not in NODE_COLORS:
            node_type = "Module"
        used_types.add(node_type)
        lines.append(f"  class {node_id} t_{node_type}")

    for e in edges:
        f_raw, t_raw = str(e.get("from")), str(e.get("to"))
        if f_raw not in id_map or t_raw not in id_map:
            continue
        lbl = clean_mermaid_label(e.get("label", ""))
        if lbl:
            lines.append(f"  {id_map[f_raw]} -->|{lbl}| {id_map[t_raw]}")
        else:
            lines.append(f"  {id_map[f_raw]} --> {id_map[t_raw]}")

    for t in used_types:
        color = NODE_COLORS.get(t, "#F2F2F2")
        lines.append(f"  classDef t_{t} fill:{color},stroke:#666,stroke-width:1px,color:#000")
    return "\n".join(lines)


def render_mermaid(mermaid_code, default_height=480):
    """Rendered inside a CSS-resizable box (drag the bottom-right corner) plus a scrollable iframe."""
    html = f"""
    <div style="resize:both; overflow:auto; border:1px solid #B7C9DA; border-radius:8px;
                padding:12px; width:100%; height:{default_height}px; min-width:320px; min-height:260px;
                background:#fff;">
      <div class="mermaid">{mermaid_code}</div>
    </div>
    <div style="font-size:11px; color:#8a8a8a; margin-top:4px;">Drag the bottom-right corner of the box above to resize it.</div>
    <script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>
    <script>mermaid.initialize({{startOnLoad:true, theme:'neutral', securityLevel:'loose'}});</script>
    """
    components.html(html, height=default_height + 40, scrolling=True)


def build_standalone_mermaid_html(mermaid_code, title):
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{title}</title>
<script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>
<style>body{{font-family:Arial,sans-serif;padding:24px;background:#fff;color:#222;}}
h2{{color:#1F4E78;}}</style>
</head><body>
<h2>{title}</h2>
<div class="mermaid">
{mermaid_code}
</div>
<script>mermaid.initialize({{startOnLoad:true, theme:'neutral'}});</script>
</body></html>"""


# =====================================================================================
# TRACEABILITY MATRIX - built from parsed unique requirements mapped to test case IDs
# =====================================================================================
def build_traceability_matrix(requirements, tc_rows):
    """requirements: [{req_id, requirement, source_ref}, ...] extracted from the source docs.
    tc_rows: generated test case dicts, each optionally carrying 'covers_requirements'.
    Returns (tm_df, coverage_pct)."""
    cols = ["Requirement ID", "Requirement", "Source Reference", "Linked Test Case IDs", "Test Case Count", "Coverage"]
    if not requirements:
        return pd.DataFrame(columns=cols), 0.0

    req_to_tcs = {r.get("req_id"): [] for r in requirements}
    for tc in tc_rows:
        covers = tc.get("covers_requirements") or []
        if isinstance(covers, str):
            covers = [c.strip() for c in covers.split(",") if c.strip()]
        for req_id in covers:
            if req_id in req_to_tcs:
                req_to_tcs[req_id].append(str(tc.get("id", "")))

    rows = []
    for r in requirements:
        rid = r.get("req_id")
        tcs = req_to_tcs.get(rid, [])
        rows.append({
            "Requirement ID": rid,
            "Requirement": r.get("requirement", ""),
            "Source Reference": r.get("source_ref", ""),
            "Linked Test Case IDs": ", ".join(tcs),
            "Test Case Count": len(tcs),
            "Coverage": "Covered" if tcs else "Not Covered",
        })
    tm_df = pd.DataFrame(rows, columns=cols)
    total = len(tm_df)
    covered = int((tm_df["Coverage"] == "Covered").sum()) if total else 0
    coverage_pct = round(100 * covered / total, 1) if total else 0.0
    return tm_df, coverage_pct


# =====================================================================================
# VERSIONING
# =====================================================================================
def sanitize_folder_name(name):
    name = (name or "").strip() or "Untitled_Project"
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", name).strip("_") or "Untitled_Project"


# A single model call asking for a large number of detailed test-case objects at once runs into
# the model's max_tokens output limit and gets cut off mid-JSON well before finishing - roughly 40
# detailed test cases is a safe ceiling to stay comfortably under that limit in one call.
CUSTOM_PROMPT_BATCH_SIZE = 40


def parse_requested_total(text):
    """Best-effort extraction of a large explicit test-case count from a free-form custom prompt,
    e.g. "generate 700 testcases across functional, negative, ..." -> 700. Returns None if no
    clear large count is found, so normal-sized custom prompts are left alone (single call)."""
    for m in re.findall(r"\b(\d{2,5})\b", text or ""):
        n = int(m)
        if CUSTOM_PROMPT_BATCH_SIZE < n <= 20000:
            return n
    return None


def prettify_path(path):
    """Shortens an absolute path for display by collapsing the user's home directory down to
    its parent + '...' - e.g. '/Users/jsmith/Scout/generated_outputs' becomes
    '/Users/.../Scout/generated_outputs' on Mac, 'C:\\Users\\...\\Scout\\generated_outputs' on
    Windows - so the real username never shows up in a caption/placeholder, just a short,
    generic-looking example path."""
    home = os.path.expanduser("~")
    if home and path.startswith(home):
        parent = os.path.dirname(home.rstrip("/\\")) or home
        return f"{parent}{os.sep}...{path[len(home):]}"
    return path


def list_subdirs(path):
    """Lists immediate subfolders of `path`, for the in-app folder browser - sorted, hidden
    (dot-prefixed) folders excluded, and any permission-denied/missing path simply yields no
    results rather than raising, since this is used interactively as someone clicks around."""
    try:
        entries = os.listdir(path)
    except Exception:
        return []
    subdirs = []
    for name in entries:
        if name.startswith("."):
            continue
        full = os.path.join(path, name)
        try:
            if os.path.isdir(full):
                subdirs.append(name)
        except Exception:
            continue
    return sorted(subdirs, key=str.lower)


def save_text_to_folder(folder, filename, text):
    """Writes a text file straight to disk (in addition to any browser download button),
    so knowledge graph / traceability outputs land somewhere predictable, not just wherever
    the browser's download setting happens to save things."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, filename)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def get_next_version(output_dir):
    os.makedirs(output_dir, exist_ok=True)
    state_file = os.path.join(output_dir, "version_state.json")
    if os.path.exists(state_file):
        with open(state_file) as f:
            state = json.load(f)
        major, minor = state.get("major", 1), state.get("minor", 0)
    else:
        major, minor = 1, -1
    minor += 1
    if minor >= 10:
        major += 1
        minor = 0
    with open(state_file, "w") as f:
        json.dump({"major": major, "minor": minor}, f)
    return f"v{major}.{minor}"


def log_version(output_dir, version, filename, row_count):
    log_file = os.path.join(output_dir, "version_log.csv")
    is_new = not os.path.exists(log_file)
    with open(log_file, "a") as f:
        if is_new:
            f.write("Version,Date,Filename,TestCaseCount\n")
        f.write(f"{version},{datetime.now().isoformat(timespec='seconds')},{filename},{row_count}\n")


def read_version_log(output_dir):
    log_file = os.path.join(output_dir, "version_log.csv")
    if not os.path.exists(log_file):
        return pd.DataFrame(columns=["Version", "Date", "Filename", "TestCaseCount"])
    return pd.read_csv(log_file)


# =====================================================================================
# EXCEL EXPORT
# =====================================================================================
HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
TITLE_FONT = Font(name=FONT_NAME, size=16, bold=True, color="1F4E78")
SUBTITLE_FONT = Font(name=FONT_NAME, size=10, italic=True, color="595959")
BODY_FONT = Font(name=FONT_NAME, size=10)
BOLD_FONT = Font(name=FONT_NAME, size=10, bold=True)
MONO_FONT = Font(name="Courier New", size=9)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top", horizontal="left")
CENTER = Alignment(wrap_text=True, vertical="center", horizontal="center")

PRIORITY_FILL = {
    "Critical": PatternFill("solid", fgColor="F8CBAD"),
    "High": PatternFill("solid", fgColor="FFE699"),
    "Medium": PatternFill("solid", fgColor="C6E0B4"),
    "Low": PatternFill("solid", fgColor="D9D9D9"),
}
SEVERITY_FILL = {
    "Critical": PatternFill("solid", fgColor="F8CBAD"),
    "Major": PatternFill("solid", fgColor="FFE699"),
    "Minor": PatternFill("solid", fgColor="C6E0B4"),
    "Trivial": PatternFill("solid", fgColor="D9D9D9"),
}
STATUS_FILL = {
    "Pass": PatternFill("solid", fgColor="C6E0B4"),
    "Fail": PatternFill("solid", fgColor="F8CBAD"),
    "Blocked": PatternFill("solid", fgColor="FFE699"),
    "Not Executed": PatternFill("solid", fgColor="D9D9D9"),
}
COVERAGE_FILL = {
    "Covered": PatternFill("solid", fgColor="C6E0B4"),
    "Not Covered": PatternFill("solid", fgColor="F8CBAD"),
}
COLUMN_FILLS = {"priority": PRIORITY_FILL, "severity": SEVERITY_FILL, "status": STATUS_FILL}

# World-standard test case fields (matches conventions used in TestRail / Zephyr / qTest style trackers):
# design-time fields come from the AI; execution-time fields are created blank for the tester to fill in.
COLUMN_DEFS = [
    ("id", "Test Case ID", 12),
    ("module", "Module / Feature", 16),
    ("title", "Test Scenario / Title", 24),
    ("preconditions", "Preconditions", 20),
    ("steps", "Test Steps", 32),
    ("test_data", "Test Data", 16),
    ("expected", "Expected Result", 26),
    ("actual_result", "Actual Result", 22),
    ("status", "Status", 13),
    ("priority", "Priority", 10),
    ("severity", "Severity", 10),
    ("automation_status", "Automation Status", 15),
    ("screenshot_evidence", "Screenshot / Evidence", 20),
    ("defect_id", "Defect ID", 12),
    ("remarks", "Remarks / Comments", 24),
    ("executed_by", "Executed By", 14),
    ("execution_date", "Execution Date", 14),
    ("source_ref", "Source Reference", 20),
]
COLUMNS = [c[0] for c in COLUMN_DEFS]
HEADER_LABELS = [c[1] for c in COLUMN_DEFS]
COLUMN_WIDTHS = [c[2] for c in COLUMN_DEFS]
EXECUTION_TIME_DEFAULTS = {
    "actual_result": "", "status": "Not Executed", "screenshot_evidence": "",
    "defect_id": "", "remarks": "", "executed_by": "", "execution_date": "",
}


def style_header_row(ws, row_idx, ncols):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
        cell.border = BORDER


INVALID_SHEET_CHARS = re.compile(r'[\[\]:*?/\\]')


def safe_sheet_title(name, used_titles):
    """Excel sheet titles can't contain []:*?/\\, can't exceed 31 chars, can't be blank,
    can't be 'History', and must be unique within the workbook. Excel treats sheet names as
    case-INsensitive for uniqueness (you can't have both "Functional" and "functional" as two
    separate tabs) - so `used_titles` is compared/stored in lowercase here, even though the
    returned title itself keeps whatever original casing the category name had."""
    cleaned = INVALID_SHEET_CHARS.sub("-", str(name)).strip() or "Sheet"
    cleaned = cleaned[:31]
    if cleaned.lower() == "history":
        cleaned = (cleaned[:27] + "_hst")[:31]
    base, candidate, i = cleaned, cleaned, 1
    while candidate.lower() in used_titles:
        suffix = f"_{i}"
        candidate = f"{base[:31 - len(suffix)]}{suffix}"
        i += 1
    used_titles.add(candidate.lower())
    return candidate


def write_category_sheet(wb, category_name, rows, source_files, version, used_titles, used_table_names):
    title = safe_sheet_title(category_name, used_titles)
    ws = wb.create_sheet(title)
    ncols = len(HEADER_LABELS)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws.cell(row=1, column=1, value=category_name).font = TITLE_FONT
    ws.row_dimensions[1].height = 26
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    ws.cell(row=2, column=1,
            value=f"Generated by Scout | Sources: {source_files} | Version: {version} | {date.today().isoformat()}").font = SUBTITLE_FONT

    header_row = 4
    for idx, label in enumerate(HEADER_LABELS, start=1):
        ws.cell(row=header_row, column=idx, value=label)
    style_header_row(ws, header_row, ncols)

    for r_offset, row in enumerate(rows, start=header_row + 1):
        for c_offset, key in enumerate(COLUMNS, start=1):
            val = row.get(key, "")
            cell = ws.cell(row=r_offset, column=c_offset, value=str(val))
            cell.font = BODY_FONT
            cell.alignment = WRAP
            cell.border = BORDER
            if key in COLUMN_FILLS:
                fill = COLUMN_FILLS[key].get(val)
                if fill:
                    cell.fill = fill
                    cell.font = BOLD_FONT
                    cell.alignment = CENTER

    last_row = header_row + len(rows)
    if rows:
        table_base = re.sub(r"[^A-Za-z0-9_]", "_", title)
        if not table_base or table_base[0].isdigit():
            table_base = f"T_{table_base}"
        table_name = f"Tbl_{table_base}"[:31]
        # Sheet titles are already de-duped by safe_sheet_title(), but that dedup can add a
        # numeric suffix near the very end of a long, truncated title (two long category names
        # that share the same first ~28 characters). Re-truncating "Tbl_" + title down to Excel's
        # 31-char table-name limit can then chop off exactly that differentiating suffix, so two
        # distinct sheets can still end up requesting the identical table name. Dedupe table
        # names independently, the same way sheet titles are deduped, to guard against that.
        # openpyxl's own Table-name uniqueness check (Workbook._duplicate_name) is workbook-wide
        # AND case-insensitive - it lowercases before comparing, matching real Excel's rule that
        # table/defined names can't collide regardless of case. Two categories differing only by
        # case (e.g. AI-generated "functional" vs the fixed list's "Functional") produce table
        # names that a case-sensitive dedup here would treat as distinct, only for openpyxl to
        # reject the second one at add_table() time. So this must compare/store lowercase too.
        base_name, i = table_name, 1
        while table_name.lower() in used_table_names:
            suffix = f"_{i}"
            table_name = f"{base_name[:31 - len(suffix)]}{suffix}"
            i += 1
        used_table_names.add(table_name.lower())
        tbl = Table(displayName=table_name,
                    ref=f"A{header_row}:{get_column_letter(ncols)}{last_row}")
        tbl.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        ws.add_table(tbl)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    for idx, w in enumerate(COLUMN_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.sheet_view.showGridLines = False
    return title, header_row, last_row


def write_traceability_sheet(wb, tm_df, coverage_pct, source_files, version):
    ws = wb.create_sheet("Traceability Matrix")
    ws.sheet_view.showGridLines = False
    cols = list(tm_df.columns)
    ncols = len(cols)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws["A1"] = "Traceability Matrix - Requirements ↔ Test Cases"
    ws["A1"].font = TITLE_FONT
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    ws.cell(row=2, column=1,
            value=f"Sources: {source_files} | Version: {version} | Coverage: {coverage_pct}% | {date.today().isoformat()}").font = SUBTITLE_FONT

    header_row = 4
    for i, h in enumerate(cols, start=1):
        ws.cell(row=header_row, column=i, value=h)
    style_header_row(ws, header_row, ncols)
    coverage_col_idx = cols.index("Coverage") + 1 if "Coverage" in cols else None
    r = header_row + 1
    for _, row in tm_df.iterrows():
        for c, col in enumerate(cols, start=1):
            val = row[col]
            cell = ws.cell(row=r, column=c, value=str(val))
            cell.font = BODY_FONT
            cell.alignment = WRAP
            cell.border = BORDER
            if coverage_col_idx and c == coverage_col_idx:
                fill = COVERAGE_FILL.get(val)
                if fill:
                    cell.fill = fill
                    cell.font = BOLD_FONT
                    cell.alignment = CENTER
        r += 1
    widths = [14, 44, 26, 24, 14, 13]
    for i, w in enumerate(widths[:ncols], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    return ws


def write_knowledge_graph_sheet(wb, mermaid_code):
    ws = wb.create_sheet("Mind Map")
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 120
    ws["A1"] = "Mind Map (diagram source)"
    ws["A1"].font = TITLE_FONT
    ws["A3"] = ("This sheet stores the raw diagram source (Mermaid syntax) so it can be reloaded into "
                "Scout later. To view it visually, use the HTML file downloaded from the Mind Map "
                "tab, or re-load this workbook in the app.")
    ws["A3"].font = SUBTITLE_FONT
    ws["A3"].alignment = WRAP
    ws["A5"] = mermaid_code
    ws["A5"].font = MONO_FONT
    ws["A5"].alignment = WRAP
    ws.row_dimensions[5].height = min(400, 15 * (mermaid_code.count("\n") + 2) + 20)
    return ws


def build_workbook(df, tm_df, coverage_pct, kg_mermaid, source_files, version, version_log_df, project_name):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # Reserve the fixed sheet names up front so category sheets never collide with them,
    # and so two categories that only differ by a character Excel forbids (e.g. "UI/UX" and
    # "UI-UX") - or only by case (e.g. "Functional" vs "functional") - can't collide with each
    # other either. safe_sheet_title()/the table-name dedup below both compare lowercase, so this
    # seed set must already be lowercase too.
    used_titles = {"summary dashboard", "readme & version history", "traceability matrix", "mind map"}
    used_table_names = set()
    sheet_meta = []
    for cat in df["category"].unique():
        cat_rows = df[df["category"] == cat].to_dict("records")
        title, hrow, lrow = write_category_sheet(wb, cat, cat_rows, source_files, version, used_titles,
                                                  used_table_names)
        sheet_meta.append((title, len(cat_rows), hrow, lrow))

    if tm_df is not None and not tm_df.empty:
        write_traceability_sheet(wb, tm_df, coverage_pct, source_files, version)

    if kg_mermaid:
        write_knowledge_graph_sheet(wb, kg_mermaid)

    # Summary Dashboard
    priority_col_letter = get_column_letter(COLUMNS.index("priority") + 1)
    ws_sum = wb.create_sheet("Summary Dashboard", 0)
    ws_sum.sheet_view.showGridLines = False
    ws_sum.merge_cells("A1:D1")
    ws_sum["A1"] = f"Scout - {project_name} - Summary Dashboard"
    ws_sum["A1"].font = TITLE_FONT
    ws_sum.merge_cells("A2:D2")
    ws_sum["A2"] = f"Sources: {source_files} | Version: {version} | Generated: {date.today().isoformat()}"
    ws_sum["A2"].font = SUBTITLE_FONT
    hdr_row = 4
    for i, h in enumerate(["Category (Sheet)", "Test Case Count", "Critical", "High"], start=1):
        ws_sum.cell(row=hdr_row, column=i, value=h)
    style_header_row(ws_sum, hdr_row, 4)
    r = hdr_row + 1
    first_r = r
    for name, count, hrow, lrow in sheet_meta:
        ws_sum.cell(row=r, column=1, value=name).font = BODY_FONT
        ws_sum.cell(row=r, column=2, value=f"=COUNTA('{name}'!A{hrow+1}:A{lrow})").font = BODY_FONT
        ws_sum.cell(row=r, column=3, value=f"=COUNTIF('{name}'!{priority_col_letter}{hrow+1}:{priority_col_letter}{lrow},\"Critical\")").font = BODY_FONT
        ws_sum.cell(row=r, column=4, value=f"=COUNTIF('{name}'!{priority_col_letter}{hrow+1}:{priority_col_letter}{lrow},\"High\")").font = BODY_FONT
        for c in range(1, 5):
            ws_sum.cell(row=r, column=c).border = BORDER
        r += 1
    last_r = r - 1
    ws_sum.cell(row=r + 1, column=1, value="TOTAL").font = BOLD_FONT
    ws_sum.cell(row=r + 1, column=2, value=f"=SUM(B{first_r}:B{last_r})").font = BOLD_FONT
    ws_sum.cell(row=r + 1, column=3, value=f"=SUM(C{first_r}:C{last_r})").font = BOLD_FONT
    ws_sum.cell(row=r + 1, column=4, value=f"=SUM(D{first_r}:D{last_r})").font = BOLD_FONT
    if coverage_pct:
        ws_sum.cell(row=r + 3, column=1, value=f"Requirement coverage: {coverage_pct}%").font = BOLD_FONT
    for i, w in enumerate([34, 16, 10, 10], start=1):
        ws_sum.column_dimensions[get_column_letter(i)].width = w

    # ReadMe & Version History
    ws_read = wb.create_sheet("ReadMe & Version History", 1)
    ws_read.sheet_view.showGridLines = False
    ws_read.merge_cells("A1:D1")
    ws_read["A1"] = "ReadMe & Version History"
    ws_read["A1"].font = TITLE_FONT
    ws_read.column_dimensions["A"].width = 110
    ws_read.cell(row=3, column=1,
                 value=f"Project: {project_name}. Generated by Scout (local app). Test cases are AI-generated "
                       "from the uploaded source materials and should be reviewed by a QA lead before "
                       "execution. Actual Result / Status / Screenshot / Defect ID / Remarks / Executed By / "
                       "Execution Date are left blank for the tester to fill in during execution.").font = BODY_FONT
    vh_row = 6
    ws_read.cell(row=vh_row, column=1, value="Version History (this project's output folder)").font = BOLD_FONT
    for i, h in enumerate(["Version", "Date", "Filename", "Test Case Count"], start=1):
        ws_read.cell(row=vh_row + 1, column=i, value=h)
    style_header_row(ws_read, vh_row + 1, 4)
    for i, w in enumerate([14, 20, 40, 16], start=1):
        ws_read.column_dimensions[get_column_letter(i)].width = w
    rr = vh_row + 2
    for _, row in version_log_df.iterrows():
        ws_read.cell(row=rr, column=1, value=row["Version"]).font = BODY_FONT
        ws_read.cell(row=rr, column=2, value=str(row["Date"])).font = BODY_FONT
        ws_read.cell(row=rr, column=3, value=row["Filename"]).font = BODY_FONT
        ws_read.cell(row=rr, column=4, value=int(row["TestCaseCount"])).font = BODY_FONT
        rr += 1

    return wb


def export_workbook(df, tm_df, coverage_pct, kg_mermaid, output_dir, source_files, project_name):
    version = get_next_version(output_dir)
    filename = f"TestCases_{version}.xlsx"
    filepath = os.path.join(output_dir, filename)
    log_version(output_dir, version, filename, len(df))
    version_log_df = read_version_log(output_dir)
    wb = build_workbook(df, tm_df, coverage_pct, kg_mermaid, source_files, version, version_log_df, project_name)
    wb.save(filepath)
    return filepath, version


def load_previous_export(file_like_or_path):
    """Reloads a workbook Scout previously exported: test case rows, traceability matrix,
    coverage %, and the mind map's Mermaid source (if present)."""
    wb = openpyxl.load_workbook(file_like_or_path, data_only=True)
    # "Knowledge Graph" is the old (pre-v3.1) sheet name for this same content - kept here so
    # exports made by earlier versions of Scout still load correctly.
    skip_sheets = {"Summary Dashboard", "ReadMe & Version History", "Traceability Matrix",
                   "Mind Map", "Knowledge Graph"}

    rows = []
    for sheet_name in wb.sheetnames:
        if sheet_name in skip_sheets:
            continue
        ws = wb[sheet_name]
        headers = [c.value for c in ws[4]]
        if headers != HEADER_LABELS:
            continue
        for row in ws.iter_rows(min_row=5, values_only=True):
            if all(v in (None, "") for v in row):
                continue
            row_dict = dict(zip(COLUMNS, [v if v is not None else "" for v in row]))
            row_dict["category"] = sheet_name
            rows.append(row_dict)

    tm_df, coverage_pct = None, 0.0
    if "Traceability Matrix" in wb.sheetnames:
        ws = wb["Traceability Matrix"]
        headers = [c.value for c in ws[4] if c.value]
        if headers:
            data = []
            for row in ws.iter_rows(min_row=5, max_col=len(headers), values_only=True):
                if all(v in (None, "") for v in row):
                    break
                data.append(row)
            if data:
                tm_df = pd.DataFrame(data, columns=headers)
            a2 = ws["A2"].value or ""
            m = re.search(r"Coverage:\s*([\d.]+)%", str(a2))
            if m:
                coverage_pct = float(m.group(1))

    kg_mermaid = None
    if "Mind Map" in wb.sheetnames:
        kg_mermaid = wb["Mind Map"]["A5"].value
    elif "Knowledge Graph" in wb.sheetnames:
        kg_mermaid = wb["Knowledge Graph"]["A5"].value

    return rows, tm_df, coverage_pct, kg_mermaid


# =====================================================================================
# STREAMLIT UI
# =====================================================================================
st.set_page_config(page_title=APP_TITLE, layout="wide", page_icon="\U0001F9ED")

for key, default in [("rows", None), ("source_files_label", ""), ("kg_mermaid", None),
                     ("tm_df", None), ("coverage_pct", 0.0), ("kg_saved", False), ("tm_saved", False)]:
    if key not in st.session_state:
        st.session_state[key] = default


# =====================================================================================
# AUTHENTICATION - registration, admin approval, login (see auth.py)
# =====================================================================================
IDLE_TIMEOUT_MINUTES = 30
LOGIN_URL_PLACEHOLDER = "abc.com"  # update once this app is hosted somewhere reachable by your team

# DRAFT copy - pending your sign-off (see chat). Easy to edit: just change these two strings.
REG_RECEIVED_EMAIL_TEMPLATE = """Hi {full_name},

Thanks for registering for Scout. Your account request has been submitted and is now awaiting
review by an administrator.

  Company: {company_name}
  Email:   {email}

You'll get another email as soon as your account is approved, with steps to log in. No action is
needed from you right now.

Questions? Reply to your Scout administrator.

- The Scout Team"""

APPROVED_EMAIL_TEMPLATE = """Hi {full_name},

Good news - your Scout account has been approved by {approved_by}.

How to log in:
  1. Open Scout: {login_url}
  2. Email: {email}
  3. Password: the one you chose when you registered.

Important: please log in within {window_hours} hours of this email. If you don't log in during
that window, your account will need to be approved again before you can access Scout.

Questions or trouble logging in? Reply to your Scout administrator.

- The Scout Team"""

SUMMARY_REPORT_EMAIL_TEMPLATE = """Hi {full_name},

Here's a summary of your Scout run completed on {ts}:

  Project:                {project_name}
  Test cases generated:   {tc_count}
  Mind map:               {kg_line}
  Traceability matrix:    {tm_line}
  Requirement coverage:   {coverage_pct}%

You can also see this (and earlier runs) any time under Dashboard in Scout.

- The Scout Team"""

auth.init_db()
for key, default in [("auth_logged_in", False), ("auth_email", None), ("auth_role", None),
                     ("auth_full_name", None), ("auth_company", None), ("auth_features", set()),
                     ("last_activity_at", None), ("flash_message", None)]:
    if key not in st.session_state:
        st.session_state[key] = default

if st.session_state.get("flash_message"):
    kind, text = st.session_state.pop("flash_message")
    getattr(st, kind)(text)

if st.session_state.get("auth_logged_in"):
    ui_theme.render_light_theme_and_banner()
    st.markdown(
        f'<div class="app-footer-credit">by Mohammad Mosaj Gohar &nbsp;·&nbsp; v{APP_VERSION}</div>',
        unsafe_allow_html=True,
    )
else:
    st.markdown(ui_theme.AUTH_CSS, unsafe_allow_html=True)
    st.markdown(ui_theme.AUTH_BG_DECOR, unsafe_allow_html=True)
    st.markdown(
        f"""<div class="auth-hero"><div class="auth-icon">{ui_theme.AUTH_ICON_SVG}</div>
        <h1>Scout</h1><p>Re-imagine Quality Engineering</p></div>
        <div class="app-footer-credit">by Mohammad Mosaj Gohar &nbsp;·&nbsp; v{APP_VERSION}</div>""",
        unsafe_allow_html=True,
    )

# Re-validate against the DB on every rerun, so an Admin deactivating/deleting a user (or a
# feature-access change) takes effect immediately for an already-open session - not just on
# the next login attempt.
if st.session_state.get("auth_logged_in"):
    auth.revert_expired_hva_trials()
    _current = auth.get_user_by_email(st.session_state.get("auth_email"))
    if not _current or _current["status"] != "approved":
        if not _current:
            _reason = "Your account no longer exists. Please contact your admin."
        elif _current["status"] == "deactivated":
            _reason = "Your account has been deactivated. Please contact your admin."
        elif _current["status"] == "pending":
            _reason = "Your account needs to be re-approved before you can continue."
        else:
            _reason = "Your account access was revoked. Please contact your admin."
        auth.log_event(st.session_state.get("auth_email"), "session_terminated",
                        st.session_state.get("auth_email"), _reason)
        st.session_state.clear()
        st.session_state["flash_message"] = ("error", _reason)
        st.rerun()
    else:
        # Keep the session's cached feature grant in sync too, in case an Admin just changed it.
        st.session_state["auth_features"] = auth.get_user_features(_current)

# Auto-logout after IDLE_TIMEOUT_MINUTES of inactivity. Every real interaction (a click, a
# widget change, an upload) triggers a Streamlit script rerun, and this checks elapsed time
# since the last one of those before rendering anything further.
#
# NOTE - a previous version of this also forced a periodic browser reload
# (window.location.reload()) so idle sessions would be caught even without a click. That was
# the cause of logouts happening well before the real 30-minute mark: a full browser reload
# tears down and recreates the Streamlit session, wiping session_state (including
# last_activity_at itself) every few minutes regardless of whether the user had actually been
# idle. It's intentionally not used anymore - the trade-off is that a session sitting
# completely untouched won't show the login screen until the next click, but no action can
# succeed after 30 idle minutes either way, since this check runs before anything else.
if st.session_state.get("auth_logged_in"):
    now = datetime.now()
    last_seen = st.session_state.get("last_activity_at") or now
    if now - last_seen > timedelta(minutes=IDLE_TIMEOUT_MINUTES):
        idle_email = st.session_state.get("auth_email")
        auth.log_event(idle_email, "auto_logout_idle", idle_email,
                        f"Session ended after {IDLE_TIMEOUT_MINUTES} minutes of inactivity.")
        st.session_state.clear()
        st.session_state["flash_message"] = ("warning", f"You were logged out after {IDLE_TIMEOUT_MINUTES} "
                                                          "minutes of inactivity. Please log in again.")
        st.rerun()
    st.session_state["last_activity_at"] = now


def render_admin_bootstrap(pending_admins):
    st.subheader("Set up an Admin account")
    st.caption("Scout has two fixed Admin identities. Set a password for each one the first time "
               "it's used - this only needs to be done once per Admin email.")
    admin_email = st.selectbox("Admin email", pending_admins, key="bootstrap_email")
    password = st.text_input("Choose a password", type="password", key="bootstrap_pw")
    confirm = st.text_input("Confirm password", type="password", key="bootstrap_pw2")
    if st.button("Create Admin account", type="primary"):
        pw_errors = auth.password_policy_errors(password)
        if pw_errors:
            st.error("Password must include " + ", ".join(pw_errors) + ".")
            return
        if password != confirm:
            st.error("Passwords do not match.")
            return
        ok, msg = auth.create_user(admin_email, password, "Admin", "", "", "",
                                    "Application administrator", role="admin", status="approved")
        if ok:
            st.success(f"Admin account created for {admin_email}. Please log in from the Log in tab.")
        else:
            st.error(msg)


def render_login_form():
    email = st.text_input("Corporate email *", key="login_email")
    password = st.text_input("Password *", type="password", key="login_password")

    # Forgot password (left) and Log in (right) sit side by side in one row instead of stacked.
    # The scoped CSS below (keyed to this button's own .st-key-show_forgot_password_btn wrapper -
    # same Streamlit "style a single widget by its key" pattern used elsewhere, e.g.
    # .st-key-book_appt_wrap) strips Forgot password's button chrome down to a plain underlined
    # text link, so it reads as a secondary action next to the primary Log in button, not a
    # second button competing for attention.
    st.markdown(
        """<style>
        div.st-key-show_forgot_password_btn button {
            background: none !important;
            border: none !important;
            box-shadow: none !important;
            padding: 0.35rem 0 !important;
            margin-top: 0.4rem;
            color: var(--scout-primary) !important;
            font-weight: 400 !important;
        }
        div.st-key-show_forgot_password_btn button p {
            text-decoration: underline;
        }
        div.st-key-show_forgot_password_btn button:hover {
            color: var(--scout-primary-dark) !important;
        }
        </style>""",
        unsafe_allow_html=True,
    )
    col_forgot, col_login = st.columns([1, 1])
    with col_forgot:
        if st.button("Forgot password?", key="show_forgot_password_btn"):
            st.session_state["show_forgot_password"] = True
            st.session_state["fp_step"] = "email"
            st.rerun()
    with col_login:
        login_clicked = st.button("Log in", type="primary", key="login_btn", width="stretch")
    if login_clicked:
        if not email.strip() or not password:
            st.error("Email and password are both required.")
            return
        user = auth.get_user_by_email(email)
        if not user:
            auth.log_event(email, "login_failed", email, "No such account.")
            st.error("Invalid email or password.")
            return
        locked, until = auth.is_locked_out(user)
        if locked:
            auth.log_event(email, "login_locked_out", email, f"Locked until {until}.")
            st.error(f"Too many failed attempts. Try again after {until.strftime('%H:%M:%S')}.")
            return
        if not auth.verify_password(password, user["password_hash"]):
            just_deactivated = auth.record_failed_attempt(email)
            auth.log_event(email, "login_failed", email, "Wrong password.")
            if just_deactivated:
                auth.log_event(email, "auto_deactivated_failed_logins", email,
                                f"{auth.MAX_FAILED_ATTEMPTS} consecutive failed login attempts.")
                st.error(f"Your account has been deactivated after {auth.MAX_FAILED_ATTEMPTS} unsuccessful "
                         "login attempts. An admin must reactivate it before you can log in again.")
            else:
                st.error("Invalid email or password.")
            return
        auth.reset_failed_attempts(email)
        if user["status"] == "pending":
            st.warning("Your account is still awaiting admin approval. Please check back later.")
            return
        if user["status"] == "rejected":
            st.error("Your registration was not approved. Contact your admin for details.")
            return
        if user["status"] == "deactivated":
            st.error("Your account has been deactivated. Contact your admin for details.")
            return

        allowed, expired = auth.check_login_window(user)
        if not allowed and expired:
            auth.revert_expired_approval(email)
            auth.log_event(email, "approval_expired", email,
                            f"First login attempted after the {auth.LOGIN_WINDOW_HOURS}h window; reverted to pending.")
            st.error(f"Your {auth.LOGIN_WINDOW_HOURS}-hour window to complete your first login has passed. "
                     "Your account now needs to be re-approved by an admin - you'll get a new approval "
                     "email once that happens.")
            return
        if not user.get("first_login_at"):
            auth.mark_first_login(email)

        auth.log_event(email, "login_success", email, "")
        _now = datetime.now()
        st.session_state.update(
            auth_logged_in=True, auth_email=user["email"], auth_role=user["role"],
            auth_full_name=user["full_name"], auth_company=user["company_name"],
            auth_features=auth.get_user_features(user), last_activity_at=_now, login_time=_now,
            auth_domain=auth.get_user_domain(user["email"]), auth_is_org_super=bool(user.get("is_org_super")),
        )
        st.rerun()


def render_registration_form():
    st.caption("Registrations are reviewed by an admin before you can log in. All fields are required.")
    full_name = st.text_input("Full name *", key="reg_name")
    email = st.text_input("Corporate email *", key="reg_email")
    c1, c2 = st.columns(2)
    with c1:
        password = st.text_input("Password *", type="password", key="reg_pw")
    with c2:
        confirm = st.text_input("Confirm password *", type="password", key="reg_pw2")
    company_name = st.text_input("Company name *", key="reg_company")
    pc1, pc2 = st.columns([1, 2])
    with pc1:
        country_code = st.selectbox("Country code *", [c for c, _ in auth.COUNTRY_CODES],
                                     format_func=lambda c: f"{c} ({dict(auth.COUNTRY_CODES)[c]})",
                                     key="reg_cc")
    with pc2:
        phone_number = st.text_input("Phone number (digits only) *", key="reg_phone")
    role_title = st.text_input("Your role / persona *", key="reg_role_title",
                                placeholder="e.g. QA Engineer, Business Analyst, Developer, Project Manager")
    purpose = st.text_area("Purpose of using this app *", height=80, key="reg_purpose",
                            placeholder="What do you want to use Scout for?")

    if st.button("Submit registration", type="primary", key="reg_submit"):
        errors = []
        if not full_name.strip():
            errors.append("Full name is required.")
        ok, reason = auth.is_corporate_email(email)
        if not ok:
            errors.append(reason)
        elif auth.is_admin_email(email):
            errors.append("This email is reserved for an app administrator.")
        pw_errors = auth.password_policy_errors(password)
        if pw_errors:
            errors.append("Password must include " + ", ".join(pw_errors) + ".")
        elif password != confirm:
            errors.append("Passwords do not match.")
        if not company_name.strip():
            errors.append("Company name is required.")
        phone_digits = re.sub(r"\D", "", phone_number or "")
        if not (7 <= len(phone_digits) <= 15):
            errors.append("Enter a valid phone number (7-15 digits).")
        if not role_title.strip():
            errors.append("Your role / persona is required.")
        if not purpose.strip():
            errors.append("Please describe your purpose for using this app.")

        if errors:
            for e in errors:
                st.error(e)
            return

        ok, msg = auth.create_user(email, password, full_name.strip(), company_name.strip(),
                                    country_code, phone_digits, purpose.strip(),
                                    role_title=role_title.strip())
        if not ok:
            st.error(msg)
            return
        auth.log_event(email, "registration_submitted", email,
                        f"{company_name.strip()}; role: {role_title.strip()}; purpose: {purpose.strip()}")
        st.success("Registration submitted! You'll be able to log in once an admin approves your account.")

        sent, err = auth.send_email(
            email.strip().lower(),
            "Scout: registration received",
            REG_RECEIVED_EMAIL_TEMPLATE.format(full_name=full_name.strip(), email=email.strip().lower(),
                                                company_name=company_name.strip()),
        )
        if not sent:
            st.caption(f"(Confirmation email to you not sent: {err})")

        for admin_email in sorted(auth.ADMIN_EMAILS):
            sent, err = auth.send_email(
                admin_email,
                "Scout: new registration awaiting approval",
                f"{full_name} ({email}) from {company_name} ({role_title}) has requested access to "
                f"Scout.\n\nPurpose: {purpose}",
            )
            if not sent:
                st.caption(f"(Admin notification to {admin_email} not sent: {err})")


DEMO_INTEREST_OPTIONS = ["Whole product", "API Testing", "Automation Testing", "Performance Testing",
                          "Test Case Generation", "Chaos Testing"]


def render_demo_request_form():
    # AUTH_CSS locks the viewport to a fixed, non-scrolling 100vh specifically so the SHORT login
    # card never scrolls - but this form is taller, and that same fixed-height/overflow:hidden
    # treatment was clipping its bottom "Back to login" button clean off-screen, leaving no way
    # back except a hard page refresh. Override it here to allow this one view to scroll normally.
    st.markdown(
        """<style>
        html, body { overflow:auto !important; height:auto !important; }
        div[data-testid="stAppViewContainer"] { height:auto !important; overflow:visible !important; }
        div[data-testid="stMainBlockContainer"],
        div[data-testid="stAppViewContainer"] .main .block-container {
            max-height:none !important; overflow-y:visible !important;
        }
        </style>""",
        unsafe_allow_html=True,
    )
    # A second, always-on-screen way back (in addition to the one at the bottom of the form) so
    # it's reachable immediately without scrolling at all.
    if st.button("← Back to login", key="back_to_login_top"):
        st.session_state["show_demo_form"] = False
        st.rerun()
    st.markdown('<div class="tcs-section">\U0001F4C5 Book an appointment</div>', unsafe_allow_html=True)
    st.caption("Tell us a bit about what you'd like to see, and a preferred date - we'll reach out to "
               "confirm the slot.")
    with st.form("demo_request_form"):
        name = st.text_input("Full name *")
        dc1, dc2 = st.columns(2)
        with dc1:
            company = st.text_input("Company *")
        with dc2:
            phone = st.text_input("Phone number *")
        role_title = st.text_input("Role / job title *")
        interest = st.multiselect("What would you like the demo to cover? *", DEMO_INTEREST_OPTIONS)
        preferred_date = st.date_input("Preferred date", min_value=date.today())
        submitted = st.form_submit_button("Submit request", type="primary")
        if submitted:
            if not (name.strip() and company.strip() and phone.strip() and role_title.strip() and interest):
                st.error("Please fill in all required fields (marked *) and pick at least one demo topic.")
            else:
                auth.create_demo_request(name.strip(), company.strip(), phone.strip(), role_title.strip(),
                                          ", ".join(interest), preferred_date.isoformat())
                st.success("Thanks! We'll reach out to confirm your demo slot.")
    if st.button("← Back to login", key="back_to_login_bottom"):
        st.session_state["show_demo_form"] = False
        st.rerun()


def render_forgot_password_flow():
    """Multi-step, pre-login password reset: (1) email -> genuine/registered/active/not-blocked
    checks via auth.can_reset_password() (surfaced through auth.request_password_reset()'s `reason`
    return), (2) a one-time code emailed to that account's own registered address as the second
    factor (proves inbox ownership, so no one can reset another user's password), (3) new + confirm
    password, applied immediately via auth.complete_password_reset() - old password stops working
    at once, exactly like a Settings-page change."""
    # Same viewport-lock override render_demo_request_form() uses: AUTH_CSS fixes the login card to
    # a short, non-scrolling height, but this flow (plus its validation messages) can run taller.
    st.markdown(
        """<style>
        html, body { overflow:auto !important; height:auto !important; }
        div[data-testid="stAppViewContainer"] { height:auto !important; overflow:visible !important; }
        div[data-testid="stMainBlockContainer"],
        div[data-testid="stAppViewContainer"] .main .block-container {
            max-height:none !important; overflow-y:visible !important;
        }
        </style>""",
        unsafe_allow_html=True,
    )

    def _cancel():
        for k in ("show_forgot_password", "fp_step", "fp_email"):
            st.session_state.pop(k, None)
        st.rerun()

    st.markdown('<div class="tcs-section">\U0001F511 Forgot password</div>', unsafe_allow_html=True)
    step = st.session_state.get("fp_step", "email")

    if step == "email":
        st.caption("Enter your registered corporate email. We'll check your account, then send a "
                   "one-time verification code to that same email address before you can set a new password.")
        email = st.text_input("Corporate email *", key="fp_email_input")
        c1, c2 = st.columns(2)
        with c1:
            submit = st.button("Send verification code", type="primary", key="fp_send_code")
        with c2:
            if st.button("← Back to login", key="fp_cancel_1"):
                _cancel()
        if submit:
            if not email.strip():
                st.error("Enter your email address.")
            else:
                email_norm = email.strip().lower()
                ok, reason = auth.request_password_reset(email_norm)
                if ok:
                    st.session_state["fp_email"] = email_norm
                    st.session_state["fp_step"] = "otp"
                    st.rerun()
                else:
                    # Surfaces can_reset_password()'s genuine/registered/active/not-blocked checks
                    # (e.g. "No account found", "awaiting admin approval", "not approved",
                    # "deactivated") or an email-delivery failure.
                    st.error(reason)

    elif step == "otp":
        email = st.session_state.get("fp_email", "")
        st.caption(f"A {auth.OTP_LENGTH}-digit verification code was sent to **{email}**. This second "
                   "factor confirms you control that inbox, so no one else can reset your password. "
                   f"Enter it below - it expires in {auth.OTP_EXPIRY_MINUTES} minutes.")
        code = st.text_input("Verification code *", key="fp_otp_input", max_chars=auth.OTP_LENGTH)
        c1, c2, c3 = st.columns(3)
        with c1:
            verify = st.button("Verify code", type="primary", key="fp_verify_code")
        with c2:
            resend = st.button("Resend code", key="fp_resend_code")
        with c3:
            if st.button("← Back to login", key="fp_cancel_2"):
                _cancel()
        if verify:
            if not code.strip():
                st.error("Enter the verification code.")
            else:
                ok, reason = auth.verify_reset_otp(email, code)
                if ok:
                    st.session_state["fp_step"] = "reset"
                    st.rerun()
                else:
                    st.error(reason)
        if resend:
            ok, reason = auth.request_password_reset(email)
            st.success("A new code has been sent.") if ok else st.error(reason)

    elif step == "reset":
        email = st.session_state.get("fp_email", "")
        st.caption(f"Verified. Set a new password for **{email}** - it takes effect immediately, and "
                   "your previous password will stop working.")
        new_pw = st.text_input("New password *", type="password", key="fp_new_pw")
        confirm_pw = st.text_input("Confirm new password *", type="password", key="fp_confirm_pw")
        c1, c2 = st.columns(2)
        with c1:
            submit = st.button("Reset password", type="primary", key="fp_reset_submit")
        with c2:
            if st.button("← Back to login", key="fp_cancel_3"):
                _cancel()
        if submit:
            pw_errors = auth.password_policy_errors(new_pw)
            if pw_errors:
                st.error("New password must include " + ", ".join(pw_errors) + ".")
            elif new_pw != confirm_pw:
                st.error("Passwords do not match.")
            else:
                auth.complete_password_reset(email, new_pw)
                st.session_state["fp_step"] = "done"
                st.rerun()

    elif step == "done":
        st.success("Your password has been reset. Log in below with your new password - your "
                   "previous password no longer works.")
        if st.button("← Back to login", key="fp_cancel_done"):
            _cancel()


def render_auth_gate():
    """Renders the login/registration/admin-bootstrap UI. Returns True once authenticated."""
    if st.session_state.get("auth_logged_in"):
        return True
    if st.session_state.get("show_forgot_password"):
        render_forgot_password_flow()
        return False
    pending_admins = auth.pending_admin_emails()
    if pending_admins:
        # At least one of the two fixed Admin identities hasn't set a password yet. Show its
        # setup alongside Login/Register (not instead of), so the other Admin - or any already-
        # approved user - can still log in normally in the meantime.
        tab_login, tab_register, tab_admin_setup = st.tabs(["Log in", "Register", "Admin setup"])
        with tab_admin_setup:
            render_admin_bootstrap(pending_admins)
    else:
        tab_login, tab_register = st.tabs(["Log in", "Register"])
    with tab_login:
        render_login_form()
    with tab_register:
        render_registration_form()
    return False




# Performance/Automation/Chaos/API Testing now all have real modules (perf_testing.py,
# automation.py, chaos.py, api_testing.py) - nothing left on the roadmap placeholder list right
# now. Kept as an empty dict (rather than removed) since the placeholder-routing code below and
# the nav-safety-net feature map both key off it, and future roadmap items can just be added here.
PRODUCT_FEATURE_PAGES = {}



def render_byok_fields(key_prefix=""):
    """Renders the AI provider/API key/model picker and writes the choice into the shared
    byok_provider/byok_api_key/byok_model/byok_base_url session_state keys - the single source of
    truth every call_model_text() call site (app.py, chaos.py, automation.py, perf_testing.py,
    api_testing.py) already reads from. Rendered from more than one place in the same run (the
    Settings page, and the mandatory post-login BYOK gate screen) so key_prefix keeps the widget
    keys unique between them; it does not change which session_state keys get written."""
    provider = st.selectbox("AI provider", PROVIDERS,
                             index=PROVIDERS.index(st.session_state.get("byok_provider", PROVIDERS[0])),
                             key=f"{key_prefix}byok_provider_select")
    if provider.startswith("Local LLM"):
        # Ollama runs unauthenticated on localhost by default - no real key to enter. A fixed
        # placeholder is used internally (ai_client.call_model_text, and is_ai_enabled()-style
        # checks elsewhere that just test "is byok_api_key truthy") so every other module keeps
        # working unchanged; nothing secret is actually being stored here.
        api_key = "ollama-local"
        st.caption("No API key needed - this runs against a model server on a machine you (or your "
                   "admin) control, not a cloud provider. See the environment check below.")
    else:
        key_label = {"Anthropic (Claude)": "Anthropic API key", "OpenAI (GPT)": "OpenAI API key",
                     "Gemini (Google)": "Gemini API key"}.get(provider, "API key")
        env_var = {"Anthropic (Claude)": "ANTHROPIC_API_KEY", "OpenAI (GPT)": "OPENAI_API_KEY",
                   "Gemini (Google)": "GEMINI_API_KEY"}.get(provider, "")
        key_help = {"Anthropic (Claude)": "Get a key at console.anthropic.com.",
                    "OpenAI (GPT)": "Get a key at platform.openai.com/api-keys.",
                    "Gemini (Google)": "Get a key at aistudio.google.com/apikey.",
                    "Other (OpenAI-compatible endpoint)": "Use the API key issued by your custom endpoint's provider."
                    }.get(provider, "") + " Stored only in this session's memory, never uploaded or cached anywhere."
        api_key = st.text_input(key_label, type="password",
                                 value=st.session_state.get("byok_api_key") or (os.environ.get(env_var, "") if env_var else ""),
                                 help=key_help, key=f"{key_prefix}byok_api_key_input")

    base_url = st.session_state.get("byok_base_url", "")
    if provider.startswith("Local LLM"):
        base_url = st.text_input(
            "Ollama server address", value=base_url or local_llm.OLLAMA_DEFAULT_BASE_URL,
            help="http://localhost:11434 if Ollama runs on this same machine; otherwise the "
                 "address of a shared Ollama server your team runs elsewhere on your network.",
            key=f"{key_prefix}byok_base_url_input",
        )
        pulled_now = local_llm.check_ollama_reachable(base_url)[1]
        model_options = sorted(set(pulled_now) | {m[0] for m in local_llm.SUGGESTED_MODELS})
        current_model = st.session_state.get("byok_model") or local_llm.DEFAULT_MODEL
        if current_model not in model_options:
            model_options = [current_model] + model_options
        model = st.selectbox(
            "Model", model_options, index=model_options.index(current_model),
            help="Models already pulled on that server are listed first alongside common suggestions - "
                 "pick any tag Ollama supports, pulled or not; the check below offers to pull it if needed.",
            key=f"{key_prefix}byok_model_select")
        local_llm.render_ollama_setup(base_url, model, key_prefix=key_prefix)
    elif provider.startswith("Other"):
        base_url = st.text_input(
            "Base URL", value=base_url, placeholder="e.g. https://api.together.xyz/v1",
            help="Any OpenAI-compatible /v1 endpoint - Together.ai, Groq, Fireworks, Azure OpenAI, "
                 "a self-hosted vLLM server, etc.",
            key=f"{key_prefix}byok_base_url_input",
        )
        model = st.text_input("Model name", value=st.session_state.get("byok_model", ""),
                               placeholder="e.g. meta-llama/Llama-3.3-70B-Instruct-Turbo",
                               key=f"{key_prefix}byok_model_input")
    else:
        models = {"Anthropic (Claude)": ANTHROPIC_MODELS, "Gemini (Google)": GEMINI_MODELS}.get(provider, OPENAI_MODELS)
        default_model = st.session_state.get("byok_model") if st.session_state.get("byok_model") in models else models[0]
        model = st.selectbox("Model", models, index=models.index(default_model), key=f"{key_prefix}byok_model_select")

    st.session_state["byok_provider"] = provider
    st.session_state["byok_api_key"] = api_key
    st.session_state["byok_model"] = model
    st.session_state["byok_base_url"] = base_url
    return provider, api_key, model


def render_change_password_form():
    st.caption("Changing your password takes effect immediately - at the database and the "
               "authentication service - with no admin approval needed. You'll need your new "
               "password next time you log in; the old one stops working right away.")
    current_pw = st.text_input("Current password *", type="password", key="chpw_current")
    new_pw = st.text_input("New password *", type="password", key="chpw_new")
    confirm_pw = st.text_input("Confirm new password *", type="password", key="chpw_confirm")
    if st.button("Change password", type="primary", key="chpw_submit"):
        email = st.session_state.get("auth_email", "")
        user = auth.get_user_by_email(email)
        if not user or not auth.verify_password(current_pw, user["password_hash"]):
            auth.log_event(email, "change_password_failed", email, "Incorrect current password.")
            st.error("Current password is incorrect.")
            return
        pw_errors = auth.password_policy_errors(new_pw)
        if pw_errors:
            st.error("New password must include " + ", ".join(pw_errors) + ".")
            return
        if new_pw != confirm_pw:
            st.error("New password and confirmation do not match.")
            return
        if auth.verify_password(new_pw, user["password_hash"]):
            st.error("New password must be different from your current password.")
            return
        auth.change_password(email, new_pw)
        auth.log_event(email, "change_password_success", email, "")
        st.success("Password changed. Your old password no longer works - use the new one next time you log in.")


SETTINGS_TABS_KEY = "settings_tabs_widget"
SETTINGS_TAB_BYOK = "AI Provider (BYOK)"


def render_settings_page():
    st.markdown('<div class="tcs-section tcs-page-title">⚙️ Settings</div>', unsafe_allow_html=True)
    # A key on the tabs widget lets the top toolbar's "Configure your BYOK" reminder jump straight
    # to this specific tab (by setting st.session_state[SETTINGS_TABS_KEY] before this page runs),
    # instead of just landing on Settings and leaving the user to click the tab themselves. The
    # `key=` argument to st.tabs() only exists in fairly recent Streamlit releases (newer than the
    # >=1.35 floor this app otherwise targets) - older installs raise TypeError on it. Try the
    # richer version first and fall back to a plain, keyless st.tabs() if it's not supported, so
    # this page works either way; on an older Streamlit, the toolbar reminder still gets you to
    # Settings, it just can't force this specific sub-tab open for you.
    try:
        tab_byok, tab_password = st.tabs([SETTINGS_TAB_BYOK, "Change Password"], key=SETTINGS_TABS_KEY)
    except TypeError:
        tab_byok, tab_password = st.tabs([SETTINGS_TAB_BYOK, "Change Password"])
    with tab_byok:
        st.caption("Bring your own API key. It's used only for this session's requests to your chosen "
                   "provider, never written to disk or cached anywhere, and is wiped immediately on logout.")
        provider, api_key, model = render_byok_fields(key_prefix="settings_")
        if api_key:
            st.success(f"Active for this session: {provider} · {model}")
        else:
            st.warning("Add an API key above to enable Generate Testcase.")
    with tab_password:
        render_change_password_form()


def render_project_bar():
    """Mandatory top-of-page workspace selector, shown once per login right after the BYOK gate
    and before the rest of the app. Every Project belongs to an organization (the domain of its
    owner's email) and is owned by whoever created it:
      - an ordinary user only ever sees/generates into the projects THEY created
      - an organization super-user (auth_is_org_super) sees every project in their OWN
        organization, created by anyone
      - a global Admin (auth_role == "admin") sees every project across every organization
    Selecting a project sets active_project_id/name/dir/owner in session_state - Generate
    Testcase, AI vs Human, and Reports all read active_project_dir instead of a free-typed folder
    path, which is what actually guarantees one organization's/user's data can never land inside
    another's: the storage path is Scout-managed (auth.create_project), never user-typed.

    Styled as a slim, single-row top toolbar, FIXED in place (position:fixed, pinned to the
    viewport - see v5.9.4 notes in the CSS below for why this replaced position:sticky) so it stays
    visible while the page content underneath scrolls, with an indigo tint matching the Scout brand
    color (not plain white) so it
    reads as a distinct, persistent menu bar rather than part of the scrolling page. It also now
    carries three things that used to live elsewhere: a small flashing "Configure your BYOK"
    reminder (replacing a mid-page warning that used to appear once a feature was selected), a
    Settings shortcut (moved out of the left sidebar), and the logged-in user's own profile menu
    - avatar/initial, login details, and Log out - on the far right (also moved out of the
    sidebar). Streamlit has no hover-triggered popover, so the profile menu opens on click rather
    than hover; that's the closest equivalent this framework supports."""
    st.markdown(
        """<style>
        /* v5.9.4: switched the previous CSS "sticky" positioning approach to position:fixed
           !important, pinned to the viewport regardless of how the page underneath scrolls -
           mirrors the one CSS pattern in this codebase already confirmed working in a real
           browser: .st-key-book_appt_wrap in ui_theme.py, which also uses position:fixed
           !important.

           v5.9.5 tried to compensate for the fixed toolbar taking space out of normal flow by
           overriding Streamlit's own block-container padding-top via CSS (targeting both known
           names Streamlit has used for that container across releases). Reported again, in a real
           browser, as still not working - the page's own title still scrolled up and over the
           toolbar. Rather than guess at a THIRD container name/selector, v5.9.6 stops depending on
           matching Streamlit's internal container naming at all: instead of a CSS override on an
           ancestor, a plain, ordinary spacer element (see .pb-scroll-spacer, rendered as real
           content right after this toolbar, not as CSS on some container) pushes whatever comes
           next - the page's own title included - down by a fixed, safe amount. A real element in
           normal document flow behaves the same regardless of what Streamlit calls its wrapping
           container in any given release, which a CSS selector targeting that container by name
           cannot guarantee.

           2) The toolbar was made full-viewport-width (left:0) behind the sidebar, on the
           assumption the sidebar's own opaque background would simply paint over the unused
           overlap - instead, the toolbar's actual CONTENT (the "Project:" label, the dropdown)
           also started at that same left:0 edge, so a real chunk of it rendered hidden underneath
           the sidebar rather than stopping short of it, which is what cut the project dropdown's
           text off in the screenshot. Fixed by reserving left padding equal to Streamlit's default
           sidebar width (21rem) so the toolbar's actual content starts right where the sidebar
           ends under default conditions; the full-bleed background + sidebar z-index above it
           stays on as a safety net, so if the sidebar is manually resized wider than the default,
           content still won't render UNDER it and get hidden - the toolbar's start point just
           won't perfectly hug a non-default sidebar width. Streamlit's sidebar can also be fully
           collapsed via its own "<<" control; there is no reliable CSS-only way to detect that
           from this toolbar (no JS execution here), so a collapsed sidebar leaves a fixed 21rem gap
           on the left rather than the toolbar reclaiming that space - a real, disclosed tradeoff,
           not something silently left broken. */
        div[data-testid="stMainBlockContainer"],
        div[data-testid="stAppViewContainer"] .main .block-container {
            overflow:visible !important;
        }
        .pb-scroll-spacer { height:4.5rem; width:100%; }
        div.st-key-project_bar_wrap {
            position:fixed !important; top:2rem !important; left:0 !important; right:0 !important;
            z-index:100 !important;
            background:#A5B4FC !important; border-bottom:1px solid #818CF8;
            padding:0.45rem 1.25rem 0.5rem calc(21rem + 1.25rem) !important; margin:0 !important;
            box-shadow:0 1px 4px rgba(30,27,75,0.12);
        }
        /* Safety net only (see note 2 above) - the sidebar's own opaque background paints over
           anything that still ends up underneath it (e.g. a manually widened sidebar), so nothing
           ever renders visibly cut off even in that non-default case. */
        section[data-testid="stSidebar"] { z-index:1000 !important; }
        /* Defensive: counter any overflow:hidden Streamlit's own column wrapper may set, which
           combined with white-space:nowrap below was very likely why "Project:" was rendering
           visibly cut off (nowrap forces one line, but a clipping ancestor still crops it rather
           than letting it show in full) rather than actually wrapping. */
        div.st-key-project_bar_wrap div[data-testid="column"] { overflow:visible !important; }
        div.st-key-project_bar_wrap [data-testid="stSelectbox"] label { display:none; }
        div.st-key-project_bar_wrap [data-baseweb="select"] > div {
            border-color:var(--scout-border) !important; background:#FFFFFF;
        }
        div.st-key-project_bar_wrap .stButton button,
        div.st-key-project_bar_wrap [data-baseweb="select"] > div > div {
            white-space:nowrap !important;
        }
        .pb-label { padding-top:0.5rem; font-weight:700; white-space:nowrap; overflow:visible; }
        .pb-org-badge {
            display:inline-flex; align-items:center; gap:6px; padding:5px 12px;
            border-radius:999px; background:#ECFDF5; color:#166534; font-size:12.5px;
            font-weight:600; white-space:nowrap; margin-top:0.35rem;
        }
        .pb-org-badge-dot { width:7px; height:7px; border-radius:50%; background:#10B981; flex-shrink:0; }
        div.st-key-project_bar_wrap div.st-key-pb_byok_warn_wrap { margin-top:0.15rem; }
        div.st-key-project_bar_wrap div.st-key-pb_byok_warn_wrap button {
            background:transparent !important; border:none !important; box-shadow:none !important;
            color:#B45309 !important; font-size:11.5px !important; font-weight:700 !important;
            padding:0.3rem 0.2rem !important; white-space:nowrap !important;
            animation:pb-byok-flash 1.3s ease-in-out infinite;
        }
        @keyframes pb-byok-flash { 0%, 100% { opacity:1; } 50% { opacity:0.35; } }
        div.st-key-project_bar_wrap div[data-testid="stPopover"] button,
        div.st-key-project_bar_wrap div.st-key-pb_settings_btn button {
            border-radius:999px !important; padding:0.35rem 0.6rem !important;
        }
        </style>""",
        unsafe_allow_html=True,
    )
    my_email = st.session_state["auth_email"]
    my_role = st.session_state["auth_role"]
    domain = st.session_state.get("auth_domain") or auth.get_user_domain(my_email)
    user_ctx = {"email": my_email, "role": my_role,
                "is_org_super": st.session_state.get("auth_is_org_super", False), "domain": domain}
    visible = auth.list_visible_projects(user_ctx)

    with st.container(key="project_bar_wrap"):
        if not visible:
            # Nobody in scope (for an ordinary user: just them; for a super-user/admin: their
            # whole visible scope) has a project yet - prompt to create the first one inline
            # rather than showing an empty/broken dropdown.
            st.markdown(f"**Welcome to Scout.** Create your first project to get started "
                        f"(organization: **{domain or '(none)'}**).")
            pc1, pc2 = st.columns([3, 1])
            with pc1:
                first_name = st.text_input("Project name", key="first_project_name",
                                            label_visibility="collapsed", placeholder="Project name")
            with pc2:
                if st.button("Create project", type="primary", key="create_first_project"):
                    ok, msg, _proj = auth.create_project(my_email, first_name)
                    if ok:
                        st.rerun()
                    else:
                        st.error(msg)
            # Hard-stop here, same as the auth gate and BYOK gate above: with no project yet,
            # there's no isolated storage folder to generate anything into - every other page
            # would otherwise silently fall back to a shared, unscoped folder, which is exactly
            # the isolation hole this whole feature exists to close.
            st.stop()
            return  # belt-and-suspenders: st.stop() doesn't halt execution outside a real
                    # Streamlit script run (e.g. a bare `import app`), so this guards the
                    # ids[0] lookup below from ever running against an empty list.

        def _label(p):
            return p["name"] if p["owner_email"] == my_email else f"{p['name']}  ·  {p['owner_email']}"

        ids = [p["id"] for p in visible]
        active_id = st.session_state.get("active_project_id")
        if active_id not in ids:
            active_id = ids[0]

        # bc1 was 0.4 - visibly too narrow for "Project:" in bold, which combined with
        # white-space:nowrap is what caused it to render clipped ("Projec") rather than wrapped.
        # Widened here; bc6 is an unused spacer so the extra width comes out of it, not any
        # element actually shown.
        bc1, bc2, bc3, bc4, bc5, bc6, bc7, bc8 = st.columns(
            [0.85, 1.7, 0.95, 1.2, 1.4, 1.4, 0.5, 0.55]
        )
        with bc1:
            st.markdown('<div class="pb-label">Project:</div>', unsafe_allow_html=True)
        with bc2:
            picked_idx = st.selectbox(
                "Project", range(len(visible)), index=ids.index(active_id),
                format_func=lambda i: _label(visible[i]), key="project_picker",
                label_visibility="collapsed",
            )
            st.session_state["active_project_id"] = visible[picked_idx]["id"]
        with bc3:
            st.markdown(
                f"""<div class="pb-org-badge"><span class="pb-org-badge-dot"></span>
                {domain or 'no organization'}</div>""",
                unsafe_allow_html=True,
            )
        with bc4:
            if st.button("+ New project", key="open_create_project", width="stretch"):
                st.session_state["show_create_project"] = not st.session_state.get("show_create_project", False)
        with bc5:
            # Small, flashing, CLICKABLE reminder that replaces the old mid-page "No AI provider
            # is configured yet" warning - visible on every page, not just Generate Testcase, and
            # gone entirely once a BYOK key is set (checked directly from session_state, the same
            # place Settings itself reads/writes it). Clicking it jumps straight to Settings' own
            # "AI Provider (BYOK)" tab, not just the Settings page in general.
            if not st.session_state.get("byok_api_key"):
                with st.container(key="pb_byok_warn_wrap"):
                    if st.button("⚠️ Configure your BYOK", key="pb_byok_warn_btn"):
                        st.session_state["nav_choice"] = "settings"
                        st.session_state[SETTINGS_TABS_KEY] = SETTINGS_TAB_BYOK
                        st.rerun()
        with bc7:
            _settings_active = st.session_state.get("nav_choice") == "settings"
            with st.container(key="pb_settings_btn"):
                if st.button("⚙️", key="topbar_settings_btn", help="Settings",
                             type="primary" if _settings_active else "secondary"):
                    st.session_state["nav_choice"] = "settings"
                    st.rerun()
        with bc8:
            _name = st.session_state.get("auth_full_name") or my_email
            _login_time = st.session_state.get("login_time")
            _login_time_str = _login_time.strftime("%b %d, %Y · %H:%M") if _login_time else "this session"
            _avatar_initial = (_name or "?").strip()[:1].upper() or "?"
            # A generic person icon, not the name's initial - a clearer "this is your account
            # menu" affordance than a single letter.
            with st.popover("\U0001F9D1", help="Your account"):
                st.markdown(
                    f"""<div class="sb-user-card" style="margin:0;">
                    <div class="sb-avatar">{_avatar_initial}</div>
                    <div class="sb-user-meta">
                        <div class="sb-welcome">{_name}</div>
                        <div class="sb-email">{my_email}</div>
                        <div class="sb-role-badge">{(my_role or '').capitalize()}</div>
                        <div class="sb-login-time">Since {_login_time_str}</div>
                    </div></div>""",
                    unsafe_allow_html=True,
                )
                st.divider()
                if st.button("Log out", key="topbar_logout_btn", width="stretch"):
                    auth.log_event(my_email, "logout", my_email, "")
                    # Full clear (not just the auth_* keys) so the next login on this browser
                    # tab never sees generated test cases / knowledge graph / traceability data
                    # left over from whoever was logged in before - each login starts clean.
                    st.session_state.clear()
                    st.session_state["flash_message"] = ("info", "You have been logged out.")
                    st.rerun()

        if st.session_state.get("show_create_project"):
            nc1, nc2, nc3 = st.columns([3, 1, 1])
            with nc1:
                new_name = st.text_input("New project name", key="new_project_name",
                                          label_visibility="collapsed", placeholder="New project name")
            with nc2:
                if st.button("Create", type="primary", key="confirm_create_project", width="stretch"):
                    ok, msg, proj = auth.create_project(my_email, new_name)
                    if ok:
                        st.session_state["show_create_project"] = False
                        st.session_state["active_project_id"] = proj["id"]
                        st.rerun()
                    else:
                        st.error(msg)
            with nc3:
                if st.button("Cancel", key="cancel_create_project", width="stretch"):
                    st.session_state["show_create_project"] = False
                    st.rerun()

    # v5.9.6: a real, ordinary block element - not a CSS padding override on some named ancestor -
    # that pushes every page's own content (titles included) down far enough to actually clear the
    # fixed toolbar above it, regardless of what Streamlit calls its wrapping container in any given
    # release. Sized for the toolbar's normal-height state; while the "+ New project" panel is open
    # the toolbar grows taller than this accounts for, so that specific, brief, self-dismissing state
    # can still slightly overlap - a real, disclosed tradeoff, not something silently left broken.
    st.markdown('<div class="pb-scroll-spacer"></div>', unsafe_allow_html=True)

    active = auth.get_project_by_id(st.session_state["active_project_id"])
    st.session_state["active_project_name"] = active["name"]
    st.session_state["active_project_dir"] = active["storage_path"]
    st.session_state["active_project_owner"] = active["owner_email"]


# One card per module, shown on the Welcome page's feature overview - every module Scout ships,
# regardless of what this particular account happens to be entitled to (it's a tour of the whole
# product, not a personalized nav list - the sidebar and top toolbar already handle that).
WELCOME_FEATURE_CARDS = [
    ("\U0001F9EA", "Generate Testcase", "Turn requirement docs, diagrams, Figma exports, and "
     "source code into categorized, exportable test cases."),
    ("\U0001F5FA", "Mind Maps", "An auto-generated visual map of how requirements and features connect."),
    ("\U0001F517", "Traceability Matrix", "Requirement-level coverage mapping, generated alongside your test cases."),
    ("\U0001F465", "AI vs Human", "Compare an AI-generated test suite against your team's manually written one."),
    ("\U0001F50C", "API Testing", "Design and run API test suites with assertions and environments."),
    ("⚡", "Performance Testing", "Load-test your application and review response-time/throughput metrics."),
    ("\U0001F916", "Automation Testing", "Playwright-powered web automation, plus mobile automation via device clouds."),
    ("\U0001F300", "Chaos Testing", "Run industry-standard resiliency experiments against your systems."),
    ("\U0001F6E1️", "Light Security Scan", "Passive OWASP-style checks - no exploitation, safe to run anywhere."),
    ("\U0001F4CA", "Dashboard", "Your own usage summary, or an organization-wide view if you're an Admin."),
    ("\U0001F41B", "Bug Reporting", "Log and track issues you find while testing."),
    ("\U0001F4DD", "Feedback Survey", "Tell the Scout team what's working and what isn't."),
]


def render_welcome_page():
    """The page the Scout brand mark/icon in the sidebar now takes you "home" to, from anywhere
    in the app - a proper landing/welcome screen (feature tour + quick actions) instead of
    dropping straight back into Generate Testcase. Available to every role; nothing here is
    gated by entitlement, since it's an overview of the whole product, not a personalized nav."""
    _name = (st.session_state.get("auth_full_name") or st.session_state.get("auth_email") or "").split(" ")[0]
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F44B Welcome to Scout</div>',
                unsafe_allow_html=True)
    st.markdown(
        f"""<div style="background:linear-gradient(135deg,#EEF2FF 0%,#F5F3FF 100%);
        border:1px solid #C7D2FE; border-radius:14px; padding:1.1rem 1.4rem; margin-bottom:1.1rem;">
        <div style="font-size:16px; font-weight:700; color:#0F172A;">Hi {_name or 'there'} \U0001F44B</div>
        <div style="font-size:13.5px; color:#475569; margin-top:0.3rem;">
        Scout turns your requirement docs, diagrams, Figma exports, and source code into
        AI-generated test cases, mind maps, and traceability matrices - with your choice of AI
        provider (BYOK). Here's a quick overview of everything it can do, and a few shortcuts to
        get you moving.</div></div>""",
        unsafe_allow_html=True,
    )

    st.markdown("**Quick actions**")
    qa1, qa2, qa3 = st.columns(3)
    with qa1:
        with st.container(border=True):
            st.markdown("**\U0001F4D8 Quick User Guide**")
            st.caption("Read the admin-maintained guide to every module.")
            if st.button("Open User Guide", key="welcome_open_guide", width="stretch"):
                st.session_state["nav_choice"] = "user_guide"
                st.rerun()
    with qa2:
        with st.container(border=True):
            st.markdown("**\U0001F511 Setup BYOK**")
            st.caption("Add your own AI provider API key in Settings.")
            if st.button("Open Settings", key="welcome_open_settings", width="stretch"):
                st.session_state["nav_choice"] = "settings"
                st.rerun()
    with qa3:
        with st.container(border=True):
            st.markdown("**\U0001F9ED Quick Tour**")
            st.caption("A 5-step walkthrough of a typical Scout session.")
            if st.button("Show me around", key="welcome_show_tour", width="stretch"):
                st.session_state["show_welcome_tour"] = not st.session_state.get("show_welcome_tour", False)

    if st.session_state.get("show_welcome_tour"):
        st.markdown('<div class="tcs-section">Quick tour</div>', unsafe_allow_html=True)
        tour_steps = [
            ("1\U0000FE0F\U000020E3", "Create (or pick) a project",
             "Every organization/user gets their own isolated Project workspace - use the "
             "**Project** picker in the top toolbar."),
            ("2\U0000FE0F\U000020E3", "Add your AI provider (optional)",
             "Use the \U0001F511 shortcut in the top toolbar, or **Settings**, to add a BYOK key - "
             "Anthropic, OpenAI, Gemini, or any OpenAI-compatible endpoint."),
            ("3\U0000FE0F\U000020E3", "Upload your source material",
             "Go to **Generate Testcase** and upload BRD/FRD/TRD docs, diagrams, Figma exports, "
             "or source code."),
            ("4\U0000FE0F\U000020E3", "Generate & review",
             "Scout produces categorized test cases, a mind map, and a traceability matrix - "
             "review them right on the page."),
            ("5\U0000FE0F\U000020E3", "Export & explore further",
             "Download the versioned Excel workbook, revisit past exports under **Report**, or "
             "try AI vs Human, API/Performance/Automation/Chaos Testing, and more."),
        ]
        for icon, title, desc in tour_steps:
            tc1, tc2 = st.columns([0.06, 0.94])
            with tc1:
                st.markdown(f"<div style='font-size:20px;'>{icon}</div>", unsafe_allow_html=True)
            with tc2:
                st.markdown(f"**{title}**")
                st.caption(desc)

    st.markdown('<div class="tcs-section">What Scout can do</div>', unsafe_allow_html=True)
    for row_start in range(0, len(WELCOME_FEATURE_CARDS), 3):
        row = WELCOME_FEATURE_CARDS[row_start:row_start + 3]
        cols = st.columns(3)
        for col, (icon, title, desc) in zip(cols, row):
            with col:
                with st.container(border=True):
                    st.markdown(f"<div style='font-size:22px;'>{icon}</div>", unsafe_allow_html=True)
                    st.markdown(f"**{title}**")
                    st.caption(desc)


def render_placeholder_page(nav_key):
    label, icon = PRODUCT_FEATURE_PAGES[nav_key]
    st.markdown(f'<div class="tcs-section tcs-page-title">{icon} {label}</div>', unsafe_allow_html=True)
    st.info(f"{label} is on the roadmap and isn't available in this version of Scout yet. "
            "Check back in a future release.")


HVA_BATCH_SIZE = 60  # keeps each comparison call's expected output small enough to avoid truncation

HVA_BATCH_SYSTEM_PROMPT = """You are a senior QA lead comparing a SUBSET of manually-authored test
cases (written by a Business Analyst / Tester) against the FULL list of AI (Scout)-generated test
cases for the same feature or requirements. Judge EVERY manual item in this batch - don't skip any,
and don't summarize/sample; go through the batch exhaustively one by one.

Return ONE JSON object only - no markdown fences, no commentary before or after - with exactly this
shape:

{
  "matched": [{"manual_ref": "<the manual item, copied verbatim from this batch>",
               "scout_ref": "<the corresponding Scout item, copied verbatim from the SCOUT list>",
               "topic": "<short label for what it covers>",
               "category": "<best-guess category for this manual item>"}],
  "missing_from_scout": [{"manual_ref": "<the manual item, copied verbatim from this batch>",
                            "topic": "<short label for what it covers>",
                            "category": "<best-guess category for this manual item>"}]
}

Rules:
- Every manual item in this batch must appear in exactly one of the two arrays above.
- "scout_ref" must be copied verbatim from the SCOUT list provided so it can be matched back up -
  never paraphrase it.
- category should be one of: Functional, Positive, Negative, UI/UX, Security, Performance,
  Regression, Boundary Value, Edge Scenario, Validations, Other.
- Base every judgment only on the text actually provided below - never invent details not present.
Produce the JSON now."""

HVA_GAP_ENRICH_SYSTEM_PROMPT = """You are a senior QA lead. Below is a list of Scout (AI)-generated
test cases that were determined to have NO corresponding entry in a team's manually-written test
suite - real coverage gaps. For EACH item, add a qualitative risk assessment.

Return ONLY a JSON array (no markdown fences, no prose) with one object per input item, in the
SAME ORDER as given, each with exactly:
{"why_it_matters": "<1 sentence on why this scenario matters>",
 "potential_impact": "<qualitative description of what could go wrong in production if this ships "
                      "untested - never a dollar figure>",
 "severity": "High|Medium|Low"}
Produce the JSON array now, one object per input item, in order."""

HVA_SYNTHESIS_SYSTEM_PROMPT = """You are a senior QA lead. You are given aggregate statistics from
a completed comparison between a manually-written test suite and an AI (Scout)-generated one -
NOT the raw test case lists themselves (they were too large to include directly). Using only these
statistics, write a short synthesis.

Return ONLY a JSON object (no markdown fences, no prose) with exactly:
{"anomalies": ["<short note on any notable imbalance, e.g. a category with heavy manual coverage "
               "but almost no Scout overlap, or vice versa>"],
 "drift_summary": "<1-2 sentences on how much the two sets diverge overall, referencing the "
                   "actual numbers given>",
 "suggestions": ["<specific, actionable recommendation for what to add to the manual suite, based "
                 "on the categories/modules with the largest gaps>"]}
Produce the JSON now."""


def parse_manual_testcases(uploaded_file):
    """Best-effort extraction of one test-case description per row/paragraph from a manually
    authored file. Returns (items, error_message)."""
    name = uploaded_file.name
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    try:
        if ext in ("xlsx", "xls"):
            df = pd.read_excel(uploaded_file)
        elif ext == "csv":
            df = pd.read_csv(uploaded_file)
        elif ext == "docx":
            kind, parsed = classify_and_parse(uploaded_file, "Manual test cases")
            text = parsed if kind == "text" else ""
            items = [ln.strip("-• \t") for ln in text.splitlines() if len(ln.strip()) > 8]
            return (items or None), (None if items else "No usable lines found in this document.")
        else:
            return None, "Unsupported file type. Please upload .xlsx, .xls, .csv, or .docx."
    except Exception as e:
        return None, f"Couldn't read this file: {e}"

    if df.empty:
        return None, "The uploaded file has no rows."
    title_col = None
    for cand in ["title", "test case", "testcase", "scenario", "description", "summary", "steps"]:
        for c in df.columns:
            if cand in str(c).lower():
                title_col = c
                break
        if title_col:
            break
    if not title_col:
        text_cols = [c for c in df.columns if df[c].dtype == object]
        title_col = text_cols[0] if text_cols else df.columns[0]
    items = [str(v).strip() for v in df[title_col].dropna().tolist() if str(v).strip()]
    return (items or None), (None if items else f"No usable text found in column '{title_col}'.")


def _run_hva_comparison_job(job, manual_items, scout_rows, provider, api_key, model, auth_email):
    """Background-thread worker for the AI vs Human Compare button (see bg_jobs.py) - the exact
    batched compare -> resolve -> gap-enrich -> coverage-tally -> synthesis flow, just reporting
    progress/results through `job` instead of calling st.* directly (only the main thread may)."""
    messages = job["messages"]
    scout_lines = [f"[{r.get('category', '')}] {r.get('title') or r.get('scenario', '')}"
                    for r in scout_rows]
    scout_listing = "\n".join(f"- {line}" for line in scout_lines)

    n_batches = -(-len(manual_items) // HVA_BATCH_SIZE)  # ceil division
    matched_raw, missing_scout_raw, failed_batches = [], [], 0
    for i in range(n_batches):
        batch = manual_items[i * HVA_BATCH_SIZE:(i + 1) * HVA_BATCH_SIZE]
        manual_listing = "\n".join(f"- {m}" for m in batch)
        job["progress"] = i / n_batches
        job["note"] = f"Comparing batch {i + 1}/{n_batches}..."
        try:
            raw = call_model_text(
                provider, api_key, model, HVA_BATCH_SYSTEM_PROMPT,
                [{"type": "text", "text": f"MANUAL TEST CASES IN THIS BATCH ({len(batch)}):\n"
                                           f"{manual_listing}\n\n"
                                           f"FULL SCOUT-GENERATED TEST CASE LIST "
                                           f"({len(scout_rows)}):\n{scout_listing}"}],
            )
            batch_result = extract_json_object(raw)
            if batch_result:
                matched_raw.extend(batch_result.get("matched", []))
                missing_scout_raw.extend(batch_result.get("missing_from_scout", []))
            else:
                failed_batches += 1
        except Exception:
            failed_batches += 1
    job["note"] = "Resolving matches..."

    # Resolve each "scout_ref" text back to its original scout row index (exact match first,
    # then a fuzzy fallback for minor paraphrasing) so gaps can be computed against the FULL
    # scout list rather than trusting the model to track that itself across many batch calls.
    line_to_idx = {line: idx for idx, line in enumerate(scout_lines)}
    matched_scout_idx = set()
    matched = []
    for m in matched_raw:
        ref = (m.get("scout_ref") or "").strip()
        idx = line_to_idx.get(ref)
        if idx is None and ref:
            close = difflib.get_close_matches(ref, scout_lines, n=1, cutoff=0.5)
            if close:
                idx = line_to_idx.get(close[0])
        if idx is not None:
            matched_scout_idx.add(idx)
            m = dict(m)
            m["_scout_idx"] = idx
        matched.append(m)

    missing_from_manual_rows = [scout_rows[idx] for idx in range(len(scout_rows))
                                 if idx not in matched_scout_idx]

    if failed_batches:
        messages.append(("warning", f"{failed_batches}/{n_batches} comparison batch(es) didn't return a "
                                     f"usable response and were skipped - counts below may be a slight "
                                     f"undercount. Try again if this looks off."))

    # Enrich the true gaps (Scout items with no manual match anywhere) with a qualitative risk
    # assessment, batched the same way so this stays reliable even for large gap counts.
    missing_from_manual = []
    if missing_from_manual_rows:
        enrich_batch_size = 40
        n_enrich_batches = -(-len(missing_from_manual_rows) // enrich_batch_size)
        for i in range(n_enrich_batches):
            job["note"] = f"Assessing coverage gaps ({i + 1}/{n_enrich_batches})..."
            batch = missing_from_manual_rows[i * enrich_batch_size:(i + 1) * enrich_batch_size]
            listing = "\n".join(
                f"{j+1}. [{r.get('category', '')} / {r.get('module', 'Unspecified')}] "
                f"{r.get('title') or r.get('scenario', '')} - expected: {r.get('expected', '')}"
                for j, r in enumerate(batch)
            )
            try:
                raw = call_model_text(provider, api_key, model, HVA_GAP_ENRICH_SYSTEM_PROMPT,
                                       [{"type": "text", "text": listing}])
                enrichments = extract_json_array(raw) or []
            except Exception:
                enrichments = []
            for j, r in enumerate(batch):
                e = enrichments[j] if j < len(enrichments) else {}
                missing_from_manual.append({
                    "scout_ref": f"[{r.get('category', '')}] {r.get('title') or r.get('scenario', '')}",
                    "topic": r.get('title') or r.get('scenario', ''),
                    "category": r.get('category', ''),
                    "module": r.get('module', 'Unspecified'),
                    "why_it_matters": e.get("why_it_matters", ""),
                    "potential_impact": e.get("potential_impact", ""),
                    "severity": e.get("severity", "Medium"),
                })

    # Coverage by category/module is computed directly from the resolved data rather than asked
    # of the model - the scout side has real ground-truth category/module tags already, so
    # tallying them in Python is both cheaper and more accurate, and can't be thrown off by
    # truncation regardless of dataset size.
    cov_by_cat, cov_by_module = {}, {}
    for idx, r in enumerate(scout_rows):
        cat = r.get("category", "Unspecified") or "Unspecified"
        mod = r.get("module", "Unspecified") or "Unspecified"
        covered = idx in matched_scout_idx
        cov_by_cat.setdefault(cat, {"matched": 0, "gap": 0})
        cov_by_cat[cat]["matched" if covered else "gap"] += 1
        cov_by_module.setdefault(mod, {"matched": 0, "gap": 0})
        cov_by_module[mod]["matched" if covered else "gap"] += 1

    job["note"] = "Summarizing..."
    synth = {}
    try:
        stats_text = (
            f"Total manual items: {len(manual_items)}. Total Scout items: {len(scout_rows)}.\n"
            f"Matched (covered by both): {len(matched)}.\n"
            f"Missing from manual suite (Scout-only gaps): {len(missing_from_manual)}.\n"
            f"Manual-only (Scout didn't cover): {len(missing_scout_raw)}.\n"
            f"Coverage by category (matched vs gap): {cov_by_cat}\n"
            f"Coverage by module (matched vs gap): {cov_by_module}\n"
            f"Sample gap topics: "
            + "; ".join(r.get("title") or r.get("scenario", "") for r in missing_from_manual_rows[:25])
        )
        raw = call_model_text(provider, api_key, model, HVA_SYNTHESIS_SYSTEM_PROMPT,
                               [{"type": "text", "text": stats_text}])
        synth = extract_json_object(raw) or {}
    except Exception:
        pass

    job["progress"] = 1.0
    job["note"] = "Done."
    job["result"] = {
        "matched": matched,
        "missing_from_manual": missing_from_manual,
        "missing_from_scout": missing_scout_raw,
        "coverage_by_category": cov_by_cat,
        "coverage_by_module": cov_by_module,
        "anomalies": synth.get("anomalies", []),
        "drift_summary": synth.get("drift_summary", ""),
        "suggestions": synth.get("suggestions", []),
    }
    auth.log_usage(auth_email, "hva_compared", f"manual={len(manual_items)} scout={len(scout_rows)}")


def render_hva_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F465 AI vs Human</div>', unsafe_allow_html=True)

    # Comparison runs on a background thread (see bg_jobs.py) so it survives the user switching to
    # another tab mid-run instead of being silently abandoned - the same reasoning as the Generate
    # Testcase page, and even more relevant here now that large suites are compared in several
    # batched calls that take a while.
    _hva_job = bg_jobs.get("hva_job")
    if _hva_job and _hva_job["status"] == "running":
        st.info("Comparison is running in the background - you can safely switch to other tabs; "
                "it'll keep going and the results will be waiting here when you come back.")
        st.progress(_hva_job.get("progress", 0.0), text=_hva_job.get("note", "Working..."))
        bg_jobs.poll_and_rerun()
        return
    elif _hva_job and _hva_job["status"] in ("done", "error"):
        _hva_result, _hva_messages, _hva_err = bg_jobs.finish("hva_job")
        if _hva_err:
            st.error(f"Comparison failed unexpectedly: {_hva_err}")
        elif _hva_result:
            st.session_state["hva_result"] = _hva_result
        bg_jobs.replay_messages(_hva_messages)

    trial = auth.hva_trial_status(auth.get_user_by_email(st.session_state["auth_email"]))
    if trial["expires_at"] and st.session_state["auth_role"] != "admin":
        st.caption(f"Your free-trial access to this feature runs until "
                   f"{trial['expires_at'].strftime('%b %d, %Y %H:%M')}.")
    st.caption("Compare test cases your team wrote by hand against what Scout would generate for "
               "the same requirements - see what's covered, what's missing, and the risk of shipping "
               "the gaps untested.")

    col_manual, col_scout = st.columns(2)

    with col_manual:
        st.markdown("**1. Upload your manually-written test cases** *")
        manual_files = st.file_uploader("Manual test cases (.xlsx, .xls, .csv, or .docx) - you can "
                                         "select multiple files *",
                                         type=["xlsx", "xls", "csv", "docx"], key="hva_manual_upload",
                                         accept_multiple_files=True)
        manual_items = []
        if manual_files:
            for mf in manual_files:
                mf_items, mf_err = parse_manual_testcases(mf)
                if mf_err:
                    st.error(f"{mf.name}: {mf_err}")
                else:
                    manual_items.extend(mf_items)
            if manual_items:
                st.success(f"Found {len(manual_items)} manual test case(s) across "
                           f"{len(manual_files)} file(s).")

    with col_scout:
        st.markdown("**2. Choose the Scout-generated test cases to compare against** *")
        persist_widget("hva_scout_source", "Use test cases already generated this session")
        scout_source = st.radio(
            "Source",
            ["Use test cases already generated this session", "Load from a previous Scout export"],
            key="hva_scout_source",
        )
        save_widget("hva_scout_source")
        scout_rows = None
        if scout_source.startswith("Use test cases"):
            scout_rows = st.session_state.get("rows")
            if scout_rows:
                st.success(f"{len(scout_rows)} Scout-generated test case(s) ready from this session.")
            else:
                st.warning("No test cases generated yet this session.")
                if st.button("Go to Generate Testcase →"):
                    st.session_state["nav_choice"] = "generate_tc"
                    st.rerun()
        else:
            # Scoped to the active Project's own storage folder (set at the top of the page) -
            # not a manually-typed path. That manual path used to let anyone browse to ANY folder
            # on disk, including another user's or organization's, defeating the isolation the
            # Project system exists to provide.
            hva_base_dir = st.session_state.get("active_project_dir")
            st.caption(f"📁 Browsing batches from active project: "
                       f"**{st.session_state.get('active_project_name', '(none)')}**")
            hva_projects = (sorted(d for d in os.listdir(hva_base_dir) if os.path.isdir(os.path.join(hva_base_dir, d)))
                            if hva_base_dir and os.path.isdir(hva_base_dir) else [])
            if hva_projects:
                persist_widget("hva_project_pick", hva_projects[0], valid_values=hva_projects)
                hva_project = st.selectbox("Batch / run", hva_projects, key="hva_project_pick")
                save_widget("hva_project_pick")
                hva_project_dir = os.path.join(hva_base_dir, hva_project)
                hva_versions = sorted(glob.glob(os.path.join(hva_project_dir, "TestCases_v*.xlsx")))
                if hva_versions:
                    _hva_version_opts = [os.path.basename(f) for f in hva_versions]
                    persist_widget("hva_version_pick", _hva_version_opts[0], valid_values=_hva_version_opts)
                    hva_version = st.selectbox("Export version", _hva_version_opts, key="hva_version_pick")
                    save_widget("hva_version_pick")
                    scout_rows, _tm, _cov, _kg = load_previous_export(os.path.join(hva_project_dir, hva_version))
                    st.success(f"{len(scout_rows)} Scout-generated test case(s) loaded from {hva_version}.")
                else:
                    st.warning("No exported versions found in this batch's folder.")
            else:
                st.warning("No generation batches found yet in this project - run a generation "
                           "from Generate Testcase first.")

    ready = bool(manual_items) and bool(scout_rows)
    if st.button("\U0001F50D Compare", type="primary", disabled=not ready):
        provider = st.session_state.get("byok_provider", PROVIDERS[0])
        api_key = st.session_state.get("byok_api_key", "")
        model = st.session_state.get("byok_model") or default_model_for(provider)
        if not api_key:
            st.warning("Add an API key on the Settings page first.")
        else:
            bg_jobs.start("hva_job", _run_hva_comparison_job, manual_items, scout_rows, provider,
                          api_key, model, st.session_state["auth_email"])
            st.rerun()

    result = st.session_state.get("hva_result")
    if not result:
        return

    st.divider()
    matched = result.get("matched", [])
    missing_manual = result.get("missing_from_manual", [])
    missing_scout = result.get("missing_from_scout", [])

    m1, m2, m3 = st.columns(3)
    m1.metric("Covered by both", len(matched))
    m2.metric("Missing from manual suite", len(missing_manual))
    m3.metric("Scout didn't cover (manual-only)", len(missing_scout))

    st.markdown("**Side-by-side coverage**")
    diff_rows = (
        [{"Status": "✅ Matched", "Manual": r.get("manual_ref", ""), "Scout": r.get("scout_ref", ""),
          "Topic": r.get("topic", "")} for r in matched]
        + [{"Status": "⚠️ Missing from manual", "Manual": "", "Scout": r.get("scout_ref", ""),
            "Topic": r.get("topic", "")} for r in missing_manual]
        + [{"Status": "ℹ️ Manual-only", "Manual": r.get("manual_ref", ""), "Scout": "",
            "Topic": r.get("topic", "")} for r in missing_scout]
    )
    if diff_rows:
        st.dataframe(pd.DataFrame(diff_rows), width="stretch", height=360)

    if missing_manual:
        st.markdown("**Impact assessment - gaps in the manual suite**")
        sev_color = {"High": "\U0001F534", "Medium": "\U0001F7E1", "Low": "\U0001F7E2"}
        for gap in missing_manual:
            with st.container(border=True):
                sev = gap.get("severity", "Medium")
                st.write(f"{sev_color.get(sev, '⚪')} **{gap.get('topic', '')}** — severity: {sev}")
                st.caption(gap.get("scout_ref", ""))
                st.write(f"**Why it matters:** {gap.get('why_it_matters', '')}")
                st.write(f"**If this ships untested:** {gap.get('potential_impact', '')}")

    c1, c2 = st.columns(2)
    cov_cat = result.get("coverage_by_category") or {}
    if cov_cat:
        with c1:
            st.markdown("**Coverage by category**")
            df_cov = pd.DataFrame([
                {"Category": cat, "Covered": v.get("matched", 0), "Gap": v.get("gap", 0)}
                for cat, v in cov_cat.items()
            ]).set_index("Category")
            st.bar_chart(df_cov)

    cov_mod = result.get("coverage_by_module") or {}
    if cov_mod:
        with c2:
            st.markdown("**Coverage by module**")
            df_mod = pd.DataFrame([
                {"Module": mod, "Covered": v.get("matched", 0), "Gap": v.get("gap", 0)}
                for mod, v in cov_mod.items()
            ]).set_index("Module")
            st.bar_chart(df_mod)

    if result.get("anomalies"):
        st.markdown("**Anomaly analysis**")
        for a in result["anomalies"]:
            st.write(f"- {a}")

    if result.get("drift_summary"):
        st.info(result["drift_summary"])

    if result.get("suggestions"):
        st.markdown("**Suggestions to incorporate into the manual suite**")
        for s in result["suggestions"]:
            st.write(f"- {s}")

    report_df = pd.DataFrame(diff_rows)
    st.download_button("\U0001F4E5 Download comparison report (CSV)",
                        report_df.to_csv(index=False).encode("utf-8"),
                        file_name="human_vs_ai_comparison.csv", mime="text/csv")






if st.session_state.get("show_demo_form") and not st.session_state.get("auth_logged_in"):
    render_demo_request_form()
    st.stop()

auth_ok = render_auth_gate()
if not auth_ok:
    st.markdown(
        '<div class="auth-footer">By signing in, you agree to your organization\'s acceptable use '
        'policy for this application.</div>',
        unsafe_allow_html=True,
    )
    # Fixed-position (see .st-key-book_appt_wrap CSS) so it always sits pinned at the bottom
    # center of the page, above the version/author footer bar - not wherever it happens to fall
    # in the normal document flow.
    with st.container(key="book_appt_wrap"):
        if st.button("\U0001F4C5 Book an appointment"):
            st.session_state["show_demo_form"] = True
            st.rerun()
    st.stop()

# Mandatory post-login, pre-main-app BYOK screen. Shown exactly once per login (session_state is
# fully cleared on logout, so a fresh login always lacks "byok_gate_done" and lands here first) -
# but PROVIDING keys here is optional: either button clears the flag and proceeds, one just skips
# saving anything first. This is the same session-only byok_provider/byok_api_key/byok_model/
# byok_base_url state the Settings page reads and writes - no separate storage, no change to how
# Settings' BYOK tab behaves.
if not st.session_state.get("byok_gate_done"):
    st.markdown('<div class="tcs-section">\U0001F511 Choose your AI provider</div>', unsafe_allow_html=True)
    st.caption("Pick which AI model powers Scout for you, and supply your own API key. This is "
               "completely optional right now - you can skip it and set it up later from "
               "**Settings > AI Provider (BYOK)** instead.")
    render_byok_fields(key_prefix="gate_")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Provide keys and proceed", type="primary", key="byok_gate_proceed_with_keys"):
            st.session_state["byok_gate_done"] = True
            st.rerun()
    with c2:
        if st.button("Proceed without BYOK", key="byok_gate_skip"):
            st.session_state["byok_gate_done"] = True
            st.rerun()
    st.stop()

render_project_bar()

# v5.9.5: a fresh login should land on the Welcome/home page (built for exactly this purpose -
# quick tour, BYOK setup, feature overview) rather than jumping straight into Generate Testcase.
if "nav_choice" not in st.session_state:
    st.session_state["nav_choice"] = "home"

with st.sidebar:
    _role = st.session_state["auth_role"]
    _name = st.session_state["auth_full_name"] or st.session_state["auth_email"]
    _login_time = st.session_state.get("login_time")
    _login_time_str = _login_time.strftime("%b %d, %Y · %H:%M") if _login_time else "this session"

    # Brand mark at the very top of the sidebar (icon + wordmark), followed immediately by the
    # logged-in user's identity card (avatar initial + name + role pill + email) - both sit above
    # the nav list, per feedback that the account details should read at the top, not the bottom.
    # Only the Log out button stays pinned at the very bottom (see .sb-spacer below).
    #
    # The brand mark also acts as a "home" button: clicking it from anywhere in the app returns to
    # the main landing page (Welcome page).
    #
    # v5.9.4: this used to be a transparent, absolutely-positioned button invisibly layered on top
    # of the visible brand markup, so the icon+wordmark itself looked clickable. That trick cannot
    # be verified by this app's own AppTest checks, which call the button's Python click-handler
    # directly and never test whether a real mouse click on those pixels would actually land on the
    # invisible button underneath - and the user reported (in real use, twice) that clicking the
    # icon did nothing. Rather than keep guessing at CSS alignment blind, this is now a real,
    # directly visible button - it looks like a plain small link under the brand mark instead of
    # being the icon itself, but there is no invisible hit-target to misalign, so the click is
    # guaranteed to work.
    st.markdown(
        """<style>
        div.st-key-sb_brand_wrap .stButton button {
            background:transparent !important; border:none !important; box-shadow:none !important;
            padding:0.15rem 0.2rem !important; margin-top:-4px !important;
            color:var(--scout-primary) !important; font-size:12.5px !important;
            font-weight:600 !important; text-align:left !important; width:100%;
        }
        div.st-key-sb_brand_wrap .stButton button p { font-size:12.5px !important; font-weight:600 !important; }
        div.st-key-sb_brand_wrap .stButton button:hover { text-decoration:underline; }
        </style>""",
        unsafe_allow_html=True,
    )
    with st.container(key="sb_brand_wrap"):
        st.markdown(
            f"""<div class="sb-brand"><span class="sb-brand-icon">{ui_theme.AUTH_ICON_SVG}</span>
            <span class="sb-brand-name">Scout</span></div>""",
            unsafe_allow_html=True,
        )
        if st.button("\U0001F3E0 Home", key="sb_home_btn", help="Back to the Scout welcome page"):
            st.session_state["nav_choice"] = "home"
            st.rerun()

    # The user identity card (avatar/name/email/role/login time) and the Log out button used to
    # live here, at the top and bottom of the sidebar respectively. Both now live in the profile
    # popover on the far right of the top toolbar instead (see render_project_bar()) - the
    # unused _name/_login_time_str locals above are still computed for reference/consistency but
    # no longer rendered in the sidebar itself.
    _sidebar_features = st.session_state.get("auth_features") or set()

    def _nav_button(label, key, icon="", feature_key=None, blink=False):
        entitled = feature_key is None or _role == "admin" or feature_key in _sidebar_features

        if feature_key is None:
            # Ungated nav item (Dashboard, Settings, etc.) - plain button, no status box.
            active = st.session_state["nav_choice"] == key
            if st.button(f"{icon}  {label}".strip(), key=f"nav_{key}", width="stretch",
                         type="primary" if active else "secondary"):
                st.session_state["nav_choice"] = key
                st.rerun()
            return

        # Gated "AI Powered Quality" item - button + status + request control all live inside
        # one tile together, so the request control reads as part of the feature tile. Entitled
        # tiles render with no visible box (border=False) so they look identical to the plain nav
        # items above; only the not-yet-entitled ("off") state keeps a bordered, muted card - the
        # box key still encodes on/off/blink state so CSS can target each case.
        box_state = "on" if entitled else "off"
        box_key = f"navbox_{box_state}{'_blink' if (blink and entitled) else ''}_{key}"
        with st.container(border=(not entitled), key=box_key):
            if entitled:
                active = st.session_state["nav_choice"] == key
                if st.button(f"{icon}  {label}".strip(), key=f"nav_{key}", width="stretch",
                             type="primary" if active else "secondary"):
                    st.session_state["nav_choice"] = key
                    st.rerun()
                return
            # Not entitled: a single button lives inside this same tile - either "Activate"
            # (sends the request to the admin for approval right there) or a disabled "Pending"
            # state if a request is already outstanding. No separate button/caption underneath.
            my_email = st.session_state["auth_email"]
            if auth.has_pending_request(my_email, feature_key):
                st.button(f"{icon}  {label} · Pending".strip(), key=f"nav_{key}", width="stretch", disabled=True)
            else:
                if st.button(f"{icon}  {label} · Activate".strip(), key=f"nav_{key}", width="stretch"):
                    ok, msg = auth.create_feature_request(my_email, feature_key)
                    if ok:
                        auth.log_event(my_email, "feature_requested", my_email, feature_key)
                        st.session_state["flash_message"] = (
                            "success", f"Activation requested for {label}. Your admin has been notified."
                        )
                        st.rerun()
                    else:
                        st.warning(msg)

    # Dashboard is the first nav item, right below the user's own identity card - it's the
    # summary/landing view of everything the account has done, so it reads first, ahead of any
    # individual tool. No section header above it (it isn't part of "AI Powered Quality" or
    # "Operations" below), matching how the brand + user card above it also has no header.
    _nav_button("Dashboard", "dashboard", "\U0001F4CA")

    st.markdown('<div class="sb-nav-header">AI Powered Quality</div>', unsafe_allow_html=True)
    _nav_button("AI vs Human", "human_vs_ai", "\U0001F465", feature_key="hva", blink=True)
    _nav_button("Generate Testcase", "generate_tc", "\U0001F9EA", feature_key="tc")
    _nav_button("Report", "reports", "\U0001F5C3️")
    _nav_button("API Testing", "api_testing", "\U0001F50C", feature_key="api")
    _nav_button("Performance Testing", "perf_testing", "⚡", feature_key="perf_testing")
    _nav_button("Automation Testing", "automation_testing", "\U0001F916", feature_key="automation_testing")
    _nav_button("Chaos Testing", "chaos_testing", "\U0001F300", feature_key="chaos_testing")
    _nav_button("Light Security Scan", "sec_scan", "\U0001F6E1️", feature_key="sec_scan")

    st.markdown('<div class="sb-nav-header">Operations</div>', unsafe_allow_html=True)
    _nav_button("Bug Reporting", "bug_report", "\U0001F41B")
    _nav_button("Billing", "billing", "\U0001F4B3")

    if _role == "admin":
        st.markdown('<div class="sb-nav-header">Administration</div>', unsafe_allow_html=True)
        _nav_button("Admin Panel", "admin_panel", "\U0001F6E1️")
        _nav_button("Architecture", "architecture", "\U0001F3DB️")

    # Settings moved to a shortcut in the top toolbar (left of the profile menu) - no longer a
    # sidebar entry.
    st.markdown('<div class="sb-nav-header">Configuration</div>', unsafe_allow_html=True)
    _nav_button("Jira Integration", "jira", "\U0001F517")
    _nav_button("Feedback Survey", "survey", "\U0001F4DD")

    st.markdown('<div class="sb-nav-header">Resources</div>', unsafe_allow_html=True)
    _nav_button("User Guide", "user_guide", "\U0001F4D8")
    _nav_button("Releases", "releases", "\U0001F4C6")

    st.markdown('<div class="sb-spacer"></div>', unsafe_allow_html=True)

    # Log out moved into the profile popover in the top toolbar (see render_project_bar()) -
    # no separate sidebar button any more.
    st.markdown(f'<div class="app-version-footer">Scout v{APP_VERSION}</div>', unsafe_allow_html=True)

nav_choice = st.session_state.get("nav_choice", "home")

# Safety net: if a user's entitlement was revoked (or they force-set nav_choice) after the
# sidebar was drawn, don't let a stale nav_choice render a product page they no longer have -
# redirect to the Dashboard instead of raising or silently showing gated content.
_nav_feature_map = {"generate_tc": "tc", "human_vs_ai": "hva", "sec_scan": "sec_scan",
                    "perf_testing": "perf_testing", "automation_testing": "automation_testing",
                    "chaos_testing": "chaos_testing", "api_testing": "api",
                    **{k: k for k in PRODUCT_FEATURE_PAGES}}
if st.session_state["auth_role"] != "admin" and nav_choice in _nav_feature_map:
    if _nav_feature_map[nav_choice] not in (st.session_state.get("auth_features") or set()):
        st.session_state["nav_choice"] = "dashboard"
        st.rerun()

if nav_choice == "human_vs_ai":
    render_hva_page()
    st.stop()

if nav_choice == "sec_scan":
    pentest.render_pentest_page()
    st.stop()

if nav_choice == "chaos_testing":
    chaos.render_chaos_page()
    st.stop()

if nav_choice == "automation_testing":
    automation.render_automation_page()
    st.stop()

if nav_choice == "perf_testing":
    perf_testing.render_perf_page()
    st.stop()

if nav_choice == "api_testing":
    api_testing.render_api_testing_page()
    st.stop()

if nav_choice == "home":
    render_welcome_page()
    st.stop()

if nav_choice == "admin_panel":
    if st.session_state["auth_role"] == "admin":
        admin_panel.render_admin_panel()
    else:
        st.session_state["nav_choice"] = "generate_tc"
        st.rerun()
    st.stop()

if nav_choice == "architecture":
    if st.session_state["auth_role"] == "admin":
        architecture.render_architecture_page()
    else:
        st.session_state["nav_choice"] = "generate_tc"
        st.rerun()
    st.stop()

if nav_choice == "dashboard":
    dashboard.render_dashboard()
    st.stop()

if nav_choice == "bug_report":
    bugs.render_bug_report_page()
    st.stop()

if nav_choice == "billing":
    billing.render_billing_page()
    st.stop()

if nav_choice == "settings":
    render_settings_page()
    st.stop()

if nav_choice == "jira":
    jira_integration.render_jira_page()
    st.stop()

if nav_choice == "survey":
    survey.render_survey_page()
    st.stop()

if nav_choice == "user_guide":
    user_guide.render_user_guide_page()
    st.stop()

if nav_choice == "releases":
    releases.render_releases_page()
    st.stop()

if nav_choice == "reports":
    reports.render_reports_page()
    st.stop()

if nav_choice in PRODUCT_FEATURE_PAGES:
    render_placeholder_page(nav_choice)
    st.stop()

# nav_choice == "generate_tc" falls through, unchanged, to the existing Steps 1-6 flow below.
#
# Generation used to run as one long blocking block directly in this script run, which meant
# navigating to any other sidebar item mid-generation didn't pause it - Streamlit tears down and
# replaces the entire in-progress run the moment a new interaction starts, so the generation was
# simply abandoned. It now runs on a real background thread (see bg_jobs.py) that keeps going
# regardless of which page is showing, so switching tabs is safe; coming back here just picks up
# wherever the job currently is.
st.markdown('<div class="tcs-section tcs-page-title">\U0001F680 Generate Testcase</div>', unsafe_allow_html=True)
_tc_job = bg_jobs.get("tc_gen_job")
if _tc_job and _tc_job["status"] == "running":
    st.info("Generation is running in the background - you can safely switch to other tabs; it'll "
            "keep going and the results will be waiting here when you come back.")
    st.progress(_tc_job.get("progress", 0.0), text=_tc_job.get("note", "Working..."))
    bg_jobs.poll_and_rerun()
    st.stop()
elif _tc_job and _tc_job["status"] in ("done", "error"):
    _result, _messages, _job_err = bg_jobs.finish("tc_gen_job")
    if _job_err:
        st.error(f"Generation failed unexpectedly: {_job_err}")
    elif _result:
        st.session_state["kg_mermaid"] = _result.get("kg_mermaid")
        st.session_state["kg_saved"] = _result.get("kg_saved", False)
        st.session_state["rows"] = _result.get("rows")
        st.session_state["tm_df"] = _result.get("tm_df")
        st.session_state["coverage_pct"] = _result.get("coverage_pct", 0.0)
        st.session_state["tm_saved"] = _result.get("tm_saved", False)
    st.session_state["generation_in_progress"] = False
    bg_jobs.replay_messages(_messages)

# AI provider/key/model now live on the Settings page (session_state) instead of an
# always-visible sidebar block.
provider = st.session_state.get("byok_provider", PROVIDERS[0])
api_key = st.session_state.get("byok_api_key", "")
model = st.session_state.get("byok_model") or default_model_for(provider)
# The "no AI provider configured" nudge now lives in the top toolbar (render_project_bar) as a
# small, flashing "Configure your BYOK" reminder next to "+ New project" - visible on every page,
# not just this one, and gone entirely once a key is set. No separate warning here any more.

# Applying a "Your previous projects" pick (below) has to happen here, BEFORE the project-name
# text_input widget is created - Streamlit forbids writing to a widget's session_state key once
# that widget has already been instantiated in the same script run, so the "Open" button (which
# lives further down the page, after that widget) can only *stage* the pick and rerun; this block
# is what actually applies it, right before the widget exists for this run. Note: the output
# FOLDER itself is no longer part of this pick - it's always the active Project's own storage
# folder now (see save_col below), not a location read back from a previous, possibly
# pre-Project-system export.
if st.session_state.get("_apply_project_pick"):
    _pending = st.session_state.pop("_apply_project_pick")
    st.session_state["project_name_input"] = _pending["project_name"]
if st.session_state.get("_apply_project_load_path"):
    _load_path = st.session_state.pop("_apply_project_load_path")
    try:
        _rows, _tm_df, _cov, _kg = load_previous_export(_load_path)
        st.session_state.update(rows=_rows, tm_df=_tm_df, coverage_pct=_cov, kg_mermaid=_kg,
                                 source_files_label=f"(loaded from a previous project: {os.path.basename(_load_path)})",
                                 kg_saved=False, tm_saved=False)
    except Exception:
        pass

st.markdown('<div class="tcs-section">1. Output folder &amp; previous exports</div>', unsafe_allow_html=True)
with st.container(border=True, key="box_output"):
    save_col, pick_col, upload_col = st.columns(3)
    with save_col:
        st.markdown("**Where should we save the output?**")
        # Output storage is now anchored to the active Project selected at the top of the page
        # (render_project_bar()), rather than a manual, type-anywhere folder path. That manual
        # browser used to let anyone navigate to ANY folder on disk - including another user's or
        # organization's - which defeated the isolation guarantee the Project system exists to
        # provide. base_output_dir is always the active project's own Scout-managed folder now;
        # "Batch / run name" below just organizes multiple generation runs *within* that project
        # (same sub-folder-per-run behavior as before - only the base folder is no longer
        # user-chosen).
        _default_base_dir = os.path.join(os.path.expanduser("~"), "Scout", "generated_outputs")
        base_output_dir = st.session_state.get("active_project_dir") or _default_base_dir
        st.caption(f"📁 Active project: **{st.session_state.get('active_project_name', '(none)')}**")

        persist_widget("project_name_input", "")
        project_name = st.text_input(
            "Batch / run name", placeholder="e.g. Sprint 12, Release 3.1",
            help="Organizes this project's outputs into a sub-folder per batch/run, so multiple "
                 "generation runs within the same project don't overwrite each other.",
            key="project_name_input",
        )
        save_widget("project_name_input")
        project_slug = sanitize_folder_name(project_name)
        project_output_dir = os.path.join(base_output_dir, project_slug)
        _display_path = prettify_path(project_output_dir)
        st.markdown(
            f'<div class="saved-path" title="{project_output_dir}">Saved under: <code>{_display_path}</code></div>',
            unsafe_allow_html=True,
        )
    with pick_col:
        st.markdown("**Load a previous output (optional)**")
        prev_files = sorted(glob.glob(os.path.join(project_output_dir, "TestCases_v*.xlsx"))) if os.path.isdir(project_output_dir) else []
        picked = st.selectbox("Pick a previous export from this project's folder",
                               ["(none)"] + [os.path.basename(f) for f in prev_files])
        if picked != "(none)" and st.button("Load selected version"):
            rows, tm_df, coverage_pct, kg_mermaid = load_previous_export(os.path.join(project_output_dir, picked))
            st.session_state.update(rows=rows, tm_df=tm_df, coverage_pct=coverage_pct, kg_mermaid=kg_mermaid,
                                     source_files_label=f"(loaded from previous export: {picked})",
                                     kg_saved=False, tm_saved=False)
            st.success(f"Loaded {len(rows)} test case(s) from {picked}.")
    with upload_col:
        st.markdown("**...or upload a previous export from anywhere**")
        uploaded_prev = st.file_uploader("...or upload a previous export from anywhere", type=["xlsx"],
                                          key="prev_upload", label_visibility="collapsed")
        if uploaded_prev is not None and st.button("Load uploaded file"):
            rows, tm_df, coverage_pct, kg_mermaid = load_previous_export(uploaded_prev)
            st.session_state.update(rows=rows, tm_df=tm_df, coverage_pct=coverage_pct, kg_mermaid=kg_mermaid,
                                     source_files_label=f"(loaded from uploaded file: {uploaded_prev.name})",
                                     kg_saved=False, tm_saved=False)
            st.success(f"Loaded {len(rows)} test case(s) from {uploaded_prev.name}.")

    st.divider()
    _my_projects = auth.list_user_projects(st.session_state.get("auth_email", ""))
    with st.expander(f"\U0001F5C2️ Your previous projects on this account ({len(_my_projects)})"):
        st.caption("Every project you've personally generated test cases for, so you can find your "
                   "own past work again even if you don't remember the exact folder/project name "
                   "you used before.")
        if not _my_projects:
            st.caption("Nothing generated under this account yet - once you export a workbook below, "
                       "it'll show up here.")
        else:
            for _p in _my_projects:
                _oc1, _oc2, _oc3 = st.columns([3, 3, 1])
                with _oc1:
                    st.markdown(f"**{_p['project_name']}**")
                    st.caption(prettify_path(_p["output_dir"]))
                with _oc2:
                    _last = (_p.get("last_generated") or "").replace("T", " ")[:16]
                    st.caption(f"Latest version: {_p['latest_version']} · last generated {_last}")
                with _oc3:
                    if st.button("Open", key=f"open_proj_{_p['output_dir']}"):
                        _latest_files = sorted(glob.glob(os.path.join(_p["output_dir"], "TestCases_v*.xlsx")))
                        st.session_state["_apply_project_pick"] = {
                            "output_dir": os.path.dirname(_p["output_dir"]),
                            "project_name": _p["project_name"],
                        }
                        if _latest_files:
                            st.session_state["_apply_project_load_path"] = _latest_files[-1]
                        st.rerun()

st.markdown('<div class="tcs-section">2. Upload source materials</div>', unsafe_allow_html=True)
with st.container(border=True, key="box_upload"):
    st.caption("Drop files under the category they belong to - this tags each file so the AI weighs it correctly.")

    uploaded_by_category = {}
    grid_cols = st.columns(len(UPLOAD_CATEGORIES))
    for (key, icon, label, hint), col in zip(UPLOAD_CATEGORIES, grid_cols):
        with col:
            with st.container(border=True):
                st.markdown(
                    f"<div class='upload-card'><div class='upload-icon'>{icon}</div>"
                    f"<div class='upload-label'>{label}</div></div>",
                    unsafe_allow_html=True,
                )
                uploaded_by_category[key] = st.file_uploader(
                    label, key=f"upl_{key}", accept_multiple_files=True, label_visibility="collapsed",
                    help=hint,
                )

    persist_widget("figma_link_input", "")
    figma_link = st.text_input("Optional: Figma file share link (for reference only, alongside exported images above)",
                                key="figma_link_input")
    save_widget("figma_link_input")
    persist_widget("extra_notes_input", "")
    extra_notes = st.text_area(
        "Optional: paste additional context (user stories, screen descriptions, business rules)",
        height=100, key="extra_notes_input",
    )
    save_widget("extra_notes_input")

# Per-user feature access matrix, set by an Admin at approval time (auth.get_user_features).
# Admins always have every feature; a plain user only sees/generates what they were granted.
user_features = st.session_state.get("auth_features") or set()
has_kg = "kg" in user_features
has_tm = "tm" in user_features
has_tc = "tc" in user_features

def render_feature_gate_notice(feature_key, feature_label):
    """Shown in place of a Step whose feature isn't granted - lets the user ask an Admin for
    access instead of just being told to contact them."""
    my_email = st.session_state["auth_email"]
    if auth.has_pending_request(my_email, feature_key):
        st.info(f"{feature_label} isn't enabled for your account. Your access request is pending "
                "an admin's review.")
    else:
        st.info(f"{feature_label} isn't enabled for your account.")
        if st.button(f"Request access to {feature_label}", key=f"request_{feature_key}"):
            ok, msg = auth.create_feature_request(my_email, feature_key)
            if ok:
                auth.log_event(my_email, "feature_requested", my_email, feature_key)
                st.success("Request sent to your admin. You'll see it enabled here once approved - "
                           "just refresh the browser.")
                st.rerun()
            else:
                st.warning(msg)


st.markdown('<div class="tcs-section">3. Generation settings</div>', unsafe_allow_html=True)
with st.container(border=True, key="box_settings"):
    col_kg, col_tm, col_tc = st.columns(3)

    with col_kg:
        st.markdown("**a. Mind map**")
        if has_kg:
            persist_widget("kg_choice_input", "Yes, generate it")
            kg_choice = st.radio(
                "Generate a mind map of entities/relationships from the source materials?",
                ["Yes, generate it", "No, skip it"], index=0, key="kg_choice_input",
            )
            save_widget("kg_choice_input")
            want_kg = kg_choice.startswith("Yes")
        else:
            render_feature_gate_notice("kg", "Mind Map")
            want_kg = False

    with col_tm:
        st.markdown("**b. Traceability matrix**")
        if has_tm:
            persist_widget("tm_choice_input", "Yes, generate it")
            tm_choice = st.radio(
                "Generate a traceability matrix (source documents ↔ test cases)?",
                ["Yes, generate it", "No, skip it"], index=0, key="tm_choice_input",
            )
            save_widget("tm_choice_input")
            want_tm = tm_choice.startswith("Yes")
            if want_tm and not has_tc:
                st.caption("Note: this also needs Test Case Generation enabled to produce results.")
        else:
            render_feature_gate_notice("tm", "Traceability Matrix")
            want_tm = False

    with col_tc:
        st.markdown("**c. Test case generation settings**")
        custom_prompt = None
        auto_count = False
        if has_tc:
            persist_widget("gen_mode_input", "Use default settings")
            gen_mode = st.radio(
                "How should test case volume/focus be decided?",
                ["Use default settings", "Let Scout decide the count", "Custom prompt"],
                index=0, key="gen_mode_input",
            )
            save_widget("gen_mode_input")
            if gen_mode.startswith("Use default"):
                with st.container(key="cat_select"):
                    persist_widget("default_cats_input", CATEGORIES, valid_values=CATEGORIES)
                    selected_categories = st.multiselect("Test categories to generate", CATEGORIES,
                                                          default=CATEGORIES, key="default_cats_input")
                    save_widget("default_cats_input")
                if "cases_per_category_val" not in st.session_state:
                    st.session_state["cases_per_category_val"] = 5
                st.caption("Approx. test cases per category")
                scol1, scol2, scol3 = st.columns([1, 2, 1])
                with scol1:
                    if st.button("−", key="cases_dec", width="stretch"):
                        st.session_state["cases_per_category_val"] = max(1, st.session_state["cases_per_category_val"] - 1)
                        st.rerun()
                with scol2:
                    st.markdown(
                        f"<div style='text-align:center;font-weight:600;padding-top:6px;'>"
                        f"{st.session_state['cases_per_category_val']}</div>", unsafe_allow_html=True,
                    )
                with scol3:
                    if st.button("+", key="cases_inc", width="stretch"):
                        st.session_state["cases_per_category_val"] += 1
                        st.rerun()
                cases_per_category = st.session_state["cases_per_category_val"]
            elif gen_mode.startswith("Let Scout decide"):
                with st.container(key="cat_select"):
                    persist_widget("auto_cats", CATEGORIES, valid_values=CATEGORIES)
                    selected_categories = st.multiselect("Test categories to generate", CATEGORIES, default=CATEGORIES,
                                                          key="auto_cats")
                    save_widget("auto_cats")
                cases_per_category = None
                auto_count = True
                st.caption("Scout will pick an appropriate count per category based on the source materials.")
            else:
                selected_categories = CATEGORIES
                cases_per_category = None
                persist_widget("custom_prompt_input", "")
                custom_prompt = st.text_area(
                    "Describe exactly what you want (categories, counts, focus areas, specific modules, etc.)",
                    height=100, key="custom_prompt_input",
                    placeholder="e.g. Generate 10 negative test cases focused on file upload validation.",
                )
            if gen_mode.startswith("Use default"):
                mode_ready = bool(cases_per_category and selected_categories)
            elif gen_mode.startswith("Let Scout decide"):
                mode_ready = bool(selected_categories)
            else:
                mode_ready = bool(custom_prompt and custom_prompt.strip())
        else:
            render_feature_gate_notice("tc", "Test Case Generation")
            selected_categories, cases_per_category = [], None
            mode_ready = True  # nothing to configure - generation (if any) is limited to KG/TM below

any_files_uploaded = any(uploaded_by_category.get(k) for k, _, _, _ in UPLOAD_CATEGORIES)
any_feature_enabled = has_kg or has_tm or has_tc
generate_disabled = (not api_key or (not any_files_uploaded and not extra_notes.strip())
                      or not mode_ready or not any_feature_enabled)
generate_clicked = st.button("\U0001F680 Generate", type="primary", disabled=generate_disabled)
if not any_feature_enabled:
    st.caption("No features are enabled for your account yet. Contact your admin to request access.")
elif generate_disabled:
    st.caption("Provide an API key in the sidebar, upload at least one file (or paste context), and complete "
               "the generation settings above to enable this button.")

def _run_tc_generation_job(job, provider, api_key, model, base_blocks, text_blocks, image_blocks,
                            want_kg, want_tm, has_tc, custom_prompt, selected_categories,
                            cases_per_category, auto_count, extra_notes, figma_link,
                            project_output_dir, project_slug, project_name, auth_email, auth_full_name):
    """Background-thread worker for the main Generate button (see bg_jobs.py) - this is the exact
    KG -> requirement extraction -> test case generation -> traceability -> summary-report flow
    that used to run inline in the script, just with every st.spinner/progress/success/warning/
    error call replaced by a write into `job` (progress/note) or `job["messages"]` (replayed by
    the main thread once the job is picked up), since only the main script thread may call st.*.
    """
    messages = job["messages"]
    result = {"kg_mermaid": None, "kg_saved": False, "rows": None, "tm_df": None,
              "coverage_pct": 0.0, "tm_saved": False}

    kg_mermaid = None
    if want_kg:
        job["note"] = "Generating mind map..."
        try:
            kg_text = call_model_text(provider, api_key, model, KG_SYSTEM_PROMPT,
                                       base_blocks + [{"type": "text", "text": "Produce the knowledge graph JSON now."}])
            kg_graph = extract_json_object(kg_text)
            if kg_graph and kg_graph.get("nodes"):
                kg_mermaid = build_mermaid_from_graph(kg_graph)
            else:
                messages.append(("warning", "Mind map generation returned no usable graph; skipping."))
        except Exception as e:
            messages.append(("warning", f"Mind map generation failed: {e}"))
    result["kg_mermaid"] = kg_mermaid
    if kg_mermaid:
        standalone_html = build_standalone_mermaid_html(kg_mermaid, f"{project_name or 'Project'} - Mind Map")
        save_text_to_folder(project_output_dir, f"{project_slug}_MindMap.html", standalone_html)
        save_text_to_folder(project_output_dir, f"{project_slug}_MindMap.mmd", kg_mermaid)
        result["kg_saved"] = True
        auth.log_usage(auth_email, "kg_generated", project_name or "")

    requirements = []
    if want_tm:
        job["note"] = "Extracting requirements for traceability..."
        try:
            requirements = extract_requirements(provider, api_key, model, text_blocks, image_blocks, extra_notes, figma_link)
        except Exception as e:
            messages.append(("warning", f"Requirement extraction failed: {e}"))

    rows = None
    if has_tc:
        req_listing_block = None
        if requirements:
            req_listing = "\n".join(f"{r.get('req_id')}: {r.get('requirement')}" for r in requirements)
            req_listing_block = {"type": "text", "text": f"MASTER REQUIREMENT LIST (reference these IDs in "
                                                           f"each test case's covers_requirements field where "
                                                           f"applicable):\n{req_listing}"}

        if custom_prompt:
            requested_total = parse_requested_total(custom_prompt)
            if requested_total:
                # A custom prompt asking for a large explicit count (e.g. "generate 700 test
                # cases...") can't be satisfied by one call - the model would need tens of
                # thousands of output tokens and just truncates hard, which used to silently
                # return only a handful of test cases with no explanation. Split it into several
                # smaller calls instead, each asking for a manageable slice, and combine the
                # results - the same fix applied to the category-based path above.
                n_batches = -(-requested_total // CUSTOM_PROMPT_BATCH_SIZE)  # ceil division
                rows = []
                failed_batches = 0
                for i in range(n_batches):
                    remaining = requested_total - len(rows)
                    this_batch = min(CUSTOM_PROMPT_BATCH_SIZE, remaining) if remaining > 0 else CUSTOM_PROMPT_BATCH_SIZE
                    batch_instruction = (
                        f"{custom_prompt.strip()}\n\nThis is batch {i + 1} of {n_batches} toward that "
                        f"total - generate approximately {this_batch} test cases for this batch only. "
                        f"Make them genuinely distinct from what a different batch would likely produce "
                        f"(vary the specific scenarios/inputs/edge conditions covered - don't just repeat "
                        f"the same handful of obvious cases every batch). Ground every test case in "
                        f"details actually present in the source materials above."
                    )
                    tc_blocks = list(base_blocks)
                    if req_listing_block:
                        tc_blocks.append(req_listing_block)
                    tc_blocks.append({"type": "text", "text": batch_instruction})
                    job["progress"] = i / n_batches
                    job["note"] = f"Generating batch {i + 1}/{n_batches}..."
                    try:
                        raw_text = call_model_text(provider, api_key, model, TC_SYSTEM_PROMPT, tc_blocks)
                        batch_rows = extract_json_array(raw_text)
                        if batch_rows:
                            rows.extend(batch_rows)
                        else:
                            failed_batches += 1
                    except Exception:
                        failed_batches += 1
                job["progress"] = 1.0
                job["note"] = "Done."

                if rows:
                    auth.log_usage(auth_email, "tc_generated", f"{len(rows)} test case(s)")
                    msg = (f"Generated {len(rows)} test case(s) across "
                           f"{n_batches - failed_batches}/{n_batches} batches.")
                    if len(rows) < requested_total * 0.7:
                        msg += (f" That's short of the {requested_total} requested - large counts like "
                                f"this are approximate and some batches may not have returned usable "
                                f"results. Try again, or split the request into a few separate runs.")
                        messages.append(("warning", msg))
                    else:
                        messages.append(("success", msg))
                else:
                    messages.append(("error", "Test case generation failed: no batch returned a parseable "
                                               "response. Try again, or reduce the requested count."))
            else:
                # Freeform instructions with no large explicit count don't have a natural
                # per-category split point, so this stays a single call - it still benefits from
                # extract_json_array's truncation-recovery below.
                instruction = (custom_prompt.strip() + " Ground every test case in details actually "
                               "present in the source materials above.")
                tc_blocks = list(base_blocks)
                if req_listing_block:
                    tc_blocks.append(req_listing_block)
                tc_blocks.append({"type": "text", "text": instruction})
                job["note"] = f"Calling {model} ({provider}) to generate test cases..."
                try:
                    raw_text = call_model_text(provider, api_key, model, TC_SYSTEM_PROMPT, tc_blocks)
                    rows = extract_json_array(raw_text)
                    if not rows:
                        raise ValueError("The model's response could not be parsed as JSON. Try a "
                                         "shorter/more specific custom prompt, or use the "
                                         "category-based options instead so Scout can split the "
                                         "request into smaller per-category calls.")
                    auth.log_usage(auth_email, "tc_generated", f"{len(rows)} test case(s)")
                    messages.append(("success", f"Generated {len(rows)} test case(s)."))
                except Exception as e:
                    messages.append(("error", f"Test case generation failed: {e}"))
        else:
            # One call PER CATEGORY instead of one giant call for every category at once. With
            # several source documents (BRD+FRD+TRD etc.) and many categories, a single combined
            # call's response is large enough to sometimes hit the model's output-token limit
            # mid-JSON, which used to fail the whole generation with "could not be parsed as JSON"
            # and throw away everything. Splitting per category keeps each individual response
            # small (so it's far less likely to truncate at all), and if one category's call still
            # fails, the others still succeed instead of losing the entire run.
            rows = []
            failed_categories = []
            # If cases_per_category is itself large (the stepper has no upper cap), also split a
            # single category's request into multiple smaller batches - same truncation risk as
            # the custom-prompt path above, just scoped per category instead of per whole request.
            n_sub_batches = (1 if auto_count else
                             max(1, -(-cases_per_category // CUSTOM_PROMPT_BATCH_SIZE)))
            total_steps = len(selected_categories) * n_sub_batches
            step = 0
            for cat in selected_categories:
                cat_rows_all = []
                cat_failed = False
                for b in range(n_sub_batches):
                    if auto_count:
                        cat_instruction = (
                            f"Decide an appropriate number of test cases for the '{cat}' category "
                            f"based on the complexity and volume of the source materials - do not "
                            f"force a fixed count, use your judgment."
                        )
                    else:
                        remaining = cases_per_category - len(cat_rows_all)
                        this_batch = min(CUSTOM_PROMPT_BATCH_SIZE, remaining) if remaining > 0 else CUSTOM_PROMPT_BATCH_SIZE
                        cat_instruction = f"Generate approximately {this_batch} test cases for the '{cat}' category."
                        if n_sub_batches > 1:
                            cat_instruction += (f" This is batch {b + 1} of {n_sub_batches} for this "
                                                f"category - make them genuinely distinct from what a "
                                                f"different batch would produce.")
                    cat_instruction += (f" Only generate test cases for the '{cat}' category - do not "
                                        f"generate any other category. Ground every test case in "
                                        f"details actually present in the source materials above.")
                    tc_blocks = list(base_blocks)
                    if req_listing_block:
                        tc_blocks.append(req_listing_block)
                    tc_blocks.append({"type": "text", "text": cat_instruction})
                    step += 1
                    job["progress"] = step / max(1, total_steps)
                    job["note"] = f"Generating '{cat}' test cases ({step}/{total_steps})..."
                    try:
                        raw_text = call_model_text(provider, api_key, model, TC_SYSTEM_PROMPT, tc_blocks)
                        batch_rows = extract_json_array(raw_text)
                        if batch_rows:
                            # Force every row's category to the exact canonical value we asked for
                            # (`cat`, from the fixed CATEGORIES list), rather than trusting the
                            # model's own "category" field verbatim. The model was told to only
                            # generate this one category, but can still echo it back with slightly
                            # different casing/wording (e.g. "functional" instead of "Functional")
                            # - which the Excel export can't tell apart from a genuinely different
                            # category, and which openpyxl treats as a real name collision when two
                            # such variants produce table names that only differ by case. Pinning
                            # this here, at the source, avoids that whole class of drift instead of
                            # just papering over its one downstream symptom.
                            for r in batch_rows:
                                if isinstance(r, dict):
                                    r["category"] = cat
                            cat_rows_all.extend(batch_rows)
                        elif n_sub_batches == 1:
                            cat_failed = True
                    except Exception:
                        if n_sub_batches == 1:
                            cat_failed = True
                if cat_rows_all:
                    rows.extend(cat_rows_all)
                elif cat_failed:
                    failed_categories.append(cat)
            job["progress"] = 1.0
            job["note"] = "Done."

            if rows:
                auth.log_usage(auth_email, "tc_generated", f"{len(rows)} test case(s)")
                messages.append(("success", f"Generated {len(rows)} test case(s) across "
                                             f"{len(selected_categories) - len(failed_categories)}/"
                                             f"{len(selected_categories)} categories."))
            else:
                messages.append(("error", "Test case generation failed: no category returned a parseable "
                                           "response. Try again, or reduce the number of "
                                           "categories/source documents in one run."))
            if failed_categories:
                messages.append(("warning", f"These categories didn't return usable results and were "
                                             f"skipped: {', '.join(failed_categories)}. You can try again "
                                             f"for just those, or reduce the amount of source material in "
                                             f"one run."))
    result["rows"] = rows

    if rows and want_tm and requirements:
        tm_df, coverage_pct = build_traceability_matrix(requirements, rows)
        result["tm_df"] = tm_df
        result["coverage_pct"] = coverage_pct
        save_text_to_folder(project_output_dir, f"{project_slug}_TraceabilityMatrix.csv", tm_df.to_csv(index=False))
        result["tm_saved"] = True
        auth.log_usage(auth_email, "tm_generated", project_name or "")
    elif want_tm and not requirements:
        messages.append(("warning", "No requirements could be extracted from the uploaded materials, so "
                                     "the traceability matrix was skipped."))

    # Summary report for this run: saved for the Dashboard, and emailed to the user's registered
    # address (best-effort - a missing/unconfigured mail server never blocks the run itself).
    _report_tc_count = len(rows) if rows else 0
    _report_kg = bool(kg_mermaid)
    _report_tm = result["tm_df"] is not None and not result["tm_df"].empty
    if _report_tc_count or _report_kg or _report_tm:
        auth.create_summary_report(auth_email, project_name or "(untitled project)",
                                    _report_tc_count, _report_kg, _report_tm, result["coverage_pct"])
        if auth.is_email_configured():
            _report_body = SUMMARY_REPORT_EMAIL_TEMPLATE.format(
                full_name=auth_full_name or auth_email,
                project_name=project_name or "(untitled project)", tc_count=_report_tc_count,
                kg_line="Yes" if _report_kg else "No", tm_line="Yes" if _report_tm else "No",
                coverage_pct=round(result["coverage_pct"] or 0.0, 1),
                ts=datetime.now().strftime("%b %d, %Y %H:%M"),
            )
            _sent, _err = auth.send_email(auth_email, f"Scout summary report - {project_name or 'your project'}",
                                           _report_body)
            if _sent:
                messages.append(("caption", "A summary report has been emailed to you and saved to your Dashboard."))
            else:
                messages.append(("caption", f"Summary report saved to your Dashboard (email not sent: {_err})."))
        else:
            messages.append(("caption", "Summary report saved to your Dashboard. Email delivery isn't "
                                         "configured yet (Admin Panel > Email settings)."))

    job["result"] = result


if generate_clicked:
    text_blocks, image_blocks, names = [], [], []
    with st.spinner("Parsing uploaded files..."):
        for key, _icon, _label, _hint in UPLOAD_CATEGORIES:
            for f in uploaded_by_category.get(key) or []:
                kind, parsed = classify_and_parse(f, CATEGORY_LABELS[key])
                names.append(f"[{CATEGORY_LABELS[key]}] {f.name}")
                auth.log_usage(st.session_state["auth_email"], f"upload_{key}", f.name)
                if kind == "text":
                    text_blocks.append(parsed)
                else:
                    image_blocks.append(parsed)
    st.session_state["source_files_label"] = ", ".join(names) if names else "(pasted context only)"
    base_blocks = build_source_content_blocks(text_blocks, image_blocks, extra_notes, figma_link)

    # The actual generation (KG, requirement extraction, test cases, traceability matrix, summary
    # report/email) runs on a background thread from here so it survives the user navigating to
    # another tab mid-run - see the job-status check up top and bg_jobs.py for why.
    bg_jobs.start(
        "tc_gen_job", _run_tc_generation_job,
        provider, api_key, model, base_blocks, text_blocks, image_blocks,
        want_kg, want_tm, has_tc, custom_prompt, selected_categories, cases_per_category, auto_count,
        extra_notes, figma_link, project_output_dir, project_slug, project_name,
        st.session_state["auth_email"], st.session_state.get("auth_full_name"),
    )
    st.session_state["generation_in_progress"] = True
    st.rerun()

have_kg_result = bool(st.session_state.get("kg_mermaid"))
have_tm_result = st.session_state.get("tm_df") is not None and not st.session_state["tm_df"].empty
have_tc_result = bool(st.session_state.get("rows"))

if have_kg_result or have_tm_result or have_tc_result:
    df = pd.DataFrame(st.session_state.get("rows") or [])
    if not df.empty:
        if "category" not in df.columns:
            df["category"] = "Functional"
        else:
            # Normalize categories that only differ by case/surrounding whitespace into one
            # consistent label (first-seen casing wins for that group). The model can return
            # slightly different casing for what's meant to be the same category across
            # different batches/calls (e.g. "functional" in one batch, "Functional" in
            # another) - forced to a single canonical value already for the per-category
            # generation path above, but custom-prompt mode has no single fixed category to
            # pin to, so it still needs this safety net. Without it, two such variants would
            # split into two separate sheets/tables in the Excel export - which Excel itself
            # then rejects outright, since table names are case-insensitive workbook-wide even
            # though two Python strings differing only by case look "unique" to naive code.
            _seen_category_casing = {}

            def _normalize_category(c):
                key = re.sub(r"\s+", " ", str(c or "")).strip().lower()
                if not key:
                    return "Unspecified"
                if key not in _seen_category_casing:
                    _seen_category_casing[key] = re.sub(r"\s+", " ", str(c)).strip()
                return _seen_category_casing[key]

            df["category"] = df["category"].apply(_normalize_category)
        for col in COLUMNS:
            if col not in df.columns:
                df[col] = EXECUTION_TIME_DEFAULTS.get(col, "")
            else:
                default = EXECUTION_TIME_DEFAULTS.get(col, "")
                df[col] = df[col].fillna(default)
                if col == "status":
                    df[col] = df[col].replace("", "Not Executed")
        # The AI occasionally returns a nested object (most often for "test_data", e.g. a dict of
        # param -> value) instead of a plain string description of that data. A column with a mix
        # of str and dict/list values fails PyArrow's serialization the moment Streamlit tries to
        # render the dataframe ("Expected bytes, got a 'dict' object"). Flatten anything that
        # isn't already a plain string/number into a compact string so every column stays a
        # single, Arrow-safe type - both for the on-screen table and the Excel export.
        for col in COLUMNS:
            if col in df.columns:
                df[col] = df[col].apply(
                    lambda v: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                )

    if has_tc and not df.empty:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Total test cases", len(df))
        m2.metric("Critical priority", int((df["priority"] == "Critical").sum()))
        m3.metric("High priority", int((df["priority"] == "High").sum()))
        m4.metric("Categories covered", df["category"].nunique())

    tab_specs = []
    if has_kg:
        tab_specs.append(("kg", "\U0001F5A5️ Mind Map"))
    if has_tm:
        tab_specs.append(("tm", "\U0001F517 Traceability Matrix"))
    if has_tc:
        tab_specs.append(("tc", "✅ Test Cases"))

    if not tab_specs:
        st.info("No features are enabled for your account yet. Contact your admin to request access.")
        tab_by_key = {}
    else:
        tabs = st.tabs([label for _, label in tab_specs])
        tab_by_key = {key: tab for (key, _), tab in zip(tab_specs, tabs)}

    def render_kg_tab_body():
        kg_mermaid = st.session_state.get("kg_mermaid")
        if kg_mermaid:
            standalone_html = build_standalone_mermaid_html(kg_mermaid, f"{project_name or 'Project'} - Mind Map")
            if "show_kg" not in st.session_state:
                st.session_state["show_kg"] = True

            b1, b2, b3 = st.columns(3)
            with b1:
                if st.button("\U0001F441️ View mind map", key="view_kg_btn"):
                    st.session_state["show_kg"] = True
            with b2:
                st.download_button("\U0001F4E5 Download diagram (HTML)", standalone_html,
                                    file_name=f"{project_slug}_MindMap.html", mime="text/html")
            with b3:
                st.download_button("\U0001F4E5 Download diagram source (.mmd)", kg_mermaid,
                                    file_name=f"{project_slug}_MindMap.mmd", mime="text/plain")

            if st.session_state["show_kg"]:
                render_mermaid(kg_mermaid, default_height=480)

            if st.session_state.get("kg_saved"):
                st.caption(f"✅ Already saved to `{project_output_dir}` as "
                           f"`{project_slug}_MindMap.html` / `.mmd` - Download just grabs another copy.")
            else:
                st.caption("This diagram was loaded from a previous export and isn't yet saved as a "
                           f"standalone file in `{project_output_dir}`.")
                if st.button("Save to project folder now", key="save_kg_folder"):
                    save_text_to_folder(project_output_dir, f"{project_slug}_MindMap.html", standalone_html)
                    save_text_to_folder(project_output_dir, f"{project_slug}_MindMap.mmd", kg_mermaid)
                    st.session_state["kg_saved"] = True
                    st.rerun()
        else:
            st.info("No mind map for this run. Choose 'Yes' under step a and click Generate again to see it here.")

    def render_tm_tab_body():
        tm_df = st.session_state.get("tm_df")
        coverage_pct = st.session_state.get("coverage_pct", 0.0)
        if tm_df is not None and not tm_df.empty:
            if "show_tm" not in st.session_state:
                st.session_state["show_tm"] = True

            st.metric("Requirement coverage", f"{coverage_pct}%")
            only_gaps = st.checkbox("Show only requirements without a linked test case")
            display_tm = tm_df[tm_df["Coverage"] == "Not Covered"] if only_gaps else tm_df

            b1, b2 = st.columns(2)
            with b1:
                if st.button("\U0001F441️ View traceability matrix", key="view_tm_btn"):
                    st.session_state["show_tm"] = True
            with b2:
                st.download_button("\U0001F4E5 Download traceability matrix (CSV)", tm_df.to_csv(index=False).encode("utf-8"),
                                    file_name=f"{project_slug}_TraceabilityMatrix.csv", mime="text/csv")

            if st.session_state["show_tm"]:
                st.dataframe(display_tm, width="stretch")

            if st.session_state.get("tm_saved"):
                st.caption(f"✅ Already saved to `{project_output_dir}` as "
                           f"`{project_slug}_TraceabilityMatrix.csv` - Download just grabs another copy.")
            else:
                st.caption("This matrix was loaded from a previous export and isn't yet saved as a "
                           f"standalone file in `{project_output_dir}`.")
                if st.button("Save to project folder now", key="save_tm_folder"):
                    save_text_to_folder(project_output_dir, f"{project_slug}_TraceabilityMatrix.csv", tm_df.to_csv(index=False))
                    st.session_state["tm_saved"] = True
                    st.rerun()
        else:
            st.info("No traceability matrix for this run. Choose 'Yes' under step 5 and click Generate again to see it here.")

    def render_tc_tab_body():
        if df.empty:
            st.info("No test cases for this run. Complete step 6 and click Generate to see them here.")
            return
        filter_cats = st.multiselect("Filter by category", sorted(df["category"].unique()),
                                      default=sorted(df["category"].unique()), key="tc_filter")
        filtered = df[df["category"].isin(filter_cats)]
        display_cols = ["category"] + COLUMNS
        st.dataframe(filtered[display_cols], width="stretch", height=420)

        if st.button("Export to versioned Excel workbook"):
            with st.spinner("Building workbook..."):
                path, version = export_workbook(df, st.session_state.get("tm_df"), st.session_state.get("coverage_pct", 0.0),
                                                 st.session_state.get("kg_mermaid"), project_output_dir,
                                                 st.session_state["source_files_label"], project_name or "Untitled Project")
                auth.record_project_export(st.session_state["auth_email"], project_name or "Untitled Project",
                                            project_output_dir, version, tc_count=len(df))
            st.success(f"Saved {os.path.basename(path)} (version {version}) to {project_output_dir}")
            with open(path, "rb") as fh:
                st.download_button("Download workbook", fh, file_name=os.path.basename(path),
                                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        log_df = read_version_log(project_output_dir)
        if not log_df.empty:
            st.markdown("**Version history (this project)**")
            st.dataframe(log_df, width="stretch")

    if "kg" in tab_by_key:
        with tab_by_key["kg"]:
            render_kg_tab_body()
    if "tm" in tab_by_key:
        with tab_by_key["tm"]:
            render_tm_tab_body()
    if "tc" in tab_by_key:
        with tab_by_key["tc"]:
            render_tc_tab_body()
