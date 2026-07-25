"""Performance Testing module for Scout: two load-testing engines against a URL - a lightweight
built-in generator, and a real Locust integration (industry-standard workload models via a custom
LoadTestShape, run headlessly through the actual `locust` CLI in a subprocess and parsed from its
own CSV output) - configurable virtual users (capped to keep this a "light" tool rather than a DoS
generator), throughput and latency-percentile metrics, status/error breakdown, and CPU/memory
utilization graphs sampled from the load generator itself (this machine) via psutil - NOT the
target server's own metrics, since Scout has no access to the target's infrastructure/monitoring.
AI-generated tuning suggestions are produced from the observed results. Split out of app.py;
imported and called from app.py's nav router."""
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import pandas as pd
import requests
import streamlit as st

import ui_theme

try:
    import psutil
except ImportError:
    psutil = None

import auth
import bg_jobs
from widget_persist import persist_widget, save_widget
from ai_client import call_model_text

MAX_VUS = 50
MAX_DURATION_S = 120
REQUEST_TIMEOUT = 15
USER_AGENT = "Scout-PerformanceLoadTester/1.0"

ENGINES = ["Built-in (Scout)", "Locust (industry-standard)"]
ENGINE_HELP = {
    "Built-in (Scout)": "No extra install needed - a lightweight in-process generator good for a "
                        "quick check.",
    "Locust (industry-standard)": "Runs the real `locust` tool headlessly in the background and "
                                   "reads its own stats - the same engine teams use for serious "
                                   "load testing. Requires `pip install locust` (already in "
                                   "requirements.txt).",
}

WORKLOAD_MODELS = ["Constant load", "Ramp-up", "Spike", "Soak"]
WORKLOAD_HELP = {
    "Constant load": "All virtual users start at once and run for the full duration - a steady-"
                     "state throughput/latency baseline.",
    "Ramp-up": "Virtual users are added gradually over the first half of the run, then the full "
               "count holds for the rest - finds the point where performance starts to degrade.",
    "Spike": "A low baseline of users runs throughout, with a short, sudden burst up to the full "
             "count partway through - tests recovery from a traffic spike.",
    "Soak": "A modest, steady user count runs for a longer duration - surfaces slow leaks (memory "
            "growth, connection exhaustion) that only show up over time.",
}

PERF_TUNING_SYSTEM_PROMPT = """You are a performance engineer reviewing load test results. You'll \
be given a summary of a load test (workload model, virtual users, duration, throughput, latency \
percentiles, error rate, status code breakdown). Write concrete, actionable performance tuning \
recommendations grounded ONLY in the numbers given - don't invent details about the system's stack \
that weren't provided. Cover, where the data suggests it's relevant: caching strategy, connection \
pooling/keep-alive, database/query optimization, horizontal autoscaling triggers, CDN/static asset \
offload, and rate-limiting/backpressure. If the results look healthy, say so plainly instead of \
inventing problems. Return concise prose (5-10 short bullet-style lines using '- ' at the start of \
each line), no headers, no markdown fences."""


def _vu_start_offsets(model, n_vus, duration_s):
    """Returns a list of length n_vus: the delay (in seconds) before each virtual user starts
    sending requests, based on the chosen industry-standard workload model."""
    if model == "Constant load":
        return [0.0] * n_vus
    if model == "Ramp-up":
        ramp_window = duration_s * 0.5
        return [i * (ramp_window / max(1, n_vus - 1)) if n_vus > 1 else 0.0 for i in range(n_vus)]
    if model == "Spike":
        baseline_n = max(1, n_vus // 5)
        offsets = [0.0] * baseline_n
        spike_start = duration_s * 0.4
        offsets += [spike_start] * (n_vus - baseline_n)
        return offsets
    if model == "Soak":
        return [0.0] * n_vus
    return [0.0] * n_vus


def _worker(vu_id, url, method, body, start_delay, end_time, think_time_ms, samples, lock):
    if start_delay > 0:
        time.sleep(start_delay)
    session = requests.Session()
    while time.monotonic() < end_time:
        t0 = time.monotonic()
        try:
            if method == "GET":
                resp = session.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
            else:
                resp = session.post(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT},
                                     data=body or None)
            elapsed = time.monotonic() - t0
            sample = {"t": t0, "vu": vu_id, "latency": elapsed, "status": resp.status_code, "error": None}
        except Exception as e:
            elapsed = time.monotonic() - t0
            sample = {"t": t0, "vu": vu_id, "latency": elapsed, "status": None, "error": str(e)}
        with lock:
            samples.append(sample)
        if think_time_ms > 0:
            time.sleep(think_time_ms / 1000.0)


