"""Web Application automation for Scout - a 5-tab pipeline (Environment Check -> Feasibility Check ->
Record Script -> Generate Script -> Execute & Report) that turns test cases into runnable Playwright
automation, from any of three entry points, every one of which is gated by the SAME feasibility check
before it can move on to script generation:

Environment Check comes first because it's the fix for the single most common first-run failure:
Playwright's own browser binaries (Chromium/Firefox/WebKit) not yet downloaded on whichever machine is
running Scout - a separate step from `pip install playwright`, easy to miss, and the exact cause if
Start recording or Execute & Report fails with an "executable doesn't exist" style error. It checks
each browser with a real (headless) launch attempt, and can run `playwright install` itself for
whichever ones are missing - with a clear manual fallback command if that automatic install can't
succeed (no internet, a firewall/proxy, no permission on that machine, etc.).

  1) Scout-generated test cases (from st.session_state["rows"], the output of Generate Testcase)
  2) Manually supplied test cases (pasted text, or an uploaded .csv/.xlsx)
  3) A directly-recorded script, built in its own Record Script tab - Playwright's own "codegen"
     recorder opens a REAL, visible browser window on whichever machine is running Scout for you to
     click/type through live, then writes out the exact script for those actions itself. This needs
     a real display (a desktop session) on that machine - it works when you run Scout locally, but
     not on a headless server deployment (like the AWS setup this app was also built to support);
     the module detects that and says so rather than failing silently. A recording is converted into
     a readable step summary and handed to Feasibility Check as a candidate test case - it doesn't
     skip that gate just because it came from a live browser instead of written text.

Design choices worth knowing:
  - The AI is only ever used for (a) judging automation feasibility and (b) proposing the step
    recipe (a constrained JSON list of the 8 base step types). The actual runnable Playwright .py
    script is built by a plain, deterministic Python function from that step list - never generated
    as free-form text by the model - so the script Scout hands you is guaranteed syntactically
    valid regardless of what the model does. On top of those 8, the step EDITOR also supports
    set_variable/if_start/if_else/if_end - real conditional logic and variables you add yourself
    (not proposed by the AI, to keep its output simple and reliable) - both the generated script and
    Scout's own execution engine implement the same branching semantics.
  - Every step recipe (recorded, AI-generated, or hand-edited) is editable in a dedicated box that's
    always separate from a read-only "Original" copy, so an edit can never overwrite or lose what
    was actually recorded/generated - reset to original is always one click away.
  - Any step value that looks like real test data (a login/password/order-number/etc., flagged by
    the AI or by you) is kept OUT of the generated script and the editor's display as a literal -
    referenced instead via a TEST_DATA dict at the top of the script, masked on screen, and supplied
    at Execute time either by typing it (kept only in-session, never written to disk) or by
    uploading a CSV file and mapping its columns - either running once against a chosen row, or once
    per row for full data-driven testing with a combined report.
  - A live recording captures whatever was actually typed, including a real password if one was
    typed - so any recorded script is redacted (regex-based, best-effort) before it's ever shown on
    screen, saved to disk, or sent to the AI for normalization.
  - Every recording is saved to a persistent, per-project Recording repo (not just the most recent
    one) - along with every generated script version and every run report - under the active
    project's own folder, the same way Scout's other features persist their outputs.
  - Execution itself always runs through Scout's own built-in interpreter (this file's _run_recipe),
    not by re-running the generated .py file as a subprocess - that keeps per-step pass/fail
    reporting and screenshot capture reliable and consistent across every entry point, including a
    script picked directly from the Recording repo in Execute & Report itself. The downloadable .py
    script is for your own portability/CI use outside Scout.
"""
import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

import auth
import bg_jobs
from ai_client import call_model_text, extract_json_array

try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_IMPORT_ERROR = None
except ImportError as e:
    sync_playwright = None
    PLAYWRIGHT_IMPORT_ERROR = str(e)

STEP_TYPES = ["goto", "click", "fill", "wait_for_text", "wait_for_selector", "assert_text_visible",
              "wait", "screenshot", "set_variable", "if_start", "if_else", "if_end"]
STEP_HELP = {
    "goto": "Navigate to a URL (absolute, or relative to the starting URL).",
    "click": "Click the first element matching a CSS selector, or (if no selector) the first "
             "element containing the given text.",
    "fill": "Type a value into the first input/textarea matching a CSS selector.",
    "wait_for_text": "Wait until the given text appears anywhere on the page (up to 10s).",
    "wait_for_selector": "Wait until an element matching a CSS selector appears (up to 10s).",
    "assert_text_visible": "Fail this step if the given text is NOT visible on the page.",
    "wait": "Pause for a fixed number of milliseconds (value = ms).",
    "screenshot": "Capture a screenshot at this point, labeled with the value you give it.",
    "set_variable": "Store a value under a name (Target = variable name, Value = value, or tick "
                     "'Needs test data?' to supply it at run time) for later If steps to check.",
    "if_start": "Start a conditional block - steps after this only run if the Condition is true. "
                "Condition uses 'element_visible' (Target = selector), 'text_visible' (Value = "
                "text), or 'variable_equals' (Target = variable name, Value = expected value).",
    "if_else": "Optional - marks the steps that run when the matching If's condition was false.",
    "if_end": "Ends the conditional block started by the matching If.",
}
CONDITION_TYPES = ["element_visible", "text_visible", "variable_equals"]
DEFAULT_STEP_TIMEOUT_MS = 10000
BROWSER_CHOICES = ["chromium", "firefox", "webkit"]
BROWSER_LABELS = {"chromium": "Chromium", "firefox": "Firefox", "webkit": "WebKit"}
SENSITIVE_LABEL_HINTS = ("password", "pwd", "pin", "otp", "secret", "token", "cvv", "ssn")
SENSITIVE_VALUE_MASK = "•••• (masked - supplied at run time)"

FEASIBILITY_SYSTEM_PROMPT = """You are a QA automation feasibility reviewer for a lightweight, \
Playwright-based web automation runner. The runner can ONLY do these things: navigate to a URL, \
click an element (by CSS selector or visible text), type into a field, wait for text/an element to \
appear, assert text is visible, pause, and take a screenshot. It CANNOT solve CAPTCHAs, handle \
OTP/2FA codes, read email/SMS, do visual/pixel comparison, interact with native OS dialogs, or judge \
subjective visual quality.

You will be given one or more manual QA test cases (title, steps, expected result). For EACH one, \
assess whether it can be automated with this runner. Return ONLY a valid JSON array (no prose, no \
markdown fences) - one object per test case, in the same order given, each with exactly these keys:
"title" (short string), "automatable" (exactly one of "yes", "partial", "no"), "confidence" (exactly \
one of "high", "medium", "low"), "required_test_data" (array of short snake_case field names this \
test case needs real values for at run time, e.g. ["username","password"] - empty array if none), \
"blocking_reasons" (array of short strings describing anything that can't be automated with this \
runner - empty array if fully automatable), "notes" (one short sentence explaining the assessment)."""

STEP_GEN_SYSTEM_PROMPT = """You convert QA test material into a browser automation recipe for a \
simple step runner. You will be given EITHER (a) a manual QA test case (title, steps, expected \
result) OR (b) the source code of an already-recorded Playwright script - work from whichever you \
are given. The runner supports exactly these step types: goto (value=URL), click (target=CSS \
selector OR leave blank and put visible text in value), fill (target=CSS selector, value=text to \
type), wait_for_text (value=text), wait_for_selector (target=CSS selector), assert_text_visible \
(value=text), wait (value=milliseconds as a string), screenshot (value=a short label). Only ever use \
these 8 step types.

For any "fill" step whose value is a piece of real test data the user will need to supply themselves \
(a login name, password, account/order number, email address, etc. - not a fixed label or button \
text), set "needs_data" to true and "data_label" to a short snake_case name for that field (e.g. \
"username", "password"), and set "value" to an EMPTY string - never copy the real captured value \
into the output for a field like this, even if you can see it in the source. If you see a \
placeholder like "<REDACTED - looked like a sensitive field>" already in the source in place of a \
value, that confirms it's sensitive - still set needs_data=true, data_label appropriately, and value \
to "". For every other "fill" step, set "needs_data" to false and "data_label" to "".

Return ONLY a valid JSON array (no markdown fences, no prose) of step objects, each with exactly \
these keys: "type", "target" (CSS selector or empty string), "value" (text/URL/ms/label or empty \
string), "needs_data" (true/false), "data_label" (string, empty if needs_data is false). Keep it to a \
reasonable number of steps (roughly 3-15). If the input doesn't give you enough concrete detail (real \
selectors, exact button text) to automate reliably, still produce your best-effort steps using the \
visible text/labels mentioned."""


def prettify_path(path):
    """Same display logic as app.py's/reports.py's prettify_path (collapses the home directory
    down to its parent + '...' so a real username never shows up on screen) - kept as its own small
    copy here rather than imported, since importing anything from app.py would re-run its entire
    top-level script a second time (see ai_client.py's docstring)."""
    home = os.path.expanduser("~")
    if home and path.startswith(home):
        parent = os.path.dirname(home.rstrip("/\\")) or home
        return f"{parent}{os.sep}...{path[len(home):]}"
    return path


def _redact_sensitive_literals(raw_source):
    """Best-effort scrub of a raw Playwright codegen script BEFORE it is ever shown on screen,
    persisted to disk, or sent to the AI for normalization. Live recording captures whatever was
    actually typed, including a real password/OTP/etc. if one was typed during recording - this
    looks for .fill(...)/.type(...)/.press_sequentially(...) calls whose selector argument suggests
    a sensitive field (matches SENSITIVE_LABEL_HINTS) and replaces the literal value with a
    placeholder. Regex-based and intentionally conservative - it can miss an unusually-named
    selector, so treat any live recording as potentially containing something sensitive regardless."""
    pattern = re.compile(r'(\.(?:fill|type|press_sequentially)\(\s*"([^"]*)"\s*,\s*)"([^"]*)"')

    def _sub(m):
        prefix, selector = m.group(1), m.group(2)
        if any(h in selector.lower() for h in SENSITIVE_LABEL_HINTS):
            return f'{prefix}"<REDACTED - looked like a sensitive field>"'
        return m.group(0)

    return pattern.sub(_sub, raw_source or "")


# =====================================================================================
# Disk persistence - every automation artifact (recordings, generated scripts, run reports) is
# saved under the ACTIVE PROJECT's own folder, alongside Scout's other per-project outputs (test
# cases, knowledge graphs, traceability matrices) - so it survives logout/restart just like those
# do, rather than disappearing at the end of the session. A JSON index per artifact type holds the
# metadata (and, for recordings/scripts, the content itself for quick re-reading), and the actual
# .py/.html files are ALSO written out individually so they show up as real files a user can find
# by browsing the project folder directly, not just through Scout's own UI.
# =====================================================================================
def _automation_subdir(name):
    """Returns <project folder>/automation/<name>, creating it if needed - or None if there's no
    active project yet (shouldn't normally happen, since Scout requires picking a project before
    any feature page is reachable, but this is a safe fallback rather than a crash either way)."""
    base = st.session_state.get("active_project_dir")
    if not base:
        return None
    d = os.path.join(base, "automation", name)
    os.makedirs(d, exist_ok=True)
    return d


def _load_index(name, filename):
    d = _automation_subdir(name)
    if not d:
        return []
    path = os.path.join(d, filename)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception:
        return []


