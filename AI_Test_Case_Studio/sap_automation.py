"""SAP GUI automation for Scout - a Tosca-style module for automating SAP GUI for Windows
transactions, built as a 5-stage pipeline (Setup & Runner -> Module Library -> Import Recording ->
Generate Script -> Execute & Report), the same single-active-stage pattern web_automation.py uses.

THE ONE THING TO UNDERSTAND BEFORE ANYTHING ELSE HERE:

SAP GUI Scripting (the API this whole module is built on - the same one documented at
help.sap.com/docs/sap_gui_for_windows) is a Windows-only COM interface. It only exists inside a
real SAP GUI for Windows client that is already installed, already logged into a live SAP system,
and has scripting enabled - there is no headless/server/cloud equivalent, unlike a browser (which
Playwright can launch headless anywhere, including this app's own Linux server). Concretely: this
module, running wherever Scout's own server process runs, CANNOT reach into anyone's Windows
desktop and drive their SAP GUI session directly - the same limitation local_llm.py documents for
"local" LLMs applies here even more strictly, since there isn't even a same-machine option; SAP GUI
Scripting requires an actual open, logged-in SAP session, which only ever exists on the tester's own
Windows machine.

So, exactly how Tricentis Tosca's own SAP engine works under the hood (it also rides on this same
SAP GUI Scripting API, via its own Windows-side agent): this module's job is everything AROUND the
actual execution - recording/importing steps, building a reusable library of transaction-level
"Modules" (Tosca's core reuse concept), composing them into a full business-process test, managing
data-driven test data, and rendering results - while the ACTUAL execution happens via a small,
downloadable Python runner script (build_standalone_runner() below) that the tester runs directly on
their own Windows machine, where SAP GUI is already open and logged in. The runner drives the exact
same SAP GUI Scripting calls as the reference docs (session.findById(...), .sendVKey, .press,
.StartTransaction, etc.), writes a JSON result file, and the tester uploads that back into Scout's
Execute & Report stage to see pass/fail per step, exactly like a Playwright run would show.

Design choices mirrored from web_automation.py, on purpose, so this feels native rather than bolted
on:
  - A step is a plain dict (type/target/value/needs_data/data_label/condition) - the same shape
    Web Automation uses, extended with SAP-specific step types instead of browser ones.
  - Real conditional logic (set_variable/if_start/if_else/if_end) uses the identical semantics and
    field names as Web Automation's editor - hand-added only, never AI-proposed.
  - Any step value that looks like real test data is flagged (needs_data/data_label), masked on
    screen, and deliberately kept OUT of anything Scout generates for download - see
    build_standalone_runner()'s docstring for exactly how sensitive data is kept off of Scout's own
    server and out of the downloaded file entirely, which is a stricter guarantee than Web
    Automation can make (that module's data is typed into Scout's own browser session; here it
    never has to be).
  - Every recording/module/generated script/run report is saved to a persistent, per-project repo
    under the active project's own folder, the same as Web Automation.
  - A live import of SAP GUI's own native script recording is redacted (regex-based, best-effort)
    before it's ever shown on screen, saved to disk, or sent to the AI - same policy as Web
    Automation's recordings.
"""
import base64
import json
import os
import re
import time
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

import auth
import bg_jobs
from ai_client import call_model_text, extract_json_array

# =====================================================================================
# Step model
# =====================================================================================
SAP_STEP_TYPES = ["start_transaction", "set_text", "send_vkey", "press_button", "select",
                   "set_checkbox", "grid_set_cell", "grid_click_cell", "assert_field_value",
                   "assert_no_error", "wait", "screenshot", "set_variable", "if_start", "if_else",
                   "if_end", "end_transaction"]
STEP_HELP = {
    "start_transaction": "Navigate to a transaction code (Target and Value both ignored - put the "
                          "t-code, e.g. VA01, in Value).",
    "set_text": "Type a value into the field with this SAP GUI id (Target), e.g. "
                "wnd[0]/usr/ctxtVBAK-AUART.",
    "send_vkey": "Send a virtual key to the window (Value = key code as text). Common codes: "
                 "0 = Enter, 3 = F3/Back, 8 = F8/Execute, 11 = Ctrl+S/Save, 12 = F12/Cancel - if "
                 "unsure, record the action once in SAP GUI's own recorder and read the exact "
                 "code it captures.",
    "press_button": "Press the button/toolbar item with this SAP GUI id (Target).",
    "select": "Select this tab, menu item, or radio button (Target = its SAP GUI id).",
    "set_checkbox": "Set a checkbox's state (Target = id, Value = true/false).",
    "grid_set_cell": "Set a cell in an ALV grid/table control. Target = grid's SAP GUI id, "
                      "Value = 'row|column|new value' (e.g. '0|MATNR|100-100').",
    "grid_click_cell": "Click a cell in an ALV grid/table control. Target = grid's SAP GUI id, "
                        "Value = 'row|column' (e.g. '0|MATNR').",
    "assert_field_value": "Fail this step if the field (Target = id) does NOT equal Value.",
    "assert_no_error": "Fail this step if the status bar is currently showing an Error/Abort "
                        "message (checks wnd[0]/sbar automatically - Target/Value ignored).",
    "wait": "Pause for a fixed number of milliseconds (Value = ms).",
    "screenshot": "Capture a screenshot of the SAP GUI window at this point (Value = a short label).",
    "set_variable": "Store a value under a name (Target = variable name, Value = value, or tick "
                     "'Needs test data?' to supply it at run time) for later If steps to check.",
    "if_start": "Start a conditional block - steps after this only run if the Condition is true. "
                "Condition uses 'field_value_equals' (Target = field id, Value = expected value), "
                "'status_bar_error' (no Target/Value needed), or 'variable_equals' (Target = "
                "variable name, Value = expected value).",
    "if_else": "Optional - marks the steps that run when the matching If's condition was false.",
    "if_end": "Ends the conditional block started by the matching If.",
    "end_transaction": "Ends the current transaction (Target/Value ignored) - roughly equivalent "
                        "to typing /n with no t-code.",
}
CONDITION_TYPES = ["field_value_equals", "status_bar_error", "variable_equals"]
SENSITIVE_LABEL_HINTS = ("password", "pwd", "pin", "otp", "secret", "token", "cvv", "ssn",
                          "kennwort", "passwort")
SENSITIVE_VALUE_MASK = "•••• (masked - supplied at run time)"