def _resource_monitor(stop_event, samples):
    proc = psutil.Process() if psutil else None
    psutil.cpu_percent(interval=None) if psutil else None
    while not stop_event.is_set():
        if psutil:
            samples.append({
                "t": time.monotonic(),
                "cpu_pct": psutil.cpu_percent(interval=None),
                "proc_cpu_pct": proc.cpu_percent(interval=None) if proc else None,
                "mem_pct": psutil.virtual_memory().percent,
                "proc_mem_mb": (proc.memory_info().rss / (1024 * 1024)) if proc else None,
            })
        time.sleep(1.0)


def run_load_test(url, method, body, model, n_vus, duration_s, think_time_ms):
    start_wall = time.monotonic()
    end_time = start_wall + duration_s
    offsets = _vu_start_offsets(model, n_vus, duration_s)

    samples = []
    lock = threading.Lock()
    resource_samples = []
    stop_event = threading.Event()

    monitor_thread = None
    if psutil:
        monitor_thread = threading.Thread(target=_resource_monitor, args=(stop_event, resource_samples),
                                           daemon=True)
        monitor_thread.start()

    with ThreadPoolExecutor(max_workers=n_vus) as pool:
        futures = [pool.submit(_worker, i, url, method, body, offsets[i], end_time, think_time_ms,
                               samples, lock) for i in range(n_vus)]
        for f in futures:
            f.result()

    stop_event.set()
    if monitor_thread:
        monitor_thread.join(timeout=2)

    t0 = start_wall
    for s in samples:
        s["t_rel"] = round(s["t"] - t0, 2)
    for s in resource_samples:
        s["t_rel"] = round(s["t"] - t0, 2)

    return samples, resource_samples


def summarize(samples, duration_s):
    if not samples:
        return None
    latencies = sorted(s["latency"] for s in samples)
    n = len(latencies)

    def pct(p):
        idx = min(n - 1, int(round(p / 100 * n)))
        return latencies[idx]

    errors = [s for s in samples if s["error"] or (s["status"] and s["status"] >= 400)]
    status_counts = {}
    for s in samples:
        key = str(s["status"]) if s["status"] else "error"
        status_counts[key] = status_counts.get(key, 0) + 1

    return {
        "total_requests": n,
        "rps": round(n / duration_s, 2) if duration_s else 0,
        "error_count": len(errors),
        "error_rate_pct": round(100 * len(errors) / n, 2) if n else 0,
        "latency_min": round(min(latencies), 3),
        "latency_avg": round(sum(latencies) / n, 3),
        "latency_p50": round(pct(50), 3),
        "latency_p90": round(pct(90), 3),
        "latency_p95": round(pct(95), 3),
        "latency_p99": round(pct(99), 3),
        "latency_max": round(max(latencies), 3),
        "status_counts": status_counts,
    }


LOCUSTFILE_TEMPLATE = '''"""Auto-generated by Scout's Performance Testing module - safe to edit and
re-run yourself with `locust -f this_file.py --host {host}` for the full Locust web UI."""
from locust import HttpUser, task, constant, LoadTestShape

METHOD = {method!r}
PATH = {path!r}
BODY = {body!r}
MODEL = {model!r}
TARGET_VUS = {n_vus}
DURATION = {duration_s}


class ScoutUser(HttpUser):
    wait_time = constant({think_time_s})

    @task
    def scout_task(self):
        if METHOD == "GET":
            self.client.get(PATH, name=PATH)
        else:
            self.client.post(PATH, data=BODY, name=PATH)


class ScoutShape(LoadTestShape):
    """Maps Scout's 4 industry-standard workload models onto Locust's own load-shape API."""

    def tick(self):
        run_time = self.get_run_time()
        if run_time > DURATION:
            return None
        if MODEL == "Ramp-up":
            ramp_window = DURATION * 0.5
            if run_time < ramp_window and ramp_window > 0:
                current = max(1, int(TARGET_VUS * (run_time / ramp_window)))
            else:
                current = TARGET_VUS
            return (current, max(1, TARGET_VUS))
        if MODEL == "Spike":
            baseline = max(1, TARGET_VUS // 5)
            spike_start, spike_end = DURATION * 0.4, DURATION * 0.7
            if spike_start <= run_time < spike_end:
                return (TARGET_VUS, max(1, TARGET_VUS))
            return (baseline, max(1, baseline))
        # Constant load and Soak both just hold the full/target user count for the whole run.
        return (TARGET_VUS, max(1, TARGET_VUS))
'''