def _save_index(name, filename, items):
    d = _automation_subdir(name)
    if not d:
        return
    with open(os.path.join(d, filename), "w") as f:
        json.dump(items, f, indent=2)


def _get_repo_entries():
    """The Recording repo, lazily loaded from disk once per session then cached in session_state -
    every recording ever made for this project, not just the most recent one."""
    if st.session_state.get("waut_repo_cache") is None:
        st.session_state["waut_repo_cache"] = _load_index("recordings", "repo_index.json")
    return st.session_state["waut_repo_cache"]


def _persist_repo_entries(entries):
    st.session_state["waut_repo_cache"] = entries
    _save_index("recordings", "repo_index.json", entries)


def _add_recording_to_repo(url, redacted_source):
    """Adds a freshly-recorded (already-redacted) script as a new repo entry, writes it out as its
    own .py file under the project folder, and persists the updated index - called the moment a
    recording finishes, so it's never lost even if the user never gets around to sending it to
    Feasibility Check."""
    entries = _get_repo_entries()
    entry_id = f"rec_{int(time.time() * 1000)}"
    d = _automation_subdir("recordings")
    if d:
        try:
            with open(os.path.join(d, f"{entry_id}.py"), "w") as f:
                f.write(redacted_source)
        except OSError:
            pass
    entry = {
        "id": entry_id,
        "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "url": url,
        "raw_source": redacted_source,
        "steps": None,
        "sent_to_feasibility": False,
    }
    entries = [entry] + entries
    _persist_repo_entries(entries)
    return entry


def _update_repo_entry(entry_id, **fields):
    entries = _get_repo_entries()
    for e in entries:
        if e.get("id") == entry_id:
            e.update(fields)
            break
    _persist_repo_entries(entries)


def _delete_repo_entry(entry_id):
    entries = [e for e in _get_repo_entries() if e.get("id") != entry_id]
    _persist_repo_entries(entries)
    d = _automation_subdir("recordings")
    if d:
        try:
            os.remove(os.path.join(d, f"{entry_id}.py"))
        except OSError:
            pass