STEP_GEN_SYSTEM_PROMPT = """You convert a described SAP business process into a SAP GUI Scripting \
automation recipe for a simple step runner. You will be given a short description of a business \
process (e.g. "create a standard sales order for customer 1032 with material 100-100, quantity 10") \
and, optionally, a transaction code. The runner supports exactly these step types: start_transaction \
(value=t-code, e.g. "VA01"), set_text (target=SAP GUI field id, value=text to type), send_vkey \
(value=virtual key code as a string, "0" for Enter is by far the most common), press_button \
(target=SAP GUI id of a toolbar/screen button), select (target=SAP GUI id of a tab/menu \
item/radio button), set_checkbox (target=id, value="true" or "false"), assert_field_value \
(target=id, value=expected text), assert_no_error (no target/value needed - checks the status bar), \
wait (value=milliseconds as a string), screenshot (value=a short label). Only ever use these step \
types, and only ever propose SAP GUI ids in the well-known dynpro pattern \
(wnd[0]/usr/..., wnd[0]/tbar[0]/..., wnd[0]/sbar, etc.) - if you don't know a real field id for a \
described field, use your best guess at the standard SAP field name in that pattern (e.g. \
VBAK-AUART for order type on a sales order screen) rather than inventing a nonstandard id, and note \
in a trailing comment-less way that ids should be verified/corrected by recording the real screen \
once since exact ids vary by SAP version/customization.

For any "set_text" step whose value is a piece of real test data the user will need to supply \
themselves (not a fixed code you're confident about), set "needs_data" to true and "data_label" to \
a short snake_case name for that field (e.g. "customer_number", "material_number", "quantity"), and \
set "value" to an EMPTY string. For every other step, set "needs_data" to false and "data_label" to "".

Return ONLY a valid JSON array (no markdown fences, no prose) of step objects, each with exactly \
these keys: "type", "target" (SAP GUI id or empty string), "value" (t-code/text/key code/ms/label \
or empty string), "needs_data" (true/false), "data_label" (string, empty if needs_data is false). \
Keep it to a reasonable number of steps (roughly 5-25), always starting with a start_transaction \
step and ending with an assert_no_error step to confirm the process completed without a SAP error."""


def prettify_path(path):
    """Same display logic as web_automation.py's copy of this - kept local rather than imported,
    since importing from app.py would re-run its whole top-level script a second time."""
    home = os.path.expanduser("~")
    if home and path.startswith(home):
        parent = os.path.dirname(home.rstrip("/\\")) or home
        return f"{parent}{os.sep}...{path[len(home):]}"
    return path


def _is_sensitive_step(step):
    data_label = (step.get("data_label") or "").lower()
    return bool(step.get("needs_data")) and any(h in data_label for h in SENSITIVE_LABEL_HINTS)


# =====================================================================================
# Native SAP GUI recording import - SAP GUI for Windows has its OWN built-in script recorder
# (enabled the same place scripting itself is enabled, in SAP Logon's Options > Accessibility &
# Scripting > Scripting), which writes out a .vbs file of exactly what was clicked/typed. Rather
# than building a separate recorder (impossible from Scout's own server anyway, per this module's
# top docstring), this stage PARSES that native .vbs text into Scout's step model - the same
# "import an external recording" idea as Web Automation's Playwright codegen import, just for a
# different recorder/format.
# =====================================================================================
def _redact_sap_vbs(raw_source):
    """Best-effort scrub of a raw SAP GUI Scripting .vbs recording BEFORE it is ever shown on
    screen, saved to disk, or sent to the AI. Looks for `.Text = "..."` assignments whose target id
    suggests a sensitive field (matches SENSITIVE_LABEL_HINTS, e.g. a *-BAPIPWD or *PASSWORD* field
    id) and replaces the literal value with a placeholder."""
    pattern = re.compile(r'(session\.findById\("([^"]*)"\)\.[Tt]ext\s*=\s*)"([^"]*)"')

    def _sub(m):
        prefix, sap_id = m.group(1), m.group(2)
        if any(h in sap_id.lower() for h in SENSITIVE_LABEL_HINTS):
            return f'{prefix}"<REDACTED - looked like a sensitive field>"'
        return m.group(0)

    return pattern.sub(_sub, raw_source or "")


_VBS_TEXT_RE = re.compile(r'session\.findById\("([^"]*)"\)\.[Tt]ext\s*=\s*"([^"]*)"')
_VBS_VKEY_RE = re.compile(r'session\.findById\("([^"]*)"\)\.sendVKey\s+(\d+)')
_VBS_PRESS_RE = re.compile(r'session\.findById\("([^"]*)"\)\.press\b')
_VBS_SELECT_RE = re.compile(r'session\.findById\("([^"]*)"\)\.select\b')
_VBS_CHECKBOX_RE = re.compile(r'session\.findById\("([^"]*)"\)\.[Ss]elected\s*=\s*(True|False)')
_VBS_OKCD_RE = re.compile(r'session\.findById\("wnd\[0\]/tbar\[0\]/okcd"\)\.[Tt]ext\s*=\s*"(/[on]?)?([A-Za-z0-9_]+)"')


