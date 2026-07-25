"""Generic background-job helper.

Streamlit only ever runs one script pass per session at a time: the moment the user does
anything else - clicks a different sidebar item, changes a widget - Streamlit tears down
whatever the current run was doing and starts a brand new one from the top. Historically every
long-running action in Scout (an AI call, a batched loop of AI calls, a load test, a Playwright
run) executed directly inline in that script run, so navigating away mid-generation didn't pause
it - it killed it outright. Coming back to the page then showed a fresh, empty run with no memory
that anything had ever been in progress.

This module runs that slow work on a real background Python thread instead, decoupled from any
particular script run. The thread keeps going regardless of what page the user is looking at or
how many times the script reruns for unrelated reasons; its progress and final result are stored
in a plain dict inside st.session_state, which - unlike any single script run - persists for the
whole browser session. Whichever page checks the job's key on any later rerun (including one
triggered by navigating back to that page) sees the latest progress or the finished result.

Usage:

    import bg_jobs

    if st.button("Generate", disabled=bg_jobs.is_running("tc_gen")):
        bg_jobs.start("tc_gen", _do_generation, provider, api_key, model, ...)

    job = bg_jobs.get("tc_gen")
    if job and job["status"] == "running":
        st.info("Running in the background - feel free to switch tabs; it'll keep going.")
        st.progress(job["progress"], text=job["note"])
        bg_jobs.poll_and_rerun()
    elif job and job["status"] in ("done", "error"):
        result, messages, error = bg_jobs.finish("tc_gen")
        ...use result, replay messages, show error...

The target function receives a `job` dict as its first argument and should update it in place to
report progress - it must NOT call any st.* widget/rendering function itself (only the main
thread, inside the normal script run, may do that); instead it should append status text to
job["messages"] as a list of (kind, text) tuples (kind being "success"/"warning"/"error"/"info")
for the main thread to replay once the job is consumed.
"""
import threading
import time

import streamlit as st
from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx


def _key(job_key):
    return f"_bg_job__{job_key}"


def is_running(job_key):
    job = st.session_state.get(_key(job_key))
    return bool(job and job.get("status") == "running")


def get(job_key):
    return st.session_state.get(_key(job_key))


def start(job_key, target, *args, **kwargs):
    """Launch target(job, *args, **kwargs) on a background thread. No-op if a job with this key
    is already running. Returns the job dict."""
    existing = st.session_state.get(_key(job_key))
    if existing and existing.get("status") == "running":
        return existing

    job = {"status": "running", "progress": 0.0, "note": "Starting...", "result": None,
           "error": None, "messages": []}
    st.session_state[_key(job_key)] = job
    ctx = get_script_run_ctx()

    def _runner():
        try:
            target(job, *args, **kwargs)
            if job["status"] == "running":
                job["status"] = "done"
        except Exception as e:
            job["status"] = "error"
            job["error"] = str(e)

    thread = threading.Thread(target=_runner, daemon=True)
    if ctx is not None:
        add_script_run_ctx(thread, ctx)
    thread.start()
    return job


def finish(job_key):
    """Call once a job's status is 'done' or 'error' to retrieve (result, messages, error) and
    clear the job slot so it isn't re-consumed on the next rerun."""
    job = st.session_state.pop(_key(job_key), None)
    if not job:
        return None, [], None
    return job.get("result"), job.get("messages", []), job.get("error")


def clear(job_key):
    st.session_state.pop(_key(job_key), None)


def replay_messages(messages):
    for kind, text in messages:
        getattr(st, kind, st.write)(text)


def poll_and_rerun(seconds=1.2):
    """Call this after rendering a running job's progress UI so the page keeps refreshing (only
    while the user is actually looking at this page) until the background thread finishes. Has no
    bearing on the job itself, which runs independent of any script rerun."""
    time.sleep(seconds)
    st.rerun()