def _save_generated_script(title, start_url, steps, script_text):
    """Saves a version of a generated/edited script to the project folder - both as a real .py
    file and as an entry in the scripts index, so past versions remain browsable/downloadable."""
    entries = _load_index("scripts", "scripts_index.json")
    entry_id = f"script_{int(time.time() * 1000)}"
    d = _automation_subdir("scripts")
    if d:
        try:
            with open(os.path.join(d, f"{entry_id}.py"), "w") as f:
                f.write(script_text)
        except OSError:
            pass
    entry = {
        "id": entry_id, "title": title, "start_url": start_url, "steps": steps,
        "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    entries = [entry] + entries
    _save_index("scripts", "scripts_index.json", entries)
    return entry


def _save_run_report(title, start_url, browser_name, headless, results=None, screenshots=None,
                      batch_zip_bytes=None, batch_summary=None):
    """Auto-saves every completed run (single or batch) to the project folder, the same way
    Scout's other features auto-save on generate rather than only on an explicit download click."""
    entries = _load_index("reports", "reports_index.json")
    entry_id = f"run_{int(time.time() * 1000)}"
    d = _automation_subdir("reports")
    if d:
        run_dir = os.path.join(d, entry_id)
        try:
            os.makedirs(run_dir, exist_ok=True)
            if batch_zip_bytes is not None:
                with open(os.path.join(run_dir, "batch_run.zip"), "wb") as f:
                    f.write(batch_zip_bytes)
            else:
                html_report = build_html_report(title, "", start_url, browser_name, headless,
                                                 results or [], screenshots or {})
                with open(os.path.join(run_dir, "report.html"), "w") as f:
                    f.write(html_report)
                with open(os.path.join(run_dir, "report.json"), "w") as f:
                    json.dump(results or [], f, indent=2)
                shots_dir = os.path.join(run_dir, "screenshots")
                os.makedirs(shots_dir, exist_ok=True)
                for label, png in (screenshots or {}).items():
                    with open(os.path.join(shots_dir, f"{label}.png"), "wb") as f:
                        f.write(png)
        except OSError:
            pass
    if batch_summary is not None:
        passed = sum(1 for r in batch_summary if not r.get("launch_error")
                      and r.get("passed") == r.get("total") and r.get("total"))
        total = len(batch_summary)
    else:
        passed = sum(1 for r in (results or []) if r.get("status") == "Pass")
        total = len(results or [])
    entry = {
        "id": entry_id, "title": title, "start_url": start_url, "browser": browser_name,
        "headless": headless, "passed": passed, "total": total, "batch": batch_summary is not None,
        "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    entries = [entry] + entries
    _save_index("reports", "reports_index.json", entries)
    return entry


# =====================================================================================
# Test case collection - the three entry points feed a common list of {"title", "steps_text",
# "expected"} dicts before feasibility/step-generation ever sees them.
# =====================================================================================
def _cases_from_scout_rows(picked_indices):
    rows = st.session_state.get("rows") or []
    cases = []
    for i in picked_indices:
        r = rows[i]
        cases.append({"title": r.get("title", "") or f"Test case {i}",
                       "steps_text": r.get("steps", ""), "expected": r.get("expected_result", "")})
    return cases


def _cases_from_pasted_text(text):
    """Splits on a line of three-or-more dashes if present (multiple pasted cases); otherwise
    treats the whole block as one case."""
    blocks = [b.strip() for b in __import__("re").split(r"\n\s*-{3,}\s*\n", text) if b.strip()]
    if not blocks:
        return []
    cases = []
    for b in blocks:
        first_line = b.splitlines()[0].strip() if b.splitlines() else "Pasted test case"
        cases.append({"title": first_line[:80] or "Pasted test case", "steps_text": b, "expected": ""})
    return cases


def _steps_to_readable_text(steps):
    """Turns a step list into a plain-English numbered summary - used as the "steps_text" for a
    recorded flow's candidate test case, so Feasibility Check has something to read that isn't raw
    Playwright source. Not fed to any AI - purely deterministic string formatting."""
    lines = []
    for i, s in enumerate(steps, start=1):
        s_type = s.get("type", "")
        target = (s.get("target") or "").strip()
        value = (s.get("value") or "").strip()
        where = f" '{target}'" if target else (f" '{value}'" if s_type in ("click", "wait_for_text",
                                                 "assert_text_visible") else "")
        extra = f" (needs test data: {s.get('data_label')})" if s.get("needs_data") else ""
        if s_type == "goto":
            lines.append(f"{i}. Go to {value}")
        elif s_type == "fill":
            if s.get("needs_data"):
                fill_value = f"<{s.get('data_label', 'value')}>"
            else:
                fill_value = repr(value)
            lines.append(f"{i}. Fill{where} with {fill_value}{extra}")
        else:
            lines.append(f"{i}. {s_type.replace('_', ' ').capitalize()}{where}{extra}")
    return "\n".join(lines)


def _cases_from_upload(file):
    """Best-effort column matching against Title/Steps/Expected Result - tolerant of common header
    variants since this is meant to accept exports from other tools, not just Scout's own format."""
    name = (file.name or "").lower()
    try:
        df = pd.read_csv(file) if name.endswith(".csv") else pd.read_excel(file)
    except Exception as e:
        return None, str(e)
    cols = {c.lower().strip(): c for c in df.columns}

    def _find(*keys):
        for k in keys:
            for lc, orig in cols.items():
                if k in lc:
                    return orig
        return None

    title_col = _find("title", "test case", "name")
    steps_col = _find("step", "description")
    expected_col = _find("expected")
    if title_col is None and steps_col is None:
        return None, "Couldn't find a Title or Steps column - expected headers like 'Title', 'Steps', 'Expected Result'."
    cases = []
    for _, row in df.iterrows():
        cases.append({
            "title": str(row.get(title_col, "")).strip() if title_col else "Uploaded test case",
            "steps_text": str(row.get(steps_col, "")).strip() if steps_col else "",
            "expected": str(row.get(expected_col, "")).strip() if expected_col else "",
        })
    return cases, None


# =====================================================================================
# Deterministic Playwright .py script generation from a step list - never AI-generated text, so
# the output is always guaranteed syntactically valid Python.
# =====================================================================================
def _step_to_script_lines(i, step):
    """Returns bare, unindented statement lines for one step - the caller applies indentation
    uniformly, since these lines always land at the same nesting level inside run()'s `with` block."""
    s_type = step.get("type", "")
    target = (step.get("target") or "").strip()
    value = (step.get("value") or "").strip()
    needs_data = bool(step.get("needs_data"))
    data_label = (step.get("data_label") or "").strip()
    lines = [f"# Step {i}: {s_type}" + (f" (uses test data: {data_label})" if needs_data else "")]
    value_expr = f'TEST_DATA["{data_label}"]' if needs_data and data_label else json.dumps(value)
    target_expr = json.dumps(target)
    if s_type == "goto":
        lines.append(f"page.goto({value_expr})")
    elif s_type == "click":
        if target:
            lines.append(f"page.locator({target_expr}).first.click(timeout={DEFAULT_STEP_TIMEOUT_MS})")
        else:
            lines.append(f"page.get_by_text({value_expr}).first.click(timeout={DEFAULT_STEP_TIMEOUT_MS})")
    elif s_type == "fill":
        lines.append(f"page.locator({target_expr}).first.fill({value_expr}, timeout={DEFAULT_STEP_TIMEOUT_MS})")
    elif s_type == "wait_for_text":
        lines.append(f"page.get_by_text({value_expr}).first.wait_for(timeout={DEFAULT_STEP_TIMEOUT_MS})")
    elif s_type == "wait_for_selector":
        lines.append(f"page.locator({target_expr}).first.wait_for(timeout={DEFAULT_STEP_TIMEOUT_MS})")
    elif s_type == "assert_text_visible":
        lines.append(f"assert page.get_by_text({value_expr}).first.is_visible(), "
                      f"\"Text {value!r} was not visible on the page.\"")
    elif s_type == "wait":
        ms = value or "1000"
        lines.append(f"page.wait_for_timeout({ms})")
    elif s_type == "screenshot":
        label = value or f"step_{i}"
        lines.append(f"page.screenshot(path=f\"screenshots/{label}.png\")")
    else:
        lines.append(f"# Unknown step type '{s_type}' - skipped")
    return lines


def _condition_expr(step):
    """Turns an if_start step's condition into a real Python boolean expression for the generated
    script - element_visible checks a selector, text_visible checks visible text, variable_equals
    compares a stored SCRIPT_VARS entry to an expected value."""
    condition = (step.get("condition") or "element_visible").strip()
    target = (step.get("target") or "").strip()
    value = (step.get("value") or "").strip()
    if condition == "text_visible":
        return f"page.get_by_text({json.dumps(value)}).first.is_visible()"
    elif condition == "variable_equals":
        return f"str(SCRIPT_VARS.get({json.dumps(target)}, \"\")) == {json.dumps(value)}"
    return f"page.locator({json.dumps(target)}).first.is_visible()"


def _steps_to_indented_lines(steps):
    """Walks the step list once, emitting (extra_indent_level, line) tuples. if_start/if_else/
    if_end change the indent level for everything between them; every other step type (including
    the new set_variable) emits its normal statement(s) at the current level. An if_start with no
    matching if_end is NOT a syntax problem - Python blocks are defined purely by indentation, so
    an unclosed if just means every remaining step stays nested inside that condition, which is
    still guaranteed-valid Python to run (the UI separately warns if If/If End counts don't match,
    so the user can fix it if that wasn't intended)."""
    out = []
    depth = 0
    # Each open "if" gets a frame: whether an ANCESTOR block was already being skipped when this
    # if was entered (fixed for the whole if/else), and the if's own condition result (used only to
    # decide what if_else should do). This is enough to compute, for any step, whether it's
    # currently inside a "false" branch - see _run_recipe's mirror of this same logic.
    for i, step in enumerate(steps, start=1):
        s_type = step.get("type", "")
        if s_type == "if_start":
            out.append((depth, f"# Step {i}: if {_condition_expr(step)}"))
            out.append((depth, f"if {_condition_expr(step)}:"))
            depth += 1
        elif s_type == "if_else":
            depth = max(0, depth - 1)
            out.append((depth, f"# Step {i}: else"))
            out.append((depth, "else:"))
            depth += 1
        elif s_type == "if_end":
            depth = max(0, depth - 1)
        elif s_type == "set_variable":
            name = (step.get("target") or "var").strip() or "var"
            needs_data = bool(step.get("needs_data"))
            data_label = (step.get("data_label") or "").strip()
            value_expr = (f'TEST_DATA["{data_label}"]' if needs_data and data_label
                          else json.dumps((step.get("value") or "")))
            out.append((depth, f"# Step {i}: set_variable ({name})"
                                + (f" (uses test data: {data_label})" if needs_data else "")))
            out.append((depth, f'SCRIPT_VARS["{name}"] = {value_expr}'))
        else:
            for ln in _step_to_script_lines(i, step):
                out.append((depth, ln))
    return out


def render_script_text(test_title, description, start_url, steps, browser_name="chromium"):
    data_labels = sorted({(s.get("data_label") or "").strip() for s in steps
                           if s.get("needs_data") and (s.get("data_label") or "").strip()})
    uses_variables = any(s.get("type") in ("set_variable", "if_start") for s in steps)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    header = [
        '"""',
        f"Scout-generated Playwright automation script",
        f"Test: {test_title}",
        f"Description: {description}" if description else "",
        f"Generated: {generated}",
        "Framework: Playwright (Python, sync API)",
        "",
    ]
    if data_labels:
        header.append("Required test data (fill in TEST_DATA below before running):")
        header.extend(f"  - {d}" for d in data_labels)
        header.append("")
    header += [
        "Run standalone with:",
        "    pip install playwright",
        "    playwright install",
        "    python this_script.py",
        '"""',
        "from playwright.sync_api import sync_playwright",
        "",
        "# TODO: supply real values before running standalone",
        "TEST_DATA = {",
    ]
    header += [f'    "{d}": "",' for d in data_labels]
    header += ["}"]
    if uses_variables:
        header += ["", "# Variables set by 'set_variable' steps and read by 'if' conditions:",
                    "SCRIPT_VARS = {}"]
    header += ["", f'def run(headless=True, browser_name="{browser_name}"):',
               "    with sync_playwright() as p:",
               "        browser = getattr(p, browser_name).launch(headless=headless)",
               "        page = browser.new_page()",
               f"        page.goto({json.dumps(start_url)})"]
    # Every step statement lands at the same base nesting level as the initial page.goto() above
    # (8 spaces: inside run()'s 4-space body, inside the `with` block's own 4-space body), PLUS 4
    # more spaces per level of if/else nesting reported by _steps_to_indented_lines - applied
    # uniformly here rather than baked into _step_to_script_lines, so indentation can't drift.
    body = []
    for extra_depth, ln in _steps_to_indented_lines(steps):
        body.append("        " + ("    " * extra_depth) + ln)
    footer = ["        browser.close()", "", 'if __name__ == "__main__":', "    run()"]
    lines = [ln for ln in header if ln is not None]
    lines += body
    lines += footer
    return "\n".join(lines)


# =====================================================================================
# Recording - launches Playwright's own codegen tool as a real, visible browser window on THIS
# machine. Requires a real display; see _display_likely_available().
# =====================================================================================
def _display_likely_available():
    """Best-effort heuristic, not a guarantee - the actual launch attempt is always wrapped in a
    try/except regardless, so a wrong guess here can't crash anything, just mislabel a caption."""
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _record_error_is_missing_browser(raw_error):
    """True when the recorder failed because Playwright's own browser binaries were never
    downloaded on this machine (a one-time `playwright install` step) - a very common first-run
    failure, distinct from every other reason recording could fail, and worth a much friendlier
    message than the raw Node stack trace."""
    if not raw_error:
        return False
    haystack = raw_error.lower()
    return "executable doesn't exist" in haystack or "playwright install" in haystack


def _run_record_job(job, url):
    """Background-thread worker: launches `playwright codegen <url>`, which opens a REAL browser
    window for the user to interact with live and blocks until they close it. Runs on a background
    thread (see bg_jobs.py) since that can be many minutes and must not tie up Streamlit's script
    run or get killed by an unrelated rerun."""
    job["note"] = "Opening a real browser window for you to record in - close it when you're done."
    fd, path = tempfile.mkstemp(suffix=".py")
    os.close(fd)
    cmd = [sys.executable, "-m", "playwright", "codegen", url, "-o", path, "--target", "python"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    except Exception as e:
        job["result"] = {"error": str(e), "script_source": None}
        job["progress"] = 1.0
        job["note"] = "Done."
        return
    try:
        with open(path, "r") as f:
            source = f.read()
    except Exception:
        source = None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if proc.returncode != 0 and not source:
        job["result"] = {"error": proc.stderr[-800:] if proc.stderr else "Recorder exited without output.",
                          "script_source": None}
    else:
        job["result"] = {"error": None, "script_source": source}
    job["progress"] = 1.0
    job["note"] = "Done."


# =====================================================================================
# Execution engine - runs a step recipe against a real browser via Playwright's sync API. Shared by
# every entry point (Scout TC, manual TC, recorded-then-normalized script) since all of them are
# reduced to the same step-list shape before this runs.
# =====================================================================================
def _try_launch_check(browser_name, headless):
    if sync_playwright is None:
        return False, "import"
    try:
        with sync_playwright() as p:
            browser = getattr(p, browser_name).launch(headless=headless)
            browser.close()
        return True, None
    except Exception as e:
        return False, str(e)


# =====================================================================================
# Environment Check - a one-click diagnostic + auto-fix for the single most common first-run
# failure across recording, Execute & Report, and (previously) the raw Node error a user could
# hit if Playwright's own browser binaries were never downloaded on this machine. That download is
# separate from `pip install playwright` and easy to miss, so this gives a real answer ("is this
# ready right now?") instead of making the user discover it by hitting Start recording and reading
# a stack trace. Placed as the FIRST tab, ahead of Feasibility Check, so it's the natural first
# stop before doing anything that needs a real browser.
# =====================================================================================
def _check_environment():
    """Deterministic, non-AI check: for each Playwright browser engine, actually try a real
    (headless) launch-and-close - the only reliable way to know the binary is present and
    runnable, since Playwright ships them outside of pip. Reuses _try_launch_check so this reports
    exactly what recording/execution would themselves hit."""
    if sync_playwright is None:
        return {"import_error": PLAYWRIGHT_IMPORT_ERROR, "browsers": {}}
    browsers = {}
    for name in BROWSER_CHOICES:
        ok, err = _try_launch_check(name, headless=True)
        browsers[name] = {"ok": ok, "error": err}
    return {"import_error": None, "browsers": browsers}


def _run_env_check_job(job):
    """Background-thread worker (see bg_jobs.py) - a launch attempt can hang for several seconds
    per browser if something is wrong, so this must not block Streamlit's script run."""
    job["note"] = "Checking Playwright and browser binaries on this machine..."
    job["result"] = _check_environment()
    job["progress"] = 1.0
    job["note"] = "Done."


def _run_env_fix_job(job, missing_browsers):
    """Background-thread worker: runs `playwright install <missing browsers>` - the exact,
    official fix for the missing-binary error - then immediately re-checks so the user sees an
    up-to-date result without a second manual click. Downloads can take a minute or two on a slow
    connection, hence the generous timeout; if it fails (no internet, blocked by a proxy/firewall,
    no permission on this machine, out of disk space), the real install output is preserved so the
    UI can show it and fall back to giving the exact manual command to run instead."""
    job["note"] = f"Installing: {', '.join(BROWSER_LABELS.get(b, b) for b in missing_browsers)}..."
    cmd = [sys.executable, "-m", "playwright", "install"] + list(missing_browsers)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    except Exception as e:
        job["result"] = {"install_error": str(e), "install_log": None, "recheck": None}
        job["progress"] = 1.0
        job["note"] = "Done."
        return
    install_log = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    job["note"] = "Re-checking..."
    recheck = _check_environment()
    install_error = None
    if proc.returncode != 0:
        install_error = proc.stderr[-1500:] if proc.stderr else f"Installer exited with code {proc.returncode}."
    job["result"] = {"install_error": install_error, "install_log": install_log[-4000:], "recheck": recheck}
    job["progress"] = 1.0
    job["note"] = "Done."


def _render_env_check_tab():
    st.caption("Recording and Execute & Report both need Playwright's own browser binaries "
               "downloaded on THIS machine - a one-time step that's separate from installing the "
               "Playwright Python package, and the single most common reason either one fails on a "
               "fresh setup. Run this check any time you see a \"browser not found\"/\"executable "
               "doesn't exist\" style error, or before using recording for the first time.")

    if PLAYWRIGHT_IMPORT_ERROR:
        st.error("The Playwright Python package itself isn't installed in this environment: "
                  f"{PLAYWRIGHT_IMPORT_ERROR}")
        st.info("Run this in a terminal where Scout's Python environment is active, then restart "
                "Scout:\n\n```\npip install playwright\n```")
        return

    check_job = bg_jobs.get("waut_env_check_job")
    fix_job = bg_jobs.get("waut_env_fix_job")

    if check_job and check_job["status"] == "running":
        st.info("Checking Chromium, Firefox, and WebKit...")
        bg_jobs.poll_and_rerun()
        return
    if fix_job and fix_job["status"] == "running":
        st.info("Installing the missing browser(s) - this can take a minute or two on a first "
                "run. You can leave this tab; the result appears here once it's done.")
        bg_jobs.poll_and_rerun()
        return

    if check_job and check_job["status"] in ("done", "error"):
        result, messages, err = bg_jobs.finish("waut_env_check_job")
        bg_jobs.replay_messages(messages)
        if err:
            st.error(f"Check failed unexpectedly: {err}")
        elif result:
            st.session_state["waut_env_last_result"] = result

    if fix_job and fix_job["status"] in ("done", "error"):
        result, messages, err = bg_jobs.finish("waut_env_fix_job")
        bg_jobs.replay_messages(messages)
        if err:
            st.error(f"Install failed unexpectedly: {err}")
        elif result:
            if result.get("install_error"):
                st.error("Automatic install didn't finish cleanly.")
                with st.expander("Install log / error details", expanded=True):
                    st.code(result.get("install_log") or result["install_error"])
                st.info("Common causes: no internet access on this machine, a company firewall/"
                         "proxy blocking the download, not enough disk space, or no permission to "
                         "write to Playwright's cache folder. Try running this yourself in a "
                         "terminal where Scout is installed:\n\n```\nplaywright install\n```\n\n"
                         "If it still fails, ask whoever manages this machine to run that command "
                         "with the access it needs.")
            else:
                st.success("Install finished.")
                with st.expander("Install log"):
                    st.code(result.get("install_log") or "(no output)")
            if result.get("recheck"):
                st.session_state["waut_env_last_result"] = result["recheck"]

    if st.button("\U0001F50D Check environment", key="waut_env_check_btn"):
        bg_jobs.start("waut_env_check_job", _run_env_check_job)
        st.rerun()

    result = st.session_state.get("waut_env_last_result")
    if not result:
        st.caption("Click \"Check environment\" to see whether recording and Execute & Report can "
                   "run on this machine right now.")
        return

    st.markdown("**Browser binaries**")
    missing = []
    for name in BROWSER_CHOICES:
        info = result.get("browsers", {}).get(name, {})
        label = BROWSER_LABELS.get(name, name)
        if info.get("ok"):
            st.success(f"{label}: ready")
        else:
            missing.append(name)
            st.error(f"{label}: not available")
            if info.get("error") and info["error"] != "import":
                with st.expander(f"{label} error details"):
                    st.code(info["error"])

    if missing:
        missing_labels = ", ".join(BROWSER_LABELS.get(m, m) for m in missing)
        if st.button(f"\U0001F6E0️ Install missing ({missing_labels})", key="waut_env_fix_btn"):
            bg_jobs.start("waut_env_fix_job", _run_env_fix_job, missing)
            st.rerun()
        st.caption("This runs the official `playwright install` command for you and re-checks "
                   "automatically. If it can't (no internet/firewall/permissions on this machine), "
                   "it will show the exact manual command to run instead.")
    else:
        st.success("All set - Chromium, Firefox, and WebKit are all ready for recording and "
                   "Execute & Report.")


def _eval_condition(step, page, variables):
    """Runtime mirror of _condition_expr - evaluates an if_start step's condition against the
    live page/variables. Wrapped in try/except so a selector that simply isn't there yet just
    evaluates to False (a normal "not visible" outcome), never a crash."""
    condition = (step.get("condition") or "element_visible").strip()
    target = (step.get("target") or "").strip()
    value = (step.get("value") or "").strip()
    try:
        if condition == "text_visible":
            return bool(page.get_by_text(value).first.is_visible())
        elif condition == "variable_equals":
            return str(variables.get(target, "")) == value
        return bool(page.locator(target).first.is_visible())
    except Exception:
        return False


def _run_recipe(start_url, steps, data_values, browser_name="chromium", headless=True):
    """Returns (step_results, screenshots, launch_error). data_values is a dict of
    data_label -> real value, substituted in for any step with needs_data=True at run time -
    the placeholder/blank value from step generation is never actually sent to the page.

    Mirrors _steps_to_indented_lines' if/else/if_end bookkeeping at runtime using a simple stack:
    each open "if" pushes a frame recording whether an ancestor block was already being skipped
    (fixed for the whole if/else) and this if's own condition result (used only to flip on
    if_else). Any step encountered while the top of the stack says "skip" is recorded with status
    "Skipped" rather than actually run - so the report always shows exactly which branch executed."""
    launch_ok, launch_err = _try_launch_check(browser_name, headless)
    if not launch_ok:
        return [], {}, launch_err

    step_results = []
    screenshots = {}
    variables = {}
    if_stack = []  # each frame: {"ancestor_skip": bool, "cond_result": bool|None, "skip": bool}

    with sync_playwright() as p:
        browser = getattr(p, browser_name).launch(headless=headless)
        page = browser.new_page()
        page.set_default_timeout(DEFAULT_STEP_TIMEOUT_MS)
        try:
            page.goto(start_url, timeout=DEFAULT_STEP_TIMEOUT_MS)
        except Exception as e:
            browser.close()
            return [{"step": 0, "type": "goto (initial)", "target": start_url, "status": "Fail",
                     "detail": str(e), "elapsed": 0.0}], {}, None

        for i, step in enumerate(steps, start=1):
            t0 = time.monotonic()
            s_type = step.get("type", "")
            target = (step.get("target") or "").strip()
            needs_data = bool(step.get("needs_data"))
            data_label = (step.get("data_label") or "").strip()
            currently_skipping = if_stack[-1]["skip"] if if_stack else False

            # Control-flow markers are always processed (even while skipping, so nesting stays
            # correct) - everything else is skipped outright while inside a false branch.
            if s_type == "if_start":
                ancestor_skip = currently_skipping
                cond_result = None if ancestor_skip else _eval_condition(step, page, variables)
                skip = ancestor_skip or (cond_result is False)
                if_stack.append({"ancestor_skip": ancestor_skip, "cond_result": cond_result, "skip": skip})
                detail = "(inside a skipped block)" if ancestor_skip else f"Condition: {cond_result}"
                step_results.append({"step": i, "type": "if", "target": target or step.get("value", ""),
                                      "status": "Info", "detail": detail, "elapsed": 0.0})
                continue
            elif s_type == "if_else":
                if if_stack:
                    frame = if_stack[-1]
                    frame["skip"] = True if frame["ancestor_skip"] else bool(frame["cond_result"])
                    detail = "Running else branch" if not frame["skip"] else "(else branch skipped)"
                else:
                    detail = "(stray 'else' with no matching 'if' - ignored)"
                step_results.append({"step": i, "type": "else", "target": "", "status": "Info",
                                      "detail": detail, "elapsed": 0.0})
                continue
            elif s_type == "if_end":
                if if_stack:
                    if_stack.pop()
                step_results.append({"step": i, "type": "if_end", "target": "", "status": "Info",
                                      "detail": "", "elapsed": 0.0})
                continue

            if currently_skipping:
                step_results.append({"step": i, "type": s_type, "target": target, "status": "Skipped",
                                      "detail": "(condition was false)", "elapsed": 0.0})
                continue

            # If this step is flagged as needing real test data, substitute the value supplied at
            # run time (Execute & Report tab) instead of whatever placeholder step-generation put
            # in "value" - that placeholder is never actually sent to the page.
            if needs_data and data_label:
                value = (data_values.get(data_label, "") or "").strip()
            else:
                value = (step.get("value") or "").strip()
            detail = ""
            status = "Pass"
            try:
                if s_type == "goto":
                    page.goto(value, timeout=DEFAULT_STEP_TIMEOUT_MS)
                elif s_type == "click":
                    if target:
                        page.locator(target).first.click(timeout=DEFAULT_STEP_TIMEOUT_MS)
                    else:
                        page.get_by_text(value).first.click(timeout=DEFAULT_STEP_TIMEOUT_MS)
                elif s_type == "fill":
                    page.locator(target).first.fill(value, timeout=DEFAULT_STEP_TIMEOUT_MS)
                elif s_type == "wait_for_text":
                    page.get_by_text(value).first.wait_for(timeout=DEFAULT_STEP_TIMEOUT_MS)
                elif s_type == "wait_for_selector":
                    page.locator(target).first.wait_for(timeout=DEFAULT_STEP_TIMEOUT_MS)
                elif s_type == "assert_text_visible":
                    visible = page.get_by_text(value).first.is_visible()
                    if not visible:
                        raise AssertionError(f"Text '{value}' was not visible on the page.")
                elif s_type == "wait":
                    page.wait_for_timeout(float(value) if value else 1000)
                elif s_type == "screenshot":
                    label = value or f"step_{i}"
                    screenshots[label] = page.screenshot()
                    detail = f"Captured as '{label}'"
                elif s_type == "set_variable":
                    var_name = target or "var"
                    variables[var_name] = value
                    detail = f"{var_name} = {value!r}" if not (needs_data and data_label) else f"{var_name} = <{data_label}>"
                else:
                    status = "Fail"
                    detail = f"Unknown step type: {s_type}"
            except Exception as e:
                status = "Fail"
                detail = str(e)
            elapsed = time.monotonic() - t0
            display_val = (f"{target} [data: {data_label}]" if needs_data and data_label
                            else (target or value))
            step_results.append({"step": i, "type": s_type, "target": display_val,
                                  "status": status, "detail": detail, "elapsed": round(elapsed, 2)})

        try:
            screenshots["final"] = page.screenshot(full_page=True)
        except Exception:
            pass
        browser.close()
    return step_results, screenshots, None


def _run_execute_job(job, start_url, steps, data_values, browser_name, headless, auth_email):
    job["note"] = f"Launching {browser_name} ({'headless' if headless else 'headed'}) and running the recipe..."
    results, screenshots, launch_error = _run_recipe(start_url, steps, data_values, browser_name, headless)
    if launch_error:
        job["result"] = {"launch_error": launch_error, "results": None, "screenshots": None}
    else:
        auth.log_usage(auth_email, "web_automation_run", start_url)
        auth.log_event(auth_email, "web_automation_run", start_url, browser_name)
        job["result"] = {"launch_error": None, "results": results, "screenshots": screenshots}
    job["progress"] = 1.0
    job["note"] = "Done."


# =====================================================================================
# Self-contained HTML report - steps, description, pass/fail, and every screenshot embedded inline
# as base64 so the single .html file has no external dependencies.
# =====================================================================================
def build_html_report(test_title, description, start_url, browser_name, headless, results, screenshots):
    # "Info" rows are if/else/if_end markers, not real actions - excluded from the pass ratio so a
    # script with conditional logic doesn't look artificially worse than one without.
    real_results = [r for r in results if r["status"] not in ("Info",)]
    passed = sum(1 for r in real_results if r["status"] == "Pass")
    total = len(real_results)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows_html = []
    status_colors = {
        "Pass": ("#166534", "#DCFCE7"), "Fail": ("#991B1B", "#FEE2E2"),
        "Skipped": ("#92400E", "#FEF3C7"), "Info": ("#334155", "#E2E8F0"),
    }
    for r in results:
        badge_color, badge_bg = status_colors.get(r["status"], ("#991B1B", "#FEE2E2"))
        rows_html.append(
            f"<tr><td>{r['step']}</td><td>{r['type']}</td><td>{r['target']}</td>"
            f"<td><span style='background:{badge_bg};color:{badge_color};padding:2px 10px;"
            f"border-radius:999px;font-weight:600;font-size:12px;'>{r['status']}</span></td>"
            f"<td>{r['elapsed']}s</td><td>{r['detail']}</td></tr>"
        )
    shots_html = []
    for label, png in (screenshots or {}).items():
        b64 = base64.b64encode(png).decode("ascii")
        shots_html.append(
            f"<div style='margin-bottom:24px;'><div style='font-weight:600;margin-bottom:6px;'>"
            f"{label}</div><img src='data:image/png;base64,{b64}' "
            f"style='max-width:100%;border:1px solid #E2E8F0;border-radius:8px;'/></div>"
        )
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Scout Automation Report - {test_title}</title>
<style>
body {{ font-family: -apple-system, Segoe UI, Roboto, Arial, sans-serif; background:#F8FAFC; color:#0F172A; margin:0; padding:32px; }}
.card {{ background:#FFFFFF; border:1px solid #E2E8F0; border-radius:12px; padding:24px; max-width:960px; margin:0 auto 24px; }}
h1 {{ font-size:22px; margin:0 0 4px; }}
.meta {{ color:#64748B; font-size:13px; margin-bottom:16px; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid #F1F5F9; }}
th {{ color:#64748B; font-weight:600; text-transform:uppercase; font-size:11px; }}
.summary {{ font-size:15px; font-weight:700; margin-bottom:12px; }}
</style></head><body>
<div class="card">
<h1>{test_title}</h1>
<div class="meta">Generated {generated} &middot; Target: {start_url} &middot; Browser: {browser_name}
({'headless' if headless else 'headed'})</div>
<p>{description}</p>
<div class="summary">Result: {passed}/{total} steps passed</div>
<table><thead><tr><th>#</th><th>Type</th><th>Target / Value</th><th>Status</th><th>Time</th><th>Detail</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table>
</div>
<div class="card"><h1 style="font-size:16px;">Screenshots</h1>{''.join(shots_html) or '<p>No screenshots captured.</p>'}</div>
</body></html>"""


def build_batch_zip(test_title, start_url, browser_name, headless, runs):
    """One zip covering an entire CSV-driven batch run: a summary index.html plus each row's own
    full HTML report, JSON results, and screenshots in its own subfolder."""
    buf = io.BytesIO()
    summary_rows = []
    with zipfile.ZipFile(buf, "w") as zf:
        for n, run in enumerate(runs, start=1):
            label = run["row_label"]
            results = run.get("results") or []
            real_results = [r for r in results if r.get("status") not in ("Info",)]
            passed = sum(1 for r in real_results if r["status"] == "Pass")
            total = len(real_results)
            summary_rows.append({"row": n, "label": label, "passed": passed, "total": total,
                                  "launch_error": run.get("launch_error")})
            folder = f"row_{n:02d}_{label[:40].replace('/', '_').replace(chr(92), '_')}"
            if run.get("launch_error"):
                continue
            html_report = build_html_report(f"{test_title} - {label}", "", start_url, browser_name,
                                             headless, results, run.get("screenshots") or {})
            zf.writestr(f"{folder}/report.html", html_report)
            zf.writestr(f"{folder}/report.json", json.dumps(results, indent=2))
            for slabel, png in (run.get("screenshots") or {}).items():
                zf.writestr(f"{folder}/screenshots/{slabel}.png", png)
        zf.writestr("index.html", _build_batch_index_html(test_title, start_url, browser_name,
                                                            headless, summary_rows))
        zf.writestr("summary.json", json.dumps(summary_rows, indent=2))
    return buf.getvalue(), summary_rows


def _build_batch_index_html(test_title, start_url, browser_name, headless, summary_rows):
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows_html = []
    for r in summary_rows:
        if r.get("launch_error"):
            status = "<span style='color:#991B1B;font-weight:600;'>Launch failed</span>"
            detail = r["launch_error"]
        else:
            ok = r["total"] > 0 and r["passed"] == r["total"]
            color = "#166534" if ok else "#991B1B"
            status = f"<span style='color:{color};font-weight:600;'>{r['passed']}/{r['total']} passed</span>"
            detail = ""
        rows_html.append(f"<tr><td>{r['row']}</td><td>{r['label']}</td><td>{status}</td><td>{detail}</td></tr>")
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Scout Batch Run - {test_title}</title>
<style>
body {{ font-family: -apple-system, Segoe UI, Roboto, Arial, sans-serif; background:#F8FAFC; color:#0F172A; margin:0; padding:32px; }}
.card {{ background:#FFFFFF; border:1px solid #E2E8F0; border-radius:12px; padding:24px; max-width:960px; margin:0 auto; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid #F1F5F9; }}
th {{ color:#64748B; font-weight:600; text-transform:uppercase; font-size:11px; }}
</style></head><body><div class="card">
<h1>{test_title} - batch run</h1>
<div style="color:#64748B;font-size:13px;margin-bottom:16px;">Generated {generated} &middot; Target: {start_url} &middot; Browser: {browser_name} ({'headless' if headless else 'headed'}) &middot; {len(summary_rows)} row(s)</div>
<table><thead><tr><th>#</th><th>Row</th><th>Result</th><th>Detail</th></tr></thead><tbody>{''.join(rows_html)}</tbody></table>
<p style="color:#64748B;font-size:12px;margin-top:16px;">Full per-row HTML report + screenshots are in each row's folder in this zip.</p>
</div></body></html>"""


def _guess_column_for_label(label, columns):
    """Best-effort default column mapping for a CSV-driven data label - exact (case/underscore-
    insensitive) match first, then a substring match in EITHER direction (a column can be a terser
    version of the label, e.g. "card" for "card_number", or vice versa); the user can always
    override the guess via the mapping dropdown regardless."""
    norm_label = label.lower().replace("_", "").replace(" ", "")
    normed_columns = [(c, c.lower().replace("_", "").replace(" ", "")) for c in columns]
    for c, norm_c in normed_columns:
        if norm_c == norm_label:
            return c
    for c, norm_c in normed_columns:
        if norm_label in norm_c or norm_c in norm_label:
            return c
    return None


def _csv_row_to_data_values(row, column_map):
    """column_map: data_label -> column name (or None if unmapped)."""
    values = {}
    for label, col in column_map.items():
        if col:
            v = row.get(col, "")
            values[label] = "" if pd.isna(v) else str(v)
        else:
            values[label] = ""
    return values


def _run_execute_batch_job(job, start_url, steps, browser_name, headless, auth_email, rows,
                            column_map, row_label_col):
    """Background-thread worker: runs the same recipe once per CSV row (data-driven testing) -
    each row's mapped columns become that run's test data. Can take a while for many rows, hence
    its own background job like every other long-running action in this module."""
    all_runs = []
    total = max(len(rows), 1)
    for idx, row in enumerate(rows):
        job["progress"] = idx / total
        row_label = str(row.get(row_label_col, "")) if row_label_col else f"Row {idx + 1}"
        job["note"] = f"Running row {idx + 1}/{len(rows)} ({row_label})..."
        data_values = _csv_row_to_data_values(row, column_map)
        results, screenshots, launch_error = _run_recipe(start_url, steps, data_values, browser_name, headless)
        all_runs.append({"row_label": row_label, "results": results, "screenshots": screenshots,
                          "launch_error": launch_error})
        if launch_error:
            break  # the browser itself couldn't launch - retrying per-row won't help, stop early
    auth.log_usage(auth_email, "web_automation_run_batch", start_url)
    auth.log_event(auth_email, "web_automation_run_batch", start_url, f"{len(all_runs)} row(s)")
    job["result"] = {"runs": all_runs}
    job["progress"] = 1.0
    job["note"] = "Done."


# =====================================================================================
# Shared step editor - used by both Generate Script and each Recording repo entry. Keeps an
# immutable ORIGINAL copy in one read-only box, and a separate, freely editable working copy in
# another - so add/change/reorder/delete (including the if/else/set_variable control-flow steps)
# can never overwrite or lose what was actually recorded/generated.
# =====================================================================================
def _is_sensitive_step(step):
    data_label = (step.get("data_label") or "").lower()
    return bool(step.get("needs_data")) and any(h in data_label for h in SENSITIVE_LABEL_HINTS)


def _step_editor_dataframe(steps):
    """Converts a step list into the flat dict-list shape st.data_editor works with. A step
    flagged as needing sensitive test data (password, OTP, etc.) has its Value column masked on
    screen - the real value is never actually stored in the step itself (only supplied at Execute
    time), so this also protects any value a live recording might still be carrying before it was
    re-flagged as sensitive."""
    rows = []
    for s in steps:
        s_type = s.get("type", "goto")
        rows.append({
            "Type": s_type if s_type in STEP_TYPES else "goto",
            "Target / Selector": s.get("target", "") or "",
            "Value": SENSITIVE_VALUE_MASK if _is_sensitive_step(s) else (s.get("value", "") or ""),
            "Condition": s.get("condition", "element_visible") or "element_visible",
            "Needs test data?": bool(s.get("needs_data")),
            "Data label": s.get("data_label", "") or "",
        })
    return rows


def _dataframe_to_steps(rows):
    """Reverses _step_editor_dataframe. A row still showing the masked placeholder is treated as
    an untouched sensitive field - its value stays empty, exactly as it always was - so the mask
    text itself can never accidentally become the literal step value."""
    steps = []
    for row in rows:
        needs_data = bool(row.get("Needs test data?"))
        data_label = (row.get("Data label") or "").strip()
        raw_value = row.get("Value", "") or ""
        value = "" if (needs_data and raw_value == SENSITIVE_VALUE_MASK) else raw_value
        s_type = row.get("Type") or "goto"
        if s_type not in STEP_TYPES:
            s_type = "goto"
        steps.append({
            "type": s_type,
            "target": (row.get("Target / Selector", "") or "").strip(),
            "value": value.strip() if isinstance(value, str) else (value or ""),
            "condition": row.get("Condition") or "element_visible",
            "needs_data": needs_data,
            "data_label": data_label,
        })
    return steps


def _render_step_editor(namespace, initial_steps):
    """Renders the Original (read-only)/Editable pair described above and returns the CURRENT
    working step list. The caller is responsible for clearing f"{namespace}_orig"/"_work" from
    session_state whenever a genuinely new source should replace what's being edited (e.g. a fresh
    AI generation, or switching to a different recorded case) - otherwise this keeps whatever the
    user was already editing, which is the whole point for everyday edits."""
    orig_key, work_key = f"{namespace}_orig", f"{namespace}_work"
    if orig_key not in st.session_state:
        st.session_state[orig_key] = [dict(s) for s in initial_steps]
        st.session_state[work_key] = [dict(s) for s in initial_steps]

    with st.expander(f"\U0001F4C4 Original steps (read-only - "
                      f"{len(st.session_state[orig_key])} step(s), never changes)"):
        st.dataframe(_step_editor_dataframe(st.session_state[orig_key]), width="stretch", hide_index=True)

    st.markdown("**✏️ Editable steps** — add, change, reorder, or delete rows; includes "
                "if / else / set-variable steps for real conditional logic.")
    edited_rows = st.data_editor(
        _step_editor_dataframe(st.session_state[work_key]),
        num_rows="dynamic", hide_index=True, width="stretch", key=f"{namespace}_editor",
        column_config={
            "Type": st.column_config.SelectboxColumn(options=STEP_TYPES, required=True),
            "Condition": st.column_config.SelectboxColumn(
                options=CONDITION_TYPES,
                help="Only used by an 'if_start' step - which kind of check starts the block."),
            "Needs test data?": st.column_config.CheckboxColumn(
                help="Tick for any real value (password, account number, etc.) that should be "
                     "supplied at run time instead of stored here."),
        },
    )
    st.session_state[work_key] = _dataframe_to_steps(edited_rows)

    if st.button("↩️ Reset to original", key=f"{namespace}_reset"):
        st.session_state[work_key] = [dict(s) for s in st.session_state[orig_key]]
        st.rerun()

    working_steps = st.session_state[work_key]
    n_if_start = sum(1 for s in working_steps if s.get("type") == "if_start")
    n_if_end = sum(1 for s in working_steps if s.get("type") == "if_end")
    if n_if_start != n_if_end:
        st.caption(f"⚠️ {n_if_start} 'if_start' step(s) but {n_if_end} 'if_end' step(s) - any "
                   "unclosed if simply keeps everything after it inside that condition (still "
                   "valid to run, just may not be what you intended).")
    return working_steps


# =====================================================================================
# UI - five stages sharing session_state under a waut_ prefix. Only the ACTIVE stage's render
# function actually runs each script pass (see render_web_automation_tab) - unlike st.tabs(),
# where every tab's code runs on every rerun regardless of which one is visible. This also means
# each stage's "send this onward" action can drive the user straight to the next stage instead of
# just leaving a message telling them to click over there themselves.
# =====================================================================================
WAUT_STAGES = ["\U0001FA7A Environment Check", "✅ Feasibility Check", "\U0001F534 Record Script",
               "\U0001F6E0️ Generate Script", "▶️ Execute & Report"]


def _goto_stage(label):
    """Programmatically switches the active stage - call this BEFORE the rerun that follows (either
    an explicit st.rerun() or the automatic rerun any button click already triggers). The stage
    selector widget below only honors a fresh default the moment its own cached key is missing, so
    that key is cleared here rather than written to directly (which Streamlit disallows once a
    widget has rendered this same pass)."""
    st.session_state["waut_subtab"] = label
    st.session_state.pop("waut_subtab_widget", None)


def _ensure_state():
    st.session_state.setdefault("waut_cases", [])
    st.session_state.setdefault("waut_feasibility", None)
    st.session_state.setdefault("waut_active_case", None)   # {"title","steps_text","expected"}
    st.session_state.setdefault("waut_start_url", "")
    st.session_state.setdefault("waut_steps", [])
    st.session_state.setdefault("waut_script_text", "")
    st.session_state.setdefault("waut_data_values", {})
    # The Recording repo itself - every recording ever made for this project, persisted to disk
    # (see _get_repo_entries()) - lazily loaded into this cache on first access each session.
    st.session_state.setdefault("waut_repo_cache", None)
    # Cached result of the last Environment Check run (or install-and-recheck) - see
    # _render_env_check_tab(). None until the user has run the check at least once this session.
    st.session_state.setdefault("waut_env_last_result", None)
    # CSV upload state for Execute & Report's data-driven test data source.
    st.session_state.setdefault("waut_csv_rows", None)
    st.session_state.setdefault("waut_csv_columns", [])
    st.session_state.setdefault("waut_subtab", WAUT_STAGES[0])
    if st.session_state["waut_subtab"] not in WAUT_STAGES:
        st.session_state["waut_subtab"] = WAUT_STAGES[0]


def _render_feasibility_tab():
    st.caption("Pull in test cases from Scout, paste your own, upload a file, or a flow you recorded "
               "live - then let the AI flag which ones this runner can actually automate, what test "
               "data each one needs, and what would have to stay manual. Every source, including a "
               "recording, goes through this same check before it can move on to a script.")
    api_key = st.session_state.get("byok_api_key", "")
    provider = st.session_state.get("byok_provider", "Anthropic (Claude)")
    model = st.session_state.get("byok_model", "")

    source_options = ["Scout-generated test cases", "Paste manual test case(s)",
                       "Upload file (.csv / .xlsx)"]
    # Recorded cases come straight from the Recording repo (Record Script tab) - only entries
    # already normalized into steps (i.e. the user clicked "Send to Feasibility Check" there) show
    # up here, so a raw recording still can't skip this gate on its way to a script.
    repo_entries = [e for e in _get_repo_entries() if e.get("steps")]
    recorded_cases = [
        {
            "title": f"Recorded flow ({e.get('url') or 'no URL'}) — {e.get('recorded_at', '')}",
            "steps_text": _steps_to_readable_text(e.get("steps") or []),
            "expected": "",
            "_steps": e.get("steps") or [],
            "_raw_source": e.get("raw_source", ""),
            "_url": e.get("url", ""),
            "_repo_id": e.get("id"),
        }
        for e in repo_entries
    ]
    if recorded_cases:
        source_options.append("Recorded script(s)")
    source = st.radio("Test case source", source_options, horizontal=True, key="waut_source")
    collected = []
    if source == "Scout-generated test cases":
        rows = st.session_state.get("rows") or []
        if not rows:
            st.info("No Scout-generated test cases in this session yet - generate some on the "
                     "Generate Testcase page first, or use one of the other sources.")
        else:
            options = [f"{i}: {r.get('title', '')[:70]}" for i, r in enumerate(rows)]
            picked = st.multiselect("Pick one or more test cases", options, key="waut_picked_rows")
            picked_idx = [int(p.split(":")[0]) for p in picked]
            collected = _cases_from_scout_rows(picked_idx)
    elif source == "Paste manual test case(s)":
        text = st.text_area("Paste one or more test cases (separate multiple with a line of ---)",
                             height=160, key="waut_pasted", placeholder=(
                                 "Title: Login with valid credentials\n"
                                 "Steps: 1. Go to login page 2. Enter username 3. Enter password "
                                 "4. Click Login\nExpected: User lands on the dashboard"))
        if text.strip():
            collected = _cases_from_pasted_text(text)
    elif source == "Upload file (.csv / .xlsx)":
        up = st.file_uploader("Upload a .csv or .xlsx with Title/Steps/Expected Result columns",
                               type=["csv", "xlsx"], key="waut_upload")
        if up is not None:
            collected, err = _cases_from_upload(up)
            if err:
                st.error(err)
                collected = []
    else:
        options = [f"{i}: {c.get('title', '')[:70]}" for i, c in enumerate(recorded_cases)]
        picked = st.multiselect("Pick one or more recorded flows", options, key="waut_picked_recordings")
        picked_idx = [int(p.split(":")[0]) for p in picked]
        collected = [recorded_cases[i] for i in picked_idx]
        if collected:
            st.caption("Recorded from a live browser session - the AI reviews the recorded action "
                       "sequence just like any other test case.")

    if collected:
        st.caption(f"{len(collected)} test case(s) ready for a feasibility check.")

    if st.button("\U0001F50D Run feasibility check", disabled=not (collected and api_key)):
        st.session_state["waut_cases"] = collected
        payload = "\n\n---\n\n".join(
            f"Title: {c['title']}\nSteps: {c['steps_text']}\nExpected: {c['expected']}"
            for c in collected
        )
        with st.spinner("Assessing automation feasibility..."):
            try:
                raw = call_model_text(provider, api_key, model, FEASIBILITY_SYSTEM_PROMPT,
                                       [{"type": "text", "text": payload}])
                parsed = extract_json_array(raw)
                st.session_state["waut_feasibility"] = parsed or []
                if not parsed:
                    st.warning("Couldn't parse a feasibility result - try again or simplify the input.")
            except Exception as e:
                st.error(f"Feasibility check failed: {e}")
    if not api_key:
        st.caption("Configure your BYOK AI provider (top toolbar) to run a feasibility check.")

    feas = st.session_state.get("waut_feasibility")
    cases = st.session_state.get("waut_cases") or []
    if not feas:
        return

    st.divider()
    st.markdown("**Feasibility results**")
    badge = {"yes": "✅ Automatable", "partial": "🟡 Partially automatable", "no": "❌ Not automatable"}
    for i, f in enumerate(feas):
        with st.container(border=True):
            st.markdown(f"**{f.get('title', 'Test case')}** — {badge.get(f.get('automatable'), f.get('automatable', ''))} "
                        f"(confidence: {f.get('confidence', 'n/a')})")
            data_needed = f.get("required_test_data") or []
            if data_needed:
                st.caption("Required test data: " + ", ".join(data_needed))
            blocking = f.get("blocking_reasons") or []
            if blocking:
                st.warning("Manual-only parts: " + "; ".join(blocking))
            if f.get("notes"):
                st.caption(f.get("notes"))
            if f.get("automatable") in ("yes", "partial") and i < len(cases):
                if st.button("Use this test case in Generate Script →", key=f"waut_use_case_{i}"):
                    case = cases[i]
                    st.session_state["waut_active_case"] = case
                    # A recorded flow already has real steps from the recording itself (see the
                    # Record Script tab) - reuse them directly rather than asking the AI to
                    # re-derive steps from the readable summary text a second time. Anything else
                    # (Scout-generated / pasted / uploaded) still needs a "Generate script" click in
                    # that tab, same as before.
                    if case.get("_steps"):
                        st.session_state["waut_steps"] = case["_steps"]
                        if case.get("_url"):
                            st.session_state["waut_start_url"] = case["_url"]
                            st.session_state["waut_url_input"] = case["_url"]
                    else:
                        st.session_state["waut_steps"] = []
                    st.session_state["waut_script_text"] = ""
                    # Force the Generate Script editor to reinitialize from this newly-loaded case
                    # rather than keep showing whatever was being edited before.
                    st.session_state.pop("waut_gen_orig", None)
                    st.session_state.pop("waut_gen_work", None)
                    _goto_stage(WAUT_STAGES[3])
                    st.success("Loaded - taking you to Generate Script.")
                    st.rerun()


def _render_record_tab():
    st.caption("Opens a real, visible browser window on whichever machine is running Scout, for you "
               "to click and type through live - Playwright's own recorder then writes out the exact "
               "actions itself. Every recording is saved below in your project's Recording repo - "
               "it still has to pass Feasibility Check, same as a pasted or uploaded test case, "
               "before it can move on to a script; recording doesn't skip that gate.")
    api_key = st.session_state.get("byok_api_key", "")
    provider = st.session_state.get("byok_provider", "Anthropic (Claude)")
    model = st.session_state.get("byok_model", "")

    if not _display_likely_available():
        st.info("This machine doesn't look like it has a real display available - recording needs "
                 "one (it opens a real, visible browser window here). This works when you run Scout "
                 "on your own desktop; it can't work on a headless server deployment. If the check "
                 "below is wrong, go ahead and try anyway - it will report a clear error rather than "
                 "hang if it really can't launch.")

    record_url = st.text_input("URL to record", placeholder="https://your-site.example.com",
                                key="waut_record_url")

    rec_job = bg_jobs.get("waut_record_job")
    if rec_job and rec_job["status"] == "running":
        st.info("Browser window opened for recording - interact with it, then close it when done. "
                 "You can leave this tab; results appear here once you close the recorder window.")
        bg_jobs.poll_and_rerun()
        return
    elif rec_job and rec_job["status"] in ("done", "error"):
        result, messages, err = bg_jobs.finish("waut_record_job")
        if err:
            st.error(f"Recording failed unexpectedly: {err}")
        elif result and result.get("error"):
            if _record_error_is_missing_browser(result["error"]):
                st.error("Recording didn't produce a script: this machine hasn't downloaded "
                         "Playwright's browser binaries yet - a one-time setup step, not a bug.")
                st.info("Open a terminal where Scout is installed and run:\n\n"
                        "```\nplaywright install\n```\n\nThen come back and try Start recording "
                        "again. (`playwright install chromium` if you only want the browser "
                        "recording/Chromium execution needs.)")
                with st.expander("Full error details"):
                    st.code(result["error"])
            else:
                st.error(f"Recording didn't produce a script: {result['error']}")
        elif result and result.get("script_source"):
            # Redact anything sensitive BEFORE it's shown on screen, saved to disk, or ever sent to
            # the AI for normalization - see _redact_sensitive_literals()'s docstring.
            redacted = _redact_sensitive_literals(result["script_source"])
            entry = _add_recording_to_repo(record_url.strip(), redacted)
            st.session_state["waut_just_recorded_id"] = entry["id"]
            st.success("Recorded a script - saved to your project's Recording repo below. Send it "
                       "to Feasibility Check when you're ready.")
        bg_jobs.replay_messages(messages)
    else:
        if st.button("\U0001F534 Start recording", disabled=not record_url.strip()):
            bg_jobs.start("waut_record_job", _run_record_job, record_url.strip())
            st.rerun()

    st.divider()
    repo_dir = _automation_subdir("recordings")
    repo_entries = _get_repo_entries()
    st.markdown(f"**\U0001F4FC Recording repository** ({len(repo_entries)} recording(s))")
    if repo_dir:
        st.caption(f"Saved under: {prettify_path(repo_dir)}")
    else:
        st.caption("No active project yet - recordings will only last this session until one is "
                   "selected.")
    if not repo_entries:
        st.caption("No recordings yet - use Start recording above.")
        return

    for entry in repo_entries:
        entry_id = entry["id"]
        with st.container(border=True):
            st.markdown(f"**{entry.get('url', 'no URL')}** — recorded {entry.get('recorded_at', '')}")
            with st.expander("Recorded script (redacted)"):
                st.code(entry.get("raw_source", ""), language="python")
            st.download_button("\U0001F4E5 Download raw script (.py)", entry.get("raw_source", ""),
                                file_name=f"scout_recording_{entry_id}.py", mime="text/x-python",
                                key=f"waut_repo_dl_{entry_id}")

            if not entry.get("steps"):
                if st.button("➕ Send to Feasibility Check", disabled=not api_key,
                             key=f"waut_repo_send_{entry_id}"):
                    with st.spinner("Converting the recording into a readable test case..."):
                        try:
                            raw = call_model_text(provider, api_key, model, STEP_GEN_SYSTEM_PROMPT,
                                                   [{"type": "text", "text": entry.get("raw_source", "")}])
                            steps = extract_json_array(raw) or []
                            steps = [s for s in steps if isinstance(s, dict) and s.get("type") in STEP_TYPES]
                            _update_repo_entry(entry_id, steps=steps, sent_to_feasibility=True)
                            st.session_state["waut_source"] = "Recorded script(s)"
                            _goto_stage(WAUT_STAGES[1])
                            st.success(f"Sent - {len(steps)} step(s) recognized. Taking you to "
                                       "Feasibility Check - pick this recording below and run the "
                                       "check on it.")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Couldn't convert the recording: {e}")
                if not api_key:
                    st.caption("Configure your BYOK AI provider (top toolbar) to convert this "
                               "recording into a readable test case.")
            else:
                st.success(f"✅ Ready for Feasibility Check ({len(entry['steps'])} step(s))")
                with st.expander("✏️ Edit steps for this recording"):
                    edited = _render_step_editor(f"waut_repo_{entry_id}", entry["steps"])
                    if st.button("\U0001F4BE Save edits to this recording", key=f"waut_repo_save_{entry_id}"):
                        _update_repo_entry(entry_id, steps=edited)
                        st.success("Saved.")
                        st.rerun()
                nav_col1, nav_col2 = st.columns(2)
                with nav_col1:
                    if st.button("➡️ Go to Feasibility Check", key=f"waut_repo_goto_feas_{entry_id}"):
                        st.session_state["waut_source"] = "Recorded script(s)"
                        _goto_stage(WAUT_STAGES[1])
                        st.rerun()
                with nav_col2:
                    if st.button("▶️ Skip straight to Execute & Report",
                                 key=f"waut_repo_goto_exec_{entry_id}"):
                        # Loads it exactly like Execute & Report's own repo picker does, then jumps
                        # there directly - for when the checks in between aren't needed right now.
                        st.session_state["waut_steps"] = entry.get("steps") or []
                        st.session_state["waut_start_url"] = entry.get("url", "")
                        st.session_state["waut_active_case"] = {
                            "title": f"Recorded flow ({entry.get('url', '')})", "steps_text": "",
                            "expected": ""}
                        st.session_state.pop("waut_gen_orig", None)
                        st.session_state.pop("waut_gen_work", None)
                        _goto_stage(WAUT_STAGES[4])
                        st.rerun()

            if st.button("\U0001F5D1️ Delete from repo", key=f"waut_repo_del_{entry_id}"):
                _delete_repo_entry(entry_id)
                st.rerun()


def _render_generate_tab():
    st.caption("Turn a test case that's passed Feasibility Check into an editable, runnable step "
               "recipe and a downloadable Playwright script.")
    api_key = st.session_state.get("byok_api_key", "")
    provider = st.session_state.get("byok_provider", "Anthropic (Claude)")
    model = st.session_state.get("byok_model", "")

    active = st.session_state.get("waut_active_case")
    with st.expander("\U0001F4CB Active test case", expanded=active is None):
        if active:
            st.markdown(f"**{active['title']}**")
            st.caption(active.get("steps_text", ""))
        else:
            st.caption("Nothing loaded from Feasibility Check yet - you can still describe one "
                       "directly, though running it through Feasibility Check first is recommended:")
        quick_title = st.text_input("Title", value=(active or {}).get("title", ""), key="waut_quick_title")
        quick_steps = st.text_area("Steps", value=(active or {}).get("steps_text", ""),
                                    key="waut_quick_steps", height=90)
        quick_expected = st.text_input("Expected result", value=(active or {}).get("expected", ""),
                                        key="waut_quick_expected")

    st.session_state["waut_start_url"] = st.text_input(
        "Starting URL", value=st.session_state.get("waut_start_url", ""),
        placeholder="https://your-site.example.com", key="waut_url_input")

    if st.button("⚙️ Generate script", disabled=not api_key):
        case_text = (f"Title: {quick_title}\nSteps: {quick_steps}\nExpected: {quick_expected}")
        with st.spinner("Generating step recipe..."):
            try:
                raw = call_model_text(provider, api_key, model, STEP_GEN_SYSTEM_PROMPT,
                                       [{"type": "text", "text": case_text}])
                steps = extract_json_array(raw) or []
                steps = [s for s in steps if isinstance(s, dict) and s.get("type") in STEP_TYPES]
                st.session_state["waut_steps"] = steps
                st.session_state["waut_active_case"] = {
                    "title": quick_title or "Untitled test case", "steps_text": quick_steps,
                    "expected": quick_expected}
                st.session_state["waut_script_text"] = ""
                # A fresh generation replaces whatever was being edited before - reinitialize the
                # shared editor from these new steps rather than keep the old working copy.
                st.session_state.pop("waut_gen_orig", None)
                st.session_state.pop("waut_gen_work", None)
                st.success(f"Generated {len(steps)} step(s) - review below.")
            except Exception as e:
                st.error(f"Script generation failed: {e}")

    initial_steps = st.session_state.get("waut_steps") or []
    if initial_steps and active and active.get("_steps"):
        st.caption("These steps came directly from your recording - edit below if needed, or click "
                   "\"Generate script\" above to have the AI redo them from the description instead.")
    if initial_steps:
        st.divider()
        steps = _render_step_editor("waut_gen", initial_steps)
        st.session_state["waut_steps"] = steps

        data_labels = sorted({(s.get("data_label") or "") for s in steps if s.get("needs_data")
                               and (s.get("data_label") or "")})
        if data_labels:
            st.info("Test data this script will need at run time: " + ", ".join(data_labels)
                    + " (you'll supply real values in Execute & Report, manually or from a CSV file).")

        active_case = st.session_state.get("waut_active_case") or {}
        script_text = render_script_text(
            active_case.get("title", "Untitled"), active_case.get("expected", ""),
            st.session_state.get("waut_start_url", ""), steps)
        st.session_state["waut_script_text"] = script_text
        with st.expander("\U0001F4C4 Generated Playwright script"):
            st.code(script_text, language="python")
        gcol1, gcol2 = st.columns(2)
        with gcol1:
            st.download_button("\U0001F4E5 Download script (.py)", script_text,
                                file_name="scout_automation_script.py", mime="text/x-python")
        with gcol2:
            if st.button("\U0001F4BE Save this version to your project", key="waut_save_script"):
                entry = _save_generated_script(
                    active_case.get("title", "Untitled"), st.session_state.get("waut_start_url", ""),
                    steps, script_text)
                scripts_dir = _automation_subdir("scripts")
                if scripts_dir:
                    st.success(f"Saved to {prettify_path(scripts_dir)}")
                else:
                    st.warning("No active project - this version won't persist past this session.")

        if st.session_state.get("waut_start_url", "").strip():
            if st.button("▶️ Go to Execute & Report", key="waut_goto_execute"):
                _goto_stage(WAUT_STAGES[4])
                st.rerun()
        else:
            st.caption("Add a Starting URL above to move on to Execute & Report.")
    else:
        st.caption("No steps yet - generate from the test case above, or pick one from Feasibility "
                   "Check first (Scout-generated, pasted, uploaded, or recorded).")


def _render_execute_tab():
    if sync_playwright is None:
        st.error("Playwright isn't ready to run browser automation yet.")
        if PLAYWRIGHT_IMPORT_ERROR:
            st.markdown("The `playwright` Python package isn't installed. From a terminal:\n\n"
                        "```\npip install playwright\nplaywright install\n```")
        else:
            st.markdown("The `playwright` package is installed, but its browser binaries aren't. "
                        "From a terminal:\n\n```\nplaywright install\n```\n\nOn Linux, you may also "
                        "need:\n\n```\nplaywright install-deps\n```")
        return

    # Run a different script (any recorded flow that's already passed Feasibility Check) without
    # having to route through Generate Script tab first - Execute & Report isn't only reachable
    # from there any more.
    repo_ready = [e for e in _get_repo_entries() if e.get("steps")]
    if repo_ready:
        with st.expander("\U0001F4FC Run a script from the Recording repo instead"):
            options = ["(keep current active script)"] + [
                f"{e['id']}||{e.get('url', '')} — {e.get('recorded_at', '')}" for e in repo_ready]
            picked = st.selectbox("Recorded script", options, key="waut_exec_repo_pick")
            if picked != options[0] and st.button("Load this recorded script here",
                                                    key="waut_exec_load_repo"):
                picked_id = picked.split("||")[0]
                entry = next((e for e in repo_ready if e["id"] == picked_id), None)
                if entry:
                    st.session_state["waut_steps"] = entry.get("steps") or []
                    st.session_state["waut_start_url"] = entry.get("url", "")
                    st.session_state["waut_url_input"] = entry.get("url", "")
                    st.session_state["waut_active_case"] = {
                        "title": f"Recorded flow ({entry.get('url', '')})", "steps_text": "",
                        "expected": ""}
                    st.session_state.pop("waut_gen_orig", None)
                    st.session_state.pop("waut_gen_work", None)
                    st.success("Loaded - scroll down to run it.")
                    st.rerun()

    steps = st.session_state.get("waut_steps") or []
    start_url = st.session_state.get("waut_start_url", "")
    active_case = st.session_state.get("waut_active_case") or {}
    # A fallback browser/headless pair for anything that needs to report on a run BEFORE the form
    # further down (which owns the "live" browser_name/headless choice) has rendered this pass -
    # e.g. a job that just finished. Falls back to the last-picked values, or sensible defaults.
    fallback_browser = st.session_state.get("waut_browser", BROWSER_CHOICES[0])
    fallback_headless = st.session_state.get("waut_headed") != "Headed (visible window)"

    # Job status - and anything it just produced - is checked FIRST, before the "no script loaded"
    # gate below, so a run that's already in flight (or that just finished) is never hidden behind
    # that message. Without this ordering, the moment a run started and this tab rerun to show its
    # progress, if "waut_steps" or "waut_start_url" happened to read back empty on that particular
    # rerun for any reason, the whole run/results section would vanish behind "generate a script
    # first" even though a real run was legitimately in progress or had just completed.
    job = bg_jobs.get("waut_execute_job")
    if job and job["status"] == "running":
        st.info("Running in the background - you can switch tabs; results will be here when "
                 "you come back.")
        st.progress(job.get("progress", 0.0), text=job.get("note", "Working..."))
        bg_jobs.poll_and_rerun()
        return
    elif job and job["status"] in ("done", "error"):
        result, messages, err = bg_jobs.finish("waut_execute_job")
        if err:
            st.error(f"Run failed unexpectedly: {err}")
        elif result:
            st.session_state["waut_launch_error"] = result.get("launch_error")
            st.session_state["waut_results"] = result.get("results")
            st.session_state["waut_screenshots"] = result.get("screenshots")
            if not result.get("launch_error"):
                _save_run_report(active_case.get("title", "Untitled test case"), start_url,
                                  fallback_browser, fallback_headless,
                                  result.get("results"), result.get("screenshots"))
        bg_jobs.replay_messages(messages)

    if st.session_state.get("waut_launch_error"):
        st.error(f"Couldn't launch {fallback_browser}: {st.session_state['waut_launch_error']}")
        st.caption("If this browser's binary isn't installed: `playwright install " + fallback_browser + "`")
        return

    results = st.session_state.get("waut_results")
    screenshots = st.session_state.get("waut_screenshots") or {}
    if results:
        st.divider()
        real_results = [r for r in results if r["status"] not in ("Info",)]
        passed = sum(1 for r in real_results if r["status"] == "Pass")
        st.markdown(f"**Run result: {passed}/{len(real_results)} steps passed**")
        st.dataframe(
            [{"#": r["step"], "Type": r["type"], "Target/Value": r["target"], "Status": r["status"],
              "Time (s)": r["elapsed"], "Detail": r["detail"]} for r in results],
            width="stretch", hide_index=True,
        )
        if "final" in screenshots:
            st.image(screenshots["final"], caption="Final page state", width="stretch")

        html_report = build_html_report(active_case.get("title", "Untitled test case"),
                                         active_case.get("expected", ""), start_url, fallback_browser,
                                         fallback_headless, results, screenshots)
        st.download_button("\U0001F4C4 Download HTML report", html_report,
                            file_name="Scout_AutomationReport.html", mime="text/html")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("report.json", json.dumps(results, indent=2))
            zf.writestr("report.html", html_report)
            for label, png in screenshots.items():
                zf.writestr(f"screenshots/{label}.png", png)
        st.download_button("\U0001F4E5 Download report + screenshots (.zip)", buf.getvalue(),
                            file_name="Scout_AutomationRun.zip", mime="application/zip")
        reports_dir = _automation_subdir("reports")
        if reports_dir:
            st.caption(f"Also auto-saved to your project folder: {prettify_path(reports_dir)}")
        st.divider()

    if not steps or not start_url.strip():
        st.info("Generate a script in the Generate Script tab first (or load a recorded one above) "
                 "- a starting URL and at least one step are both required to run.")
        # Concrete, always-visible diagnostic instead of a guess: exactly what is/isn't loaded
        # right now, so this is self-explanatory rather than a dead end if it's ever unexpected.
        with st.expander("Why am I seeing this? (what's currently loaded)"):
            st.caption(f"Steps currently loaded: {len(steps)}")
            st.caption(f"Starting URL currently loaded: {start_url!r}")
            if repo_ready:
                st.caption(f"{len(repo_ready)} recording(s) in your project's repo have steps and "
                           "could be loaded above via \"Load this recorded script here\" - if you "
                           "already clicked it and still see this, try picking the entry again from "
                           "the dropdown (it must show something other than \"(keep current active "
                           "script)\") before clicking Load.")
            else:
                st.caption("No recordings in this project currently have steps ready to load - in "
                           "Record Script, a recording needs \"Ready for Feasibility Check\" (green "
                           "check) before it can be loaded here.")
        return

    st.caption(f"Ready to run: **{active_case.get('title', 'Untitled test case')}** against {start_url}")

    data_labels = sorted({(s.get("data_label") or "") for s in steps if s.get("needs_data")
                           and (s.get("data_label") or "")})
    data_values = st.session_state.get("waut_data_values") or {}
    csv_rows = None
    column_map = {}
    row_label_col = None
    csv_mode = "Enter manually"

    if data_labels:
        st.markdown("**Supply test data**")
        csv_mode = st.radio("Source", ["Enter manually", "Upload a CSV file"], horizontal=True,
                             key="waut_data_source")
        if csv_mode == "Upload a CSV file":
            up = st.file_uploader("Upload a .csv with one column per test data field",
                                   type=["csv"], key="waut_csv_upload")
            if up is not None:
                try:
                    df = pd.read_csv(up)
                    st.session_state["waut_csv_rows"] = df.to_dict("records")
                    st.session_state["waut_csv_columns"] = list(df.columns)
                except Exception as e:
                    st.error(f"Couldn't read that CSV: {e}")
                    st.session_state["waut_csv_rows"] = None

            csv_rows = st.session_state.get("waut_csv_rows")
            csv_columns = st.session_state.get("waut_csv_columns") or []
            if csv_rows:
                st.caption(f"{len(csv_rows)} row(s) loaded. Map each test data field to a column:")
                for label in data_labels:
                    default_col = _guess_column_for_label(label, csv_columns)
                    options = ["(none)"] + csv_columns
                    default_idx = options.index(default_col) if default_col in options else 0
                    chosen = st.selectbox(label.replace("_", " ").title(), options,
                                          index=default_idx, key=f"waut_csv_map_{label}")
                    column_map[label] = None if chosen == "(none)" else chosen
                row_label_col = csv_columns[0] if csv_columns else None
            else:
                st.caption("Upload a CSV to supply test data from a file instead of typing it.")

    # Everything needed to kick off a NEW run is grouped into one form so that typing test data (or
    # picking a CSV row) never triggers a script rerun on its own - only submitting the form does.
    # Without this, every keystroke reran the whole page and reset the browser's scroll position to
    # the top, making the "ready to run" section further up look like it had closed/collapsed on
    # its own mid-typing, when really the run button was still there, just scrolled out of view.
    with st.form("waut_run_form", border=False):
        if data_labels and csv_mode == "Enter manually":
            st.caption("Kept only for this session, never written to disk.")
            for label in data_labels:
                is_sensitive = any(h in label.lower() for h in SENSITIVE_LABEL_HINTS)
                data_values[label] = st.text_input(
                    label.replace("_", " ").title(), value=data_values.get(label, ""),
                    type="password" if is_sensitive else "default", key=f"waut_data_{label}")
            st.session_state["waut_data_values"] = data_values

        if csv_mode == "Upload a CSV file" and csv_rows:
            row_options = [f"{i}: {r.get(row_label_col, '')}" for i, r in enumerate(csv_rows)]
            picked_row = st.selectbox("Row to use for a single run", row_options,
                                       key="waut_csv_single_row")
            run_row = csv_rows[int(picked_row.split(":")[0])]
            data_values = _csv_row_to_data_values(run_row, column_map)
            preview = {label: ("••••" if any(h in label.lower() for h in SENSITIVE_LABEL_HINTS)
                                else data_values.get(label, "")) for label in data_labels}
            st.caption("Values for this row: " + ", ".join(f"{k}={v}" for k, v in preview.items()))

        bc1, bc2 = st.columns(2)
        with bc1:
            browser_name = st.selectbox("Browser", BROWSER_CHOICES, key="waut_browser")
        with bc2:
            headed_choice = st.radio("Mode", ["Headless", "Headed (visible window)"],
                                      horizontal=True, key="waut_headed")
        headless = headed_choice == "Headless"
        if not headless and not _display_likely_available():
            st.caption("Headed mode needs a real display on this machine - if it fails to launch, "
                       "it will tell you rather than hang, and you can switch back to Headless.")

        submitted = st.form_submit_button("▶️ Run automation", type="primary")

    if submitted:
        ready = bool(data_labels) is False or all(
            (data_values.get(l) or "").strip() for l in data_labels)
        if not ready:
            st.warning("Fill in (or map) the required test data above, then click "
                       "\"Run automation\" again.")
        else:
            bg_jobs.start("waut_execute_job", _run_execute_job, start_url, list(steps),
                          dict(data_values), browser_name, headless, st.session_state["auth_email"])
            st.rerun()

    # ---- Batch run: once per CSV row ------------------------------------------------------------
    if csv_mode == "Upload a CSV file" and csv_rows:
        st.divider()
        st.markdown(f"**Or run this script once for every row** ({len(csv_rows)} row(s))")
        batch_job = bg_jobs.get("waut_execute_batch_job")
        if batch_job and batch_job["status"] == "running":
            st.info("Running the batch in the background - you can switch tabs; results will be "
                     "here when you come back.")
            st.progress(batch_job.get("progress", 0.0), text=batch_job.get("note", "Working..."))
            bg_jobs.poll_and_rerun()
            return
        elif batch_job and batch_job["status"] in ("done", "error"):
            result, messages, err = bg_jobs.finish("waut_execute_batch_job")
            if err:
                st.error(f"Batch run failed unexpectedly: {err}")
            elif result:
                st.session_state["waut_batch_runs"] = result.get("runs")
            bg_jobs.replay_messages(messages)

        if st.button("▶️ Run for every row (batch)", key="waut_run_batch"):
            bg_jobs.start("waut_execute_batch_job", _run_execute_batch_job, start_url, list(steps),
                          browser_name, headless, st.session_state["auth_email"], csv_rows,
                          dict(column_map), row_label_col)
            st.rerun()

        batch_runs = st.session_state.get("waut_batch_runs")
        if batch_runs:
            zip_bytes, summary = build_batch_zip(active_case.get("title", "Untitled test case"),
                                                  start_url, browser_name, headless, batch_runs)
            _save_run_report(active_case.get("title", "Untitled test case"), start_url,
                              browser_name, headless, batch_zip_bytes=zip_bytes,
                              batch_summary=summary)
            n_ok = sum(1 for s in summary if not s.get("launch_error")
                       and s["total"] > 0 and s["passed"] == s["total"])
            st.markdown(f"**Batch result: {n_ok}/{len(summary)} row(s) fully passed**")
            st.dataframe(
                [{"Row": s["row"], "Label": s["label"],
                  "Result": ("Launch failed" if s.get("launch_error")
                             else f"{s['passed']}/{s['total']} passed")} for s in summary],
                width="stretch", hide_index=True,
            )
            st.download_button("\U0001F4E5 Download batch report (.zip)", zip_bytes,
                                file_name="Scout_BatchRun.zip", mime="application/zip",
                                key="waut_batch_zip_dl")
            reports_dir = _automation_subdir("reports")
            if reports_dir:
                st.caption(f"Also auto-saved to your project folder: {prettify_path(reports_dir)}")


def render_web_automation_tab():
    st.caption("From a test case (yours or Scout's) or a live recording, through an automation "
               "feasibility check, to a runnable script, to a real browser run with an HTML report. "
               "Finishing a stage below can jump you straight to the next one.")
    _ensure_state()
    chosen = st.radio("Stage", WAUT_STAGES, horizontal=True, key="waut_subtab_widget",
                       index=WAUT_STAGES.index(st.session_state["waut_subtab"]),
                       label_visibility="collapsed")
    st.session_state["waut_subtab"] = chosen
    st.divider()
    if chosen == WAUT_STAGES[0]:
        _render_env_check_tab()
    elif chosen == WAUT_STAGES[1]:
        _render_feasibility_tab()
    elif chosen == WAUT_STAGES[2]:
        _render_record_tab()
    elif chosen == WAUT_STAGES[3]:
        _render_generate_tab()
    else:
        _render_execute_tab()