def parse_sap_vbs_recording(raw_source):
    """Turns SAP GUI's own native .vbs recording text into Scout's step list. Deliberately
    conservative/line-oriented (like Web Automation's Playwright-codegen conversion) - it recognizes
    the handful of statement shapes SAP GUI's recorder actually emits (findById(...).Text=,
    .sendVKey, .press, .select, .Selected=) and ignores everything else (comments, the
    GetObject/ConnectObject boilerplate at the top, .setFocus calls, which have no separate effect
    Scout's step model needs to represent). Returns (steps, unrecognized_line_count) so the UI can
    be honest about how much of the recording it actually understood."""
    steps = []
    unrecognized = 0
    for raw_line in (raw_source or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("'") or line.startswith("If ") or line.startswith("End If") \
                or "GetObject" in line or "ConnectObject" in line or "setFocus" in line \
                or line.startswith("Set ") or line.startswith("Dim "):
            continue
        m = _VBS_OKCD_RE.search(line)
        if m:
            steps.append({"type": "start_transaction", "target": "", "value": m.group(2),
                          "needs_data": False, "data_label": "", "condition": "field_value_equals"})
            continue
        m = _VBS_TEXT_RE.search(line)
        if m:
            sap_id, value = m.group(1), m.group(2)
            is_sensitive = any(h in sap_id.lower() for h in SENSITIVE_LABEL_HINTS)
            steps.append({
                "type": "set_text", "target": sap_id,
                "value": "" if is_sensitive else value,
                "needs_data": is_sensitive,
                "data_label": re.sub(r"[^a-z0-9]+", "_", sap_id.lower()).strip("_") if is_sensitive else "",
                "condition": "field_value_equals",
            })
            continue
        m = _VBS_VKEY_RE.search(line)
        if m:
            steps.append({"type": "send_vkey", "target": m.group(1), "value": m.group(2),
                          "needs_data": False, "data_label": "", "condition": "field_value_equals"})
            continue
        m = _VBS_PRESS_RE.search(line)
        if m:
            steps.append({"type": "press_button", "target": m.group(1), "value": "",
                          "needs_data": False, "data_label": "", "condition": "field_value_equals"})
            continue
        m = _VBS_SELECT_RE.search(line)
        if m:
            steps.append({"type": "select", "target": m.group(1), "value": "",
                          "needs_data": False, "data_label": "", "condition": "field_value_equals"})
            continue
        m = _VBS_CHECKBOX_RE.search(line)
        if m:
            steps.append({"type": "set_checkbox", "target": m.group(1), "value": m.group(2).lower(),
                          "needs_data": False, "data_label": "", "condition": "field_value_equals"})
            continue
        unrecognized += 1
    return steps, unrecognized


# =====================================================================================
# Disk persistence - same pattern as web_automation.py: everything lives under the active
# project's own folder (this time under a "sap_automation" top segment instead of "automation"),
# with a JSON index per artifact type plus the artifact's own file alongside it.
# =====================================================================================
def _sap_subdir(name):
    base = st.session_state.get("active_project_dir")
    if not base:
        return None
    d = os.path.join(base, "sap_automation", name)
    os.makedirs(d, exist_ok=True)
    return d


def _load_index(name, filename):
    d = _sap_subdir(name)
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
    d = _sap_subdir(name)
    if not d:
        return
    with open(os.path.join(d, filename), "w") as f:
        json.dump(items, f, indent=2)


def _get_modules():
    """The reusable transaction Module library - Tosca's core reuse concept. Each module is a
    named, described, parameterized block of steps (e.g. "VA01 - Create Standard Sales Order")
    that can be dropped into any Generate Script flow instead of rebuilding the same transaction
    steps from scratch every time."""
    if st.session_state.get("sapaut_modules_cache") is None:
        st.session_state["sapaut_modules_cache"] = _load_index("modules", "module_index.json")
    return st.session_state["sapaut_modules_cache"]


def _persist_modules(modules):
    st.session_state["sapaut_modules_cache"] = modules
    _save_index("modules", "module_index.json", modules)


def _add_module(name, tcode, description, steps, source_vbs=None):
    modules = _get_modules()
    params = sorted({s.get("data_label") for s in steps if s.get("needs_data") and s.get("data_label")})
    entry = {
        "id": f"mod_{int(time.time() * 1000)}", "name": name, "tcode": tcode.strip().upper(),
        "description": description, "steps": steps, "parameters": params,
        "source_vbs": source_vbs or "", "created_at": datetime.now(timezone.utc).isoformat(),
    }
    modules = [entry] + modules
    _persist_modules(modules)
    return entry


def _update_module(mod_id, **fields):
    modules = _get_modules()
    for m in modules:
        if m["id"] == mod_id:
            m.update(fields)
            if "steps" in fields:
                m["parameters"] = sorted({s.get("data_label") for s in fields["steps"]
                                           if s.get("needs_data") and s.get("data_label")})
            break
    _persist_modules(modules)


def _delete_module(mod_id):
    _persist_modules([m for m in _get_modules() if m["id"] != mod_id])


def _get_scripts():
    if st.session_state.get("sapaut_scripts_cache") is None:
        st.session_state["sapaut_scripts_cache"] = _load_index("scripts", "scripts_index.json")
    return st.session_state["sapaut_scripts_cache"]


def _save_generated_script(title, steps):
    scripts = _get_scripts()
    entry = {"id": f"sap_script_{int(time.time() * 1000)}", "title": title, "steps": steps,
              "created_at": datetime.now(timezone.utc).isoformat()}
    scripts = [entry] + scripts
    st.session_state["sapaut_scripts_cache"] = scripts
    _save_index("scripts", "scripts_index.json", scripts)
    return entry


def _get_reports():
    if st.session_state.get("sapaut_reports_cache") is None:
        st.session_state["sapaut_reports_cache"] = _load_index("reports", "reports_index.json")
    return st.session_state["sapaut_reports_cache"]


def _save_run_report(title, results, screenshots):
    d = _sap_subdir("reports")
    entry_id = f"sap_run_{int(time.time() * 1000)}"
    if d:
        run_dir = os.path.join(d, entry_id)
        os.makedirs(os.path.join(run_dir, "screenshots"), exist_ok=True)
        with open(os.path.join(run_dir, "report.json"), "w") as f:
            json.dump(results, f, indent=2)
        with open(os.path.join(run_dir, "report.html"), "w") as f:
            f.write(build_sap_html_report(title, results, screenshots))
        for label, png in (screenshots or {}).items():
            with open(os.path.join(run_dir, "screenshots", f"{label}.png"), "wb") as f:
                f.write(png)
    real_results = [r for r in results if r["status"] not in ("Info",)]
    passed = sum(1 for r in real_results if r["status"] == "Pass")
    reports = _get_reports()
    entry = {"id": entry_id, "title": title, "passed": passed, "total": len(real_results),
              "created_at": datetime.now(timezone.utc).isoformat()}
    reports = [entry] + reports
    st.session_state["sapaut_reports_cache"] = reports
    _save_index("reports", "reports_index.json", reports)
    return entry


# =====================================================================================
# Shared step editor - identical pattern/semantics to web_automation.py's copy, just pointed at
# SAP_STEP_TYPES/CONDITION_TYPES instead of the browser step types.
# =====================================================================================
def _step_editor_dataframe(steps):
    rows = []
    for s in steps:
        s_type = s.get("type", "start_transaction")
        rows.append({
            "Type": s_type if s_type in SAP_STEP_TYPES else "start_transaction",
            "Target / SAP GUI id": s.get("target", "") or "",
            "Value": SENSITIVE_VALUE_MASK if _is_sensitive_step(s) else (s.get("value", "") or ""),
            "Condition": s.get("condition", "field_value_equals") or "field_value_equals",
            "Needs test data?": bool(s.get("needs_data")),
            "Data label": s.get("data_label", "") or "",
        })
    return rows


def _dataframe_to_steps(rows):
    steps = []
    for row in rows:
        needs_data = bool(row.get("Needs test data?"))
        data_label = (row.get("Data label") or "").strip()
        raw_value = row.get("Value", "") or ""
        value = "" if (needs_data and raw_value == SENSITIVE_VALUE_MASK) else raw_value
        s_type = row.get("Type") or "start_transaction"
        if s_type not in SAP_STEP_TYPES:
            s_type = "start_transaction"
        steps.append({
            "type": s_type,
            "target": (row.get("Target / SAP GUI id", "") or "").strip(),
            "value": value.strip() if isinstance(value, str) else (value or ""),
            "condition": row.get("Condition") or "field_value_equals",
            "needs_data": needs_data,
            "data_label": data_label,
        })
    return steps


def _render_step_editor(namespace, initial_steps):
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
            "Type": st.column_config.SelectboxColumn(options=SAP_STEP_TYPES, required=True),
            "Condition": st.column_config.SelectboxColumn(
                options=CONDITION_TYPES,
                help="Only used by an 'if_start' step - which kind of check starts the block."),
            "Needs test data?": st.column_config.CheckboxColumn(
                help="Tick for any real value that should be supplied at run time instead of "
                     "stored here."),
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
                   "unclosed if simply keeps everything after it inside that condition.")
    with st.expander("ℹ️ Step type reference"):
        for t in SAP_STEP_TYPES:
            st.caption(f"**{t}** — {STEP_HELP[t]}")
    return working_steps


