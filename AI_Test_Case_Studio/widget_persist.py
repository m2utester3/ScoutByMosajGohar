"""Small helper so a keyed widget's value survives being conditionally skipped for a script run
(for example, while a background job's progress panel is shown in its place - see bg_jobs.py).

Streamlit drops a keyed widget's entry from st.session_state if the widget isn't instantiated on
the immediately preceding run, even though the key itself still "exists" conceptually - so a value
the user typed can silently reset to blank the next time the widget reappears. Newer Streamlit
builds have a persist_state=... widget parameter for this, but it isn't available in the range of
Streamlit versions Scout needs to run on, so this reimplements the same idea with plain
session_state reads/writes that work on any version.

Usage - wrap the widget call with the two helper calls, using the SAME key:

    persist_widget("extra_notes_input", "")
    extra_notes = st.text_area(..., key="extra_notes_input")
    save_widget("extra_notes_input")
"""
import streamlit as st


def _shadow_key(key):
    return f"_persist__{key}"


def persist_widget(key, default=None, valid_values=None):
    """Call BEFORE instantiating a keyed widget. If the widget's own session_state entry is
    currently missing (it wasn't rendered on the last run) but a backup copy exists, restore it
    so the widget picks the old value back up as its initial value this run.

    valid_values : for selectbox/multiselect-style widgets whose valid options can change
    between runs (e.g. a folder listing) - if given, the restored value(s) are only used if
    still present among the current options, otherwise the default is used instead so the
    widget never gets fed a now-invalid value."""
    shadow = _shadow_key(key)
    if key not in st.session_state:
        restored = st.session_state.get(shadow, default)
        if valid_values is not None:
            if isinstance(restored, (list, tuple, set)):
                restored = [v for v in restored if v in valid_values] or default
            elif restored not in valid_values:
                restored = default
        st.session_state[key] = restored


def save_widget(key):
    """Call AFTER instantiating a keyed widget, to snapshot its current value into the backup
    copy that persist_widget() will restore from later if the widget gets skipped for a run."""
    if key in st.session_state:
        st.session_state[_shadow_key(key)] = st.session_state[key]