def generate_locustfile(url, method, body, model, n_vus, duration_s, think_time_ms):
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return LOCUSTFILE_TEMPLATE.format(
        host=host, method=method, path=path, body=body or "", model=model,
        n_vus=n_vus, duration_s=duration_s, think_time_s=round(think_time_ms / 1000.0, 3),
    )


def run_locust_test(url, method, body, model, n_vus, duration_s, think_time_ms):
    """Writes the generated locustfile to a temp dir, runs the real `locust` CLI headlessly via
    `python -m locust` (using this same interpreter/environment, so it works regardless of PATH),
    and parses its own CSV stats output. Returns (summary, history_df, failures_df, locustfile_text,
    error) - error is None on success, or a human-readable message (with stderr) on failure."""
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    locustfile_text = generate_locustfile(url, method, body, model, n_vus, duration_s, think_time_ms)

    resource_samples = []
    stop_event = threading.Event()
    monitor_thread = None
    if psutil:
        monitor_thread = threading.Thread(target=_resource_monitor, args=(stop_event, resource_samples),
                                           daemon=True)
        monitor_thread.start()
    start_wall = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="scout_locust_") as tmpdir:
        locustfile_path = f"{tmpdir}/locustfile.py"
        csv_prefix = f"{tmpdir}/scout_run"
        with open(locustfile_path, "w") as f:
            f.write(locustfile_text)

        cmd = [sys.executable, "-m", "locust", "-f", locustfile_path, "--headless",
               "-t", f"{duration_s}s", "--host", host, "--csv", csv_prefix,
               "--only-summary", "--loglevel", "ERROR"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=duration_s + 30)
        except FileNotFoundError:
            stop_event.set()
            return None, None, None, locustfile_text, (
                "The `locust` package isn't installed. Run: pip install locust")
        except subprocess.TimeoutExpired:
            stop_event.set()
            return None, None, None, locustfile_text, "Locust run timed out and was killed."
        finally:
            stop_event.set()
            if monitor_thread:
                monitor_thread.join(timeout=2)

        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
            return None, None, None, locustfile_text, (
                f"Locust exited with an error (code {proc.returncode}). "
                f"If `locust` isn't installed, run: pip install locust\n\n{tail}"
            )

        try:
            stats_df = pd.read_csv(f"{csv_prefix}_stats.csv")
        except FileNotFoundError:
            return None, None, None, locustfile_text, "Locust ran but produced no stats output."

        agg = stats_df[stats_df["Name"] == "Aggregated"]
        if agg.empty:
            agg = stats_df.iloc[[-1]]
        row = agg.iloc[0]
        summary = {
            "total_requests": int(row["Request Count"]),
            "rps": round(float(row["Requests/s"]), 2),
            "error_count": int(row["Failure Count"]),
            "error_rate_pct": round(100 * row["Failure Count"] / row["Request Count"], 2)
                              if row["Request Count"] else 0,
            "latency_min": round(float(row["Min Response Time"]) / 1000.0, 3),
            "latency_avg": round(float(row["Average Response Time"]) / 1000.0, 3),
            "latency_p50": round(float(row["50%"]) / 1000.0, 3),
            "latency_p90": round(float(row["90%"]) / 1000.0, 3),
            "latency_p95": round(float(row["95%"]) / 1000.0, 3),
            "latency_p99": round(float(row["99%"]) / 1000.0, 3),
            "latency_max": round(float(row["Max Response Time"]) / 1000.0, 3),
            "status_counts": {},
        }

        history_df = None
        try:
            hist = pd.read_csv(f"{csv_prefix}_stats_history.csv")
            hist = hist[hist["Name"] == "Aggregated"].copy()
            hist["t_rel"] = hist["Timestamp"] - hist["Timestamp"].min()
            history_df = hist
        except Exception:
            pass

        failures_df = None
        try:
            fdf = pd.read_csv(f"{csv_prefix}_failures.csv")
            if not fdf.empty:
                failures_df = fdf
        except Exception:
            pass

    for s in resource_samples:
        s["t_rel"] = round(s["t"] - start_wall, 2)

    return summary, history_df, failures_df, locustfile_text, None