# =====================================================================================
# The downloadable local runner - the ONLY piece of this module that actually talks to SAP GUI
# Scripting, and it does so entirely on the tester's own Windows machine, never on Scout's server.
# =====================================================================================
def build_standalone_runner(steps, title):
    """Returns a complete, single-file Python script (pywin32-based) that a tester downloads and
    runs on their own Windows machine, where SAP GUI is already open and logged into the target
    system. It connects to the SAP GUI Scripting engine exactly like the reference VBScript
    (GetObject("SAPGUI") -> GetScriptingEngine -> Children(...)), executes the given step recipe
    against a chosen connection/session, and writes a JSON result file in the same shape Scout's
    Execute & Report stage expects (results list + base64 screenshot dict) - the same shape Web
    Automation's own run results use, so both modules can share reporting/rendering conventions.

    A DELIBERATE privacy choice: the recipe embedded below NEVER contains a real value for any step
    flagged needs_data=True (see _dataframe_to_steps/_is_sensitive_step upstream - Scout only ever
    stores/exports an empty value for those). At run time, this script prompts for each one
    interactively on the tester's own machine (via getpass for anything sensitive-looking, plain
    input() otherwise) - or reads them from a local sap_test_data.json file the tester fills in
    themselves and keeps on their own machine - so real test data (customer numbers, amounts,
    credentials) never has to pass through Scout's server or browser session at all, a stricter
    guarantee than most BYOK-based automation can make."""
    recipe_json = json.dumps(steps, indent=2)
    return f'''#!/usr/bin/env python3
"""Scout SAP GUI Runner - generated for: {title}
Run on the Windows machine where SAP GUI for Windows is already open and logged into your target
system, with scripting enabled (SAP Logon > Options > Accessibility & Scripting > Scripting).

Usage:
    pip install pywin32
    python scout_sap_runner.py --check                     (verify the connection, list open sessions)
    python scout_sap_runner.py --run --out result.json      (run the embedded recipe, write results)
    python scout_sap_runner.py --run --data sap_test_data.json --out result.json
        (sap_test_data.json: a flat {{"data_label": "value", ...}} file YOU create on this machine -
        it is never generated or seen by Scout, so real test data never leaves this machine)

Upload the resulting result.json back into Scout's Execute & Report stage to see pass/fail per
step and any screenshots captured.
"""
import argparse
import base64
import getpass
import io
import json
import sys
import time

try:
    import win32com.client
except ImportError:
    print("This script needs pywin32: run  pip install pywin32", file=sys.stderr)
    sys.exit(1)

SENSITIVE_HINTS = {SENSITIVE_LABEL_HINTS!r}

RECIPE = {recipe_json}


def connect(connection_index=0, session_index=0):
    sap_gui_auto = win32com.client.GetObject("SAPGUI")
    application = sap_gui_auto.GetScriptingEngine
    connection = application.Children(connection_index)
    session = connection.Children(session_index)
    return application, connection, session


def check():
    result = {{"pywin32_ok": True, "sapgui_ok": False, "connections": [], "error": None}}
    try:
        sap_gui_auto = win32com.client.GetObject("SAPGUI")
        application = sap_gui_auto.GetScriptingEngine
        result["sapgui_ok"] = True
        for i in range(application.Children.Count):
            conn = application.Children(i)
            result["connections"].append({{
                "index": i, "description": getattr(conn, "Description", ""),
                "sessions": conn.Children.Count,
            }})
    except Exception as e:
        result["error"] = str(e)
    print(json.dumps(result, indent=2))
    return result


def _collect_data(steps, data_file):
    supplied = {{}}
    if data_file:
        try:
            with open(data_file, "r") as f:
                supplied = json.load(f)
        except Exception as e:
            print(f"Warning: couldn't read {{data_file}}: {{e}}", file=sys.stderr)
    values = {{}}
    labels = sorted({{s.get("data_label") for s in steps if s.get("needs_data") and s.get("data_label")}})
    for label in labels:
        if label in supplied:
            values[label] = supplied[label]
            continue
        is_sensitive = any(h in label.lower() for h in SENSITIVE_HINTS)
        prompt = f"Enter value for '{{label}}': "
        values[label] = getpass.getpass(prompt) if is_sensitive else input(prompt)
    return values


def _screenshot(session, label, out):
    # GuiMainWindow commonly exposes a Handle property for exactly this purpose in real-world SAP
    # GUI Scripting use, though it isn't guaranteed on every SAP GUI patch level - fails gracefully
    # (skips the screenshot, keeps the run going) rather than aborting the whole run over this.
    try:
        import win32gui
        from PIL import ImageGrab
        wnd = session.findById("wnd[0]")
        handle = wnd.Handle
        rect = win32gui.GetWindowRect(handle)
        img = ImageGrab.grab(bbox=rect)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        out[label] = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        print(f"(screenshot '{{label}}' skipped: {{e}})", file=sys.stderr)


def _eval_condition(step, session, variables):
    condition = (step.get("condition") or "field_value_equals").strip()
    target = (step.get("target") or "").strip()
    value = (step.get("value") or "").strip()
    try:
        if condition == "status_bar_error":
            sbar = session.findById("wnd[0]/sbar")
            return sbar.messageType not in ("E", "A")
        elif condition == "variable_equals":
            return str(variables.get(target, "")) == value
        else:
            return str(session.findById(target).text) == value
    except Exception:
        return False


def run(steps, data_values, connection_index=0, session_index=0):
    application, connection, session = connect(connection_index, session_index)
    results = []
    screenshots = {{}}
    variables = {{}}
    if_stack = []

    for idx, step in enumerate(steps, start=1):
        s_type = step.get("type", "start_transaction")
        target = step.get("target", "") or ""
        raw_value = step.get("value", "") or ""
        value = data_values.get(step.get("data_label"), raw_value) if step.get("needs_data") else raw_value

        currently_skipping = any(f["skip"] for f in if_stack)

        if s_type == "if_start":
            ancestor_skip = currently_skipping
            cond_result = None if ancestor_skip else _eval_condition(step, session, variables)
            skip = ancestor_skip or (cond_result is False)
            if_stack.append({{"ancestor_skip": ancestor_skip, "cond_result": cond_result, "skip": skip}})
            results.append({{"step": idx, "type": s_type, "target": target, "status": "Info",
                             "detail": f"condition={{cond_result}}", "elapsed": 0}})
            continue
        elif s_type == "if_else":
            if if_stack:
                frame = if_stack[-1]
                frame["skip"] = True if frame["ancestor_skip"] else bool(frame["cond_result"])
            results.append({{"step": idx, "type": s_type, "target": target, "status": "Info",
                             "detail": "", "elapsed": 0}})
            continue
        elif s_type == "if_end":
            if if_stack:
                if_stack.pop()
            results.append({{"step": idx, "type": s_type, "target": target, "status": "Info",
                             "detail": "", "elapsed": 0}})
            continue

        if currently_skipping:
            results.append({{"step": idx, "type": s_type, "target": target, "status": "Skipped",
                             "detail": "(condition was false)", "elapsed": 0}})
            continue

        start = time.time()
        status, detail = "Pass", ""
        try:
            if s_type == "start_transaction":
                session.StartTransaction(value)
            elif s_type == "set_text":
                session.findById(target).text = value
            elif s_type == "send_vkey":
                session.findById(target or "wnd[0]").sendVKey(int(value or 0))
            elif s_type == "press_button":
                session.findById(target).press()
            elif s_type == "select":
                session.findById(target).select()
            elif s_type == "set_checkbox":
                session.findById(target).selected = value.strip().lower() in ("true", "1", "yes")
            elif s_type == "grid_set_cell":
                row_s, col, cell_value = value.split("|", 2)
                session.findById(target).ModifyCell(int(row_s), col, cell_value)
            elif s_type == "grid_click_cell":
                row_s, col = value.split("|", 1)
                session.findById(target).Click(int(row_s), col)
            elif s_type == "assert_field_value":
                actual = str(session.findById(target).text)
                if actual != value:
                    status, detail = "Fail", f"expected {{value!r}}, got {{actual!r}}"
            elif s_type == "assert_no_error":
                sbar = session.findById("wnd[0]/sbar")
                if sbar.messageType in ("E", "A"):
                    status, detail = "Fail", f"status bar: {{sbar.text}}"
                else:
                    detail = sbar.text
            elif s_type == "wait":
                time.sleep(float(value or 0) / 1000.0)
            elif s_type == "screenshot":
                _screenshot(session, value or f"step_{{idx}}", screenshots)
            elif s_type == "set_variable":
                variables[target or "var"] = value
            elif s_type == "end_transaction":
                session.EndTransaction()
        except Exception as e:
            status, detail = "Fail", str(e)

        elapsed = round(time.time() - start, 3)
        results.append({{"step": idx, "type": s_type, "target": target, "status": status,
                         "detail": detail, "elapsed": elapsed}})

    _screenshot(session, "final", screenshots)
    return results, screenshots


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--data", default=None)
    parser.add_argument("--out", default="result.json")
    parser.add_argument("--connection-index", type=int, default=0)
    parser.add_argument("--session-index", type=int, default=0)
    args = parser.parse_args()

    if args.check:
        check()
    elif args.run:
        data_values = _collect_data(RECIPE, args.data)
        results, screenshots = run(RECIPE, data_values, args.connection_index, args.session_index)
        with open(args.out, "w") as f:
            json.dump({{"results": results, "screenshots": screenshots}}, f, indent=2)
        real = [r for r in results if r["status"] not in ("Info",)]
        passed = sum(1 for r in real if r["status"] == "Pass")
        print(f"{{passed}}/{{len(real)}} steps passed - wrote {{args.out}}")
    else:
        parser.print_help()
'''


# =====================================================================================
# Result ingestion + reporting - shares the exact per-step result shape and reporting look as
# web_automation.py's build_html_report, so results feel consistent across both modules.
# =====================================================================================
def parse_result_json(uploaded_bytes):
    """Parses a result.json the local runner produced. Returns (results, screenshots, error)."""
    try:
        data = json.loads(uploaded_bytes)
        results = data.get("results", [])
        screenshots_b64 = data.get("screenshots", {}) or {}
        screenshots = {label: base64.b64decode(b64) for label, b64 in screenshots_b64.items()}
        if not isinstance(results, list):
            return None, None, "result.json's 'results' field is not a list."
        return results, screenshots, None
    except Exception as e:
        return None, None, f"Couldn't parse this file as a Scout SAP result.json: {e}"


def build_sap_html_report(test_title, results, screenshots):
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
<html><head><meta charset="utf-8"><title>Scout SAP Automation Report - {test_title}</title>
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
<div class="meta">Generated {generated} &middot; Executed via the local SAP GUI runner</div>
<div class="summary">Result: {passed}/{total} steps passed</div>
<table><thead><tr><th>#</th><th>Type</th><th>Target / SAP GUI id</th><th>Status</th><th>Time</th><th>Detail</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table>
</div>
<div class="card"><h1 style="font-size:16px;">Screenshots</h1>{''.join(shots_html) or '<p>No screenshots captured.</p>'}</div>
</body></html>"""


# =====================================================================================
# CSV-driven data mapping - identical pattern to Web Automation's, reused verbatim.
# =====================================================================================
def _guess_column_for_label(label, columns):
    label_norm = label.lower().replace("_", "").replace(" ", "")
    for col in columns:
        if col.lower().replace("_", "").replace(" ", "") == label_norm:
            return col
    for col in columns:
        col_norm = col.lower().replace("_", "").replace(" ", "")
        if label_norm in col_norm or col_norm in label_norm:
            return col
    return None


def _csv_row_to_data_values(row, column_map):
    values = {}
    for label, col in column_map.items():
        if col:
            v = row.get(col, "")
            values[label] = "" if pd.isna(v) else str(v)
        else:
            values[label] = ""
    return values


# =====================================================================================
# AI-assisted step generation - a background job like every other AI call in Scout, using the
# shared ai_client.call_model_text() so BYOK (including the Local LLM/Ollama option) works the same
# way here as everywhere else.
# =====================================================================================
def _run_ai_generate_job(job, description, tcode):
    provider = st.session_state.get("byok_provider", "")
    api_key = st.session_state.get("byok_api_key", "")
    model = st.session_state.get("byok_model", "")
    if not api_key:
        job["status"] = "error"
        job["error"] = "No AI provider configured - set one up in Settings first."
        return
    prompt = f"Transaction code: {tcode or '(not given - infer one)'}\nProcess description: {description}"
    try:
        text = call_model_text(provider, api_key, model, STEP_GEN_SYSTEM_PROMPT,
                                [{"type": "text", "text": prompt}], max_tokens=3000)
        steps = extract_json_array(text) or []
        clean = []
        for s in steps:
            if not isinstance(s, dict) or s.get("type") not in SAP_STEP_TYPES:
                continue
            clean.append({
                "type": s.get("type"), "target": s.get("target", "") or "",
                "value": s.get("value", "") or "", "needs_data": bool(s.get("needs_data")),
                "data_label": s.get("data_label", "") or "", "condition": "field_value_equals",
            })
        job["result"] = clean
        job["messages"].append(("success", f"AI proposed {len(clean)} step(s) - review the SAP GUI "
                                            "ids below carefully, they're best-effort guesses "
                                            "unless you gave exact ones."))
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)


# =====================================================================================
# UI - 5 stages, single-active-stage router (same pattern as web_automation.py's WAUT_STAGES).
# =====================================================================================
SAP_STAGES = ["\U0001F5A5\uFE0F Setup & Runner", "\U0001F9E9 Module Library",
              "\U0001F534 Import Recording", "\U0001F6E0\uFE0F Generate Script",
              "\u25B6\uFE0F Execute & Report"]


def _goto_stage(label):
    st.session_state["sapaut_subtab"] = label
    st.session_state.pop("sapaut_subtab_widget", None)


def _ensure_state():
    st.session_state.setdefault("sapaut_subtab", SAP_STAGES[0])
    if st.session_state["sapaut_subtab"] not in SAP_STAGES:
        st.session_state["sapaut_subtab"] = SAP_STAGES[0]


def _render_setup_tab():
    st.caption("SAP GUI Scripting only works on a Windows machine that already has SAP GUI for "
               "Windows installed and logged into your target system - there is no cloud/headless "
               "equivalent. This stage is about getting THAT machine ready, not Scout's server.")
    st.markdown("#### 1. Enable scripting (one-time, per SAP system + per Windows machine)")
    st.caption("In SAP Logon: Options (top-left icon) → Accessibility & Scripting → Scripting → "
               "check \"Enable scripting\". Your Basis team may also need to enable scripting "
               "server-side (RZ11 parameter `sapgui/user_scripting` = TRUE) if it's disabled "
               "system-wide - ask them if the check below can't see any connection at all.")
    st.markdown("#### 2. Install the runner's one dependency")
    st.code("pip install pywin32 pillow", language="bash")
    st.caption("`pillow` is only needed if you want screenshots captured during a run.")
    st.markdown("#### 3. Check readiness")
    st.caption("Download this small script, run it on the Windows machine (with SAP GUI already "
               "open and logged in), and paste its output below - it never sends anything to "
               "Scout on its own, so this is the only way for Scout to \"see\" whether that "
               "machine is ready.")
    check_script = (
        "import json, sys\n"
        "try:\n"
        "    import win32com.client\n"
        "except ImportError:\n"
        "    print(json.dumps({'pywin32_ok': False, 'error': 'pywin32 not installed'})); sys.exit(0)\n"
        "result = {'pywin32_ok': True, 'sapgui_ok': False, 'connections': [], 'error': None}\n"
        "try:\n"
        "    app = win32com.client.GetObject('SAPGUI').GetScriptingEngine\n"
        "    result['sapgui_ok'] = True\n"
        "    for i in range(app.Children.Count):\n"
        "        c = app.Children(i)\n"
        "        result['connections'].append({'index': i, 'description': getattr(c, 'Description', ''), 'sessions': c.Children.Count})\n"
        "except Exception as e:\n"
        "    result['error'] = str(e)\n"
        "print(json.dumps(result, indent=2))\n"
    )
    st.download_button("📥 Download scout_sap_check.py", check_script,
                        file_name="scout_sap_check.py", mime="text/x-python")
    pasted = st.text_area("Paste the script's output here", key="sapaut_check_output", height=140)
    if pasted.strip():
        try:
            result = json.loads(pasted)
            if not result.get("pywin32_ok"):
                st.error(f"pywin32 isn't installed on that machine yet: {result.get('error', '')}")
            elif not result.get("sapgui_ok"):
                st.error(f"Couldn't reach the SAP GUI Scripting engine: {result.get('error', '')} "
                         "- confirm SAP GUI is open, logged in, and scripting is enabled (step 1).")
            else:
                conns = result.get("connections", [])
                if not conns:
                    st.warning("SAP GUI Scripting is reachable, but no connections are open yet - "
                               "log into your SAP system in SAP GUI, then re-run the check.")
                else:
                    st.success(f"Ready - {len(conns)} open connection(s) found.")
                    st.dataframe(conns, width="stretch", hide_index=True)
        except Exception:
            st.error("That didn't parse as JSON - paste the script's exact console output.")


def _render_modules_tab():
    st.caption("Reusable, parameterized transaction building blocks - build a library of \"VA01 - "
               "Create Sales Order\", \"ME21N - Create PO\", etc. once, then drop them into any "
               "Generate Script flow instead of rebuilding the same steps every time - the same "
               "idea as Tosca's Modules.")
    modules = _get_modules()
    with st.expander("➕ New module", expanded=not modules):
        name = st.text_input("Module name", key="sapaut_new_mod_name",
                              placeholder="e.g. VA01 - Create Standard Sales Order")
        tcode = st.text_input("Transaction code", key="sapaut_new_mod_tcode", placeholder="VA01")
        description = st.text_area("Description", key="sapaut_new_mod_desc")
        st.caption("Add steps below, or leave empty and edit them after creating the module.")
        steps = _render_step_editor("sapaut_new_mod", [
            {"type": "start_transaction", "target": "", "value": tcode or "", "needs_data": False,
             "data_label": "", "condition": "field_value_equals"},
        ])
        if st.button("💾 Save module", key="sapaut_new_mod_save", disabled=not name.strip()):
            entry = _add_module(name, tcode, description, steps)
            st.session_state.pop("sapaut_new_mod_orig", None)
            st.session_state.pop("sapaut_new_mod_work", None)
            st.success(f"Saved - {entry['name']} ({len(steps)} step(s)).")
            st.rerun()

    st.markdown(f"#### Library ({len(modules)} module(s))")
    for mod in modules:
        with st.expander(f"🧩 {mod['name']}  ·  {mod['tcode']}  ·  {len(mod['steps'])} step(s)"):
            st.caption(mod.get("description", ""))
            if mod.get("parameters"):
                st.caption(f"Parameters: {', '.join(mod['parameters'])}")
            steps = _render_step_editor(f"sapaut_mod_{mod['id']}", mod["steps"])
            col1, col2 = st.columns(2)
            with col1:
                if st.button("💾 Save changes", key=f"sapaut_mod_save_{mod['id']}"):
                    _update_module(mod["id"], steps=steps)
                    st.success("Saved.")
            with col2:
                if st.button("🗑️ Delete module", key=f"sapaut_mod_del_{mod['id']}"):
                    _delete_module(mod["id"])
                    st.rerun()


def _render_import_tab():
    st.caption("SAP GUI for Windows has its own built-in recorder (same place scripting is "
               "enabled - SAP Logon → Options → Accessibility & Scripting → Scripting → Recording "
               "and Playback). Record a flow there, then paste the .vbs file's contents here to "
               "turn it into an editable Scout step list.")
    raw = st.text_area("Paste the recorded .vbs content", key="sapaut_import_raw", height=220)
    if st.button("🔎 Parse recording", key="sapaut_import_parse_btn", disabled=not raw.strip()):
        redacted = _redact_sap_vbs(raw)
        steps, unrecognized = parse_sap_vbs_recording(redacted)
        st.session_state["sapaut_import_steps"] = steps
        st.session_state["sapaut_import_redacted"] = redacted
        st.session_state["sapaut_import_unrecognized"] = unrecognized
        st.session_state.pop("sapaut_import_orig", None)
        st.session_state.pop("sapaut_import_work", None)

    steps = st.session_state.get("sapaut_import_steps")
    if steps is not None:
        unrecognized = st.session_state.get("sapaut_import_unrecognized", 0)
        st.success(f"Parsed {len(steps)} step(s)." + (
            f" {unrecognized} line(s) weren't recognized and were skipped - check the original "
            "text below if something important is missing." if unrecognized else ""))
        with st.expander("Redacted raw recording"):
            st.code(st.session_state.get("sapaut_import_redacted", ""), language="vbscript")
        working = _render_step_editor("sapaut_import", steps)
        nav_col1, nav_col2 = st.columns(2)
        with nav_col1:
            mod_name = st.text_input("Save as a new module named:", key="sapaut_import_mod_name")
            if st.button("🧩 Save to Module Library", key="sapaut_import_save_mod",
                         disabled=not mod_name.strip()):
                tcode = next((s["value"] for s in working if s["type"] == "start_transaction"), "")
                _add_module(mod_name, tcode, "Imported from a recorded .vbs script.", working,
                            source_vbs=st.session_state.get("sapaut_import_redacted", ""))
                st.success("Saved to the Module Library.")
        with nav_col2:
            if st.button("➡️ Send to Generate Script", key="sapaut_import_goto_gen"):
                st.session_state["sapaut_gen_steps_seed"] = working
                st.session_state.pop("sapaut_gen_orig", None)
                st.session_state.pop("sapaut_gen_work", None)
                _goto_stage(SAP_STAGES[3])
                st.rerun()


def _render_generate_tab():
    st.caption("Compose a full business-process flow - insert Module Library entries in order, "
               "add ad-hoc steps, optionally ask AI for a first draft, then edit like any other "
               "step list.")
    with st.expander("🤖 AI: draft steps from a description"):
        description = st.text_area("Describe the business process", key="sapaut_ai_desc",
                                    placeholder="e.g. Create a standard sales order for customer "
                                                 "1032 with material 100-100, quantity 10")
        tcode = st.text_input("Transaction code (optional)", key="sapaut_ai_tcode")
        if st.button("Generate draft steps", key="sapaut_ai_btn", disabled=not description.strip()):
            bg_jobs.start("sapaut_ai_job", _run_ai_generate_job, description, tcode)
            st.rerun()
        job = bg_jobs.get("sapaut_ai_job")
        if job and job["status"] == "running":
            st.info("Asking the configured AI provider for a draft...")
            bg_jobs.poll_and_rerun()
        elif job and job["status"] in ("done", "error"):
            result, messages, err = bg_jobs.finish("sapaut_ai_job")
            bg_jobs.replay_messages(messages)
            if err:
                st.error(f"Couldn't generate a draft: {err}")
            elif result:
                st.session_state["sapaut_gen_steps_seed"] = result
                st.session_state.pop("sapaut_gen_orig", None)
                st.session_state.pop("sapaut_gen_work", None)
                st.rerun()

    modules = _get_modules()
    if modules:
        with st.expander("🧩 Insert a module"):
            names = [f"{m['name']} ({m['tcode']})" for m in modules]
            chosen = st.selectbox("Module", names, key="sapaut_gen_insert_pick")
            if st.button("➕ Append to working steps", key="sapaut_gen_insert_btn"):
                mod = modules[names.index(chosen)]
                current = st.session_state.get("sapaut_gen_work") or \
                    st.session_state.get("sapaut_gen_steps_seed") or []
                st.session_state["sapaut_gen_steps_seed"] = current + [dict(s) for s in mod["steps"]]
                st.session_state.pop("sapaut_gen_orig", None)
                st.session_state.pop("sapaut_gen_work", None)
                st.rerun()

    seed = st.session_state.get("sapaut_gen_steps_seed") or [
        {"type": "start_transaction", "target": "", "value": "", "needs_data": False,
         "data_label": "", "condition": "field_value_equals"},
    ]
    working = _render_step_editor("sapaut_gen", seed)

    title = st.text_input("Test/flow title", key="sapaut_gen_title",
                           placeholder="e.g. Create sales order end-to-end")
    if st.button("💾 Save generated script", key="sapaut_gen_save_btn", disabled=not title.strip()):
        _save_generated_script(title, working)
        st.success("Saved to the Scripts repo.")
    if working:
        if st.button("▶️ Go to Execute & Report", key="sapaut_gen_goto_exec"):
            st.session_state["sapaut_exec_steps"] = working
            st.session_state["sapaut_exec_title"] = title or "Untitled SAP flow"
            _goto_stage(SAP_STAGES[4])
            st.rerun()


def _render_execute_tab():
    st.caption("Scout can't run this itself (see the Setup stage) - it builds the ready-to-run "
               "package below, you run it on the Windows machine with SAP GUI open, then upload "
               "the result file it writes so Scout can show pass/fail and screenshots here.")

    scripts = _get_scripts()
    if scripts:
        names = [s["title"] for s in scripts]
        picked = st.selectbox("Or load a saved script", ["(current working steps)"] + names,
                               key="sapaut_exec_load_pick")
        if picked != "(current working steps)" and st.button("Load", key="sapaut_exec_load_btn"):
            entry = scripts[names.index(picked)]
            st.session_state["sapaut_exec_steps"] = entry["steps"]
            st.session_state["sapaut_exec_title"] = entry["title"]
            st.rerun()

    steps = st.session_state.get("sapaut_exec_steps") or []
    title = st.session_state.get("sapaut_exec_title", "Untitled SAP flow")
    if not steps:
        st.info("No steps loaded yet - build one in Generate Script (or Import Recording) first, "
                "then use its \"Go to Execute & Report\" button.")
        return

    st.markdown(f"**{title}** — {len(steps)} step(s)")
    data_labels = sorted({s.get("data_label") for s in steps if s.get("needs_data") and s.get("data_label")})
    if data_labels:
        st.caption(f"This flow needs test data for: {', '.join(data_labels)}. That data is "
                   "supplied on the Windows machine when the runner actually executes - Scout "
                   "never collects or stores it, so nothing sensitive has to pass through here.")
        up = st.file_uploader("Optional: build a sap_test_data.json template from a CSV",
                               type=["csv"], key="sapaut_exec_csv")
        if up is not None:
            df = pd.read_csv(up)
            columns = list(df.columns)
            column_map = {}
            for label in data_labels:
                guess = _guess_column_for_label(label, columns)
                column_map[label] = st.selectbox(f"Column for '{label}'", ["(none)"] + columns,
                                                  index=(columns.index(guess) + 1) if guess else 0,
                                                  key=f"sapaut_exec_col_{label}")
            column_map = {k: (None if v == "(none)" else v) for k, v in column_map.items()}
            row_idx = st.number_input("Row to use", min_value=0, max_value=max(len(df) - 1, 0),
                                       value=0, key="sapaut_exec_csv_row")
            values = _csv_row_to_data_values(df.to_dict("records")[row_idx], column_map)
            st.download_button("📥 Download sap_test_data.json for this row",
                                json.dumps(values, indent=2), file_name="sap_test_data.json",
                                mime="application/json")

    st.markdown("#### Download the runner")
    runner_script = build_standalone_runner(steps, title)
    st.download_button("📥 Download scout_sap_runner.py", runner_script,
                        file_name="scout_sap_runner.py", mime="text/x-python")
    st.code(f"pip install pywin32 pillow\n"
            f"python scout_sap_runner.py --run --out result.json\n"
            f"# (add --data sap_test_data.json if this flow needs test data)", language="bash")

    st.markdown("#### Upload the result")
    result_file = st.file_uploader("result.json", type=["json"], key="sapaut_exec_result_upload")
    if result_file is not None:
        results, screenshots, err = parse_result_json(result_file.read())
        if err:
            st.error(err)
        else:
            st.session_state["sapaut_exec_results"] = results
            st.session_state["sapaut_exec_screenshots"] = screenshots
            _save_run_report(title, results, screenshots)

    results = st.session_state.get("sapaut_exec_results")
    screenshots = st.session_state.get("sapaut_exec_screenshots") or {}
    if results:
        real_results = [r for r in results if r["status"] not in ("Info",)]
        passed = sum(1 for r in real_results if r["status"] == "Pass")
        st.markdown(f"**Run result: {passed}/{len(real_results)} steps passed**")
        st.dataframe(
            [{"#": r["step"], "Type": r["type"], "Target": r["target"], "Status": r["status"],
              "Time (s)": r["elapsed"], "Detail": r["detail"]} for r in results],
            width="stretch", hide_index=True,
        )
        if "final" in screenshots:
            st.image(screenshots["final"], caption="Final screen state", width="stretch")
        html_report = build_sap_html_report(title, results, screenshots)
        st.download_button("📄 Download HTML report", html_report,
                            file_name="Scout_SAP_AutomationReport.html", mime="text/html")


def render_sap_automation_tab():
    _ensure_state()
    chosen = st.radio("Stage", SAP_STAGES, horizontal=True, key="sapaut_subtab_widget",
                       index=SAP_STAGES.index(st.session_state["sapaut_subtab"]),
                       label_visibility="collapsed")
    st.session_state["sapaut_subtab"] = chosen
    st.divider()
    if chosen == SAP_STAGES[0]:
        _render_setup_tab()
    elif chosen == SAP_STAGES[1]:
        _render_modules_tab()
    elif chosen == SAP_STAGES[2]:
        _render_import_tab()
    elif chosen == SAP_STAGES[3]:
        _render_generate_tab()
    else:
        _render_execute_tab()