def _run_perf_test_job(job, engine, target, method, body, model, n_vus, duration_s, think_time_ms,
                        auth_email):
    """Background-thread worker for the Run load test button (see bg_jobs.py) - a Locust run can
    take up to MAX_DURATION_S + a startup/parse margin (well over a minute at the slider's upper
    end), so this absolutely must survive the user switching to another tab while it runs rather
    than being silently killed by Streamlit tearing down the in-progress script run."""
    job["note"] = f"Running a {duration_s}s {model.lower()} test with {n_vus} virtual user(s)..."
    if engine == "Locust (industry-standard)":
        summary, history_df, failures_df, locustfile_text, error = run_locust_test(
            target, method, body, model, n_vus, duration_s, think_time_ms)
        if error:
            job["messages"].append(("error", error))
            job["result"] = {"engine": "locust", "summary": None}
        else:
            auth.log_usage(auth_email, "perf_test_run", target)
            auth.log_event(auth_email, "perf_test_run", target,
                            f"Locust, {model}, {n_vus} VUs, {duration_s}s")
            job["result"] = {
                "engine": "locust", "summary": summary, "samples": None, "resource_samples": None,
                "locust_history": history_df, "locust_failures": failures_df,
                "locustfile_text": locustfile_text,
                "run_meta": {"url": target, "model": model, "vus": n_vus, "duration": duration_s},
            }
    else:
        samples, resource_samples = run_load_test(target, method, body, model, n_vus, duration_s,
                                                    think_time_ms)
        summary = summarize(samples, duration_s)
        auth.log_usage(auth_email, "perf_test_run", target)
        auth.log_event(auth_email, "perf_test_run", target, f"{model}, {n_vus} VUs, {duration_s}s")
        job["result"] = {
            "engine": "builtin", "summary": summary, "samples": samples,
            "resource_samples": resource_samples, "locust_history": None, "locust_failures": None,
            "locustfile_text": None,
            "run_meta": {"url": target, "model": model, "vus": n_vus, "duration": duration_s},
        }
    job["progress"] = 1.0
    job["note"] = "Done."


def render_perf_page():
    st.markdown('<div class="tcs-section tcs-page-title">⚡ Performance Testing</div>', unsafe_allow_html=True)

    # The load test runs on a background thread (see bg_jobs.py) so it survives the user switching
    # to another tab mid-run instead of being silently abandoned - a Locust run especially can take
    # well over a minute at the slider's upper end.
    _perf_job = bg_jobs.get("perf_job")
    if _perf_job and _perf_job["status"] == "running":
        st.info("Load test is running in the background - you can safely switch to other tabs; "
                "it'll keep going and the results will be waiting here when you come back.")
        st.progress(_perf_job.get("progress", 0.0), text=_perf_job.get("note", "Working..."))
        bg_jobs.poll_and_rerun()
        return
    elif _perf_job and _perf_job["status"] in ("done", "error"):
        _perf_result, _perf_messages, _perf_err = bg_jobs.finish("perf_job")
        if _perf_err:
            st.error(f"Load test failed unexpectedly: {_perf_err}")
        elif _perf_result:
            st.session_state["perf_engine"] = _perf_result.get("engine")
            st.session_state["perf_summary"] = _perf_result.get("summary")
            st.session_state["perf_samples"] = _perf_result.get("samples")
            st.session_state["perf_resource_samples"] = _perf_result.get("resource_samples")
            st.session_state["perf_locust_history"] = _perf_result.get("locust_history")
            st.session_state["perf_locust_failures"] = _perf_result.get("locust_failures")
            st.session_state["perf_locustfile_text"] = _perf_result.get("locustfile_text")
            st.session_state["perf_run_meta"] = _perf_result.get("run_meta")
        bg_jobs.replay_messages(_perf_messages)

    st.caption(f"Load-test a URL with either Scout's built-in generator (up to {MAX_VUS} virtual "
               f"users for up to {MAX_DURATION_S}s) or the real Locust CLI, using industry-standard "
               "workload models. This runs real requests against the target, so only test URLs "
               "you're authorized to load-test.")
    if psutil is None:
        st.warning("The `psutil` package isn't installed, so CPU/memory graphs won't be available "
                   "this run. Install it with `pip install psutil` to enable them.")

    persist_widget("perf_engine_choice", ENGINES[0])
    engine = st.selectbox("Engine", ENGINES, key="perf_engine_choice")
    save_widget("perf_engine_choice")
    st.caption(ENGINE_HELP[engine])

    c1, c2 = st.columns(2)
    with c1:
        persist_widget("perf_url", "")
        url = st.text_input("Target URL", placeholder="https://your-site.example.com", key="perf_url")
        save_widget("perf_url")
        persist_widget("perf_method", "GET")
        method = st.selectbox("HTTP method", ["GET", "POST"], key="perf_method")
        save_widget("perf_method")
        body = None
        if method == "POST":
            persist_widget("perf_body", "")
            body = st.text_area("POST body (raw text/JSON)", height=80, key="perf_body")
            save_widget("perf_body")
        persist_widget("perf_consent", False)
        consent = st.checkbox("I own this website, or I have written authorization to load-test it.",
                               key="perf_consent")
        save_widget("perf_consent")
    with c2:
        persist_widget("perf_model", WORKLOAD_MODELS[0])
        model = st.selectbox("Workload model", WORKLOAD_MODELS, key="perf_model")
        save_widget("perf_model")
        st.caption(WORKLOAD_HELP[model])
        persist_widget("perf_n_vus", min(10, MAX_VUS))
        n_vus = st.slider("Virtual users", 1, MAX_VUS, min(10, MAX_VUS), key="perf_n_vus")
        save_widget("perf_n_vus")
        persist_widget("perf_duration_s", 20)
        duration_s = st.slider("Duration (seconds)", 5, MAX_DURATION_S, 20, key="perf_duration_s")
        save_widget("perf_duration_s")
        persist_widget("perf_think_time_ms", 200)
        think_time_ms = st.slider("Think time between requests per user (ms)", 0, 3000, 200,
                                   key="perf_think_time_ms")
        save_widget("perf_think_time_ms")

    ready = bool(url.strip()) and consent
    if st.button("\U0001F680 Run load test", type="primary", disabled=not ready):
        target = url.strip()
        if not target.lower().startswith(("http://", "https://")):
            target = "https://" + target
        bg_jobs.start("perf_job", _run_perf_test_job, engine, target, method, body, model, n_vus,
                      duration_s, think_time_ms, st.session_state["auth_email"])
        st.rerun()
    elif not ready:
        st.caption("Add a target URL and check the authorization box to enable this.")

    summary = st.session_state.get("perf_summary")
    if not summary:
        return

    is_locust = st.session_state.get("perf_engine") == "locust"

    st.divider()
    meta = st.session_state.get("perf_run_meta", {})
    engine_label = "Locust" if is_locust else "Built-in"
    st.markdown(f"**Results ({engine_label}): {meta.get('model', '')} · {meta.get('vus', '')} VUs · "
                f"{meta.get('duration', '')}s · `{meta.get('url', '')}`**")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total requests", summary["total_requests"])
    m2.metric("Throughput (RPS)", summary["rps"])
    m3.metric("Error rate", f"{summary['error_rate_pct']}%")
    m4.metric("p95 latency", f"{summary['latency_p95']}s")

    df_lat = pd.DataFrame([
        {"Percentile": "min", "Latency (s)": summary["latency_min"]},
        {"Percentile": "avg", "Latency (s)": summary["latency_avg"]},
        {"Percentile": "p50", "Latency (s)": summary["latency_p50"]},
        {"Percentile": "p90", "Latency (s)": summary["latency_p90"]},
        {"Percentile": "p95", "Latency (s)": summary["latency_p95"]},
        {"Percentile": "p99", "Latency (s)": summary["latency_p99"]},
        {"Percentile": "max", "Latency (s)": summary["latency_max"]},
    ])
    ui_theme.render_slim_bar_chart(df_lat.set_index("Percentile"), color="#4F46E5")

    if is_locust:
        history_df = st.session_state.get("perf_locust_history")
        if history_df is not None and not history_df.empty:
            st.markdown("**Throughput & failures over time (Locust)**")
            cols = [c for c in ["Requests/s", "Failures/s"] if c in history_df.columns]
            if cols:
                st.line_chart(history_df.set_index("t_rel")[cols])
            if "User Count" in history_df.columns:
                st.markdown("**Active users over time**")
                st.line_chart(history_df.set_index("t_rel")[["User Count"]])

        failures_df = st.session_state.get("perf_locust_failures")
        if failures_df is not None and not failures_df.empty:
            st.markdown("**Failures**")
            st.dataframe(failures_df, use_container_width=True)
        else:
            st.caption("No failures reported by Locust for this run.")

        locustfile_text = st.session_state.get("perf_locustfile_text")
        if locustfile_text:
            st.download_button("\U0001F4E5 Download generated locustfile.py", locustfile_text,
                                file_name="locustfile.py", mime="text/x-python",
                                help="Run it yourself with `locust -f locustfile.py --host <url>` "
                                     "to get the full Locust web UI.")
    else:
        samples = st.session_state.get("perf_samples") or []
        if samples:
            df_samples = pd.DataFrame(samples)
            st.markdown("**Latency over time**")
            st.line_chart(df_samples.set_index("t_rel")[["latency"]])

            df_samples["t_bucket"] = df_samples["t_rel"].astype(int)
            rps_over_time = df_samples.groupby("t_bucket").size().rename("Requests/sec")
            st.markdown("**Throughput over time**")
            st.line_chart(rps_over_time)

        st.markdown("**Status code breakdown**")
        df_status = pd.DataFrame(list(summary["status_counts"].items()), columns=["Status", "Count"])
        ui_theme.render_slim_bar_chart(df_status.set_index("Status"), color="#06B6D4")

    resource_samples = st.session_state.get("perf_resource_samples") or []
    if resource_samples:
        st.markdown("**Load generator resource usage (this machine, not the target server)**")
        df_res = pd.DataFrame(resource_samples).set_index("t_rel")
        rc1, rc2 = st.columns(2)
        with rc1:
            st.caption("CPU %")
            st.line_chart(df_res[["cpu_pct", "proc_cpu_pct"]])
        with rc2:
            st.caption("Memory")
            st.line_chart(df_res[["mem_pct"]])
        st.caption("These graphs show resource usage on the machine generating the load, not the "
                   "target server's own CPU/memory - Scout has no access to the target's "
                   "infrastructure. For server-side metrics, wire the target's APM/monitoring "
                   "(e.g. CloudWatch, Datadog, Prometheus) into your own dashboards alongside this run.")

    provider = st.session_state.get("byok_provider", "Anthropic (Claude)")
    api_key = st.session_state.get("byok_api_key", "")
    model_name = st.session_state.get("byok_model", "")
    if st.button("\U0001F9E0 Get performance tuning suggestions", disabled=not api_key):
        prompt = (f"Workload model: {meta.get('model')}\nVirtual users: {meta.get('vus')}\n"
                  f"Duration: {meta.get('duration')}s\nThroughput: {summary['rps']} req/s\n"
                  f"Error rate: {summary['error_rate_pct']}%\n"
                  f"Latency - min {summary['latency_min']}s, avg {summary['latency_avg']}s, "
                  f"p50 {summary['latency_p50']}s, p90 {summary['latency_p90']}s, "
                  f"p95 {summary['latency_p95']}s, p99 {summary['latency_p99']}s, "
                  f"max {summary['latency_max']}s\n"
                  f"Status codes: {summary['status_counts']}")
        with st.spinner("Analyzing results..."):
            try:
                suggestions = call_model_text(provider, api_key, model_name, PERF_TUNING_SYSTEM_PROMPT,
                                               [{"type": "text", "text": prompt}])
                st.session_state["perf_tuning_suggestions"] = suggestions
            except Exception as e:
                st.error(f"Could not generate suggestions: {e}")

    if st.session_state.get("perf_tuning_suggestions"):
        st.markdown("**Tuning suggestions**")
        st.info(st.session_state["perf_tuning_suggestions"])

    report_lines = [f"Scout Performance Test Report - {meta.get('url', '')}",
                     f"Model: {meta.get('model')}, VUs: {meta.get('vus')}, Duration: {meta.get('duration')}s",
                     "", f"Total requests: {summary['total_requests']}", f"Throughput: {summary['rps']} req/s",
                     f"Error rate: {summary['error_rate_pct']}%",
                     f"Latency (s) - min {summary['latency_min']}, avg {summary['latency_avg']}, "
                     f"p50 {summary['latency_p50']}, p90 {summary['latency_p90']}, "
                     f"p95 {summary['latency_p95']}, p99 {summary['latency_p99']}, max {summary['latency_max']}",
                     f"Status codes: {summary['status_counts']}"]
    if st.session_state.get("perf_tuning_suggestions"):
        report_lines += ["", "Tuning suggestions:", st.session_state["perf_tuning_suggestions"]]
    st.download_button("\U0001F4E5 Download report (.txt)", "\n".join(report_lines),
                        file_name="Scout_PerformanceReport.txt", mime="text/plain")
