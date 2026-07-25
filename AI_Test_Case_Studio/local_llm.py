"""Local LLM (Ollama) support for Scout's BYOK/AI Provider setting.

Why this exists: every other BYOK provider (Anthropic/OpenAI/Gemini/a custom endpoint) sends
whatever Scout builds as the prompt - which, for Generate Testcase/Mind Map/requirement extraction,
includes the full text (and images) of every uploaded source document - out over the internet to
that provider. For teams where that document content is itself sensitive, the only way to avoid
that exposure entirely is to run the model somewhere that never leaves infrastructure you control.
Ollama (ollama.com) is the most common way to do that: a small local server that runs open models
(Llama, Mistral, Gemma, Qwen, etc.) and exposes both its own API and an OpenAI-compatible one on
http://localhost:11434 by default.

Two important things this module is deliberately upfront about, both in code comments and in the
UI text it renders:

1. "Local" means "wherever the Scout Python process itself is running" - NOT the browser/laptop of
   whoever is looking at the page. If Scout is centrally hosted (e.g. the AWS App Runner deployment
   in DEPLOY_AWS.md), the code below runs its checks and any install/pull actions against that
   shared server, not the end user's own machine - there is no way for server-side Python code to
   reach out and install anything on a visitor's browser/laptop, full stop. For this feature to
   keep data off the public internet in a centrally-hosted deployment, Ollama needs to run on a
   separate machine your team controls, with its address entered as the Base URL here - not
   auto-installed by clicking a button in the browser. The UI below says this plainly rather than
   pretending otherwise.
2. Nothing here ever installs or downloads anything without an explicit, informed click - see
   render_ollama_setup()'s consent checkboxes, and every action is written to the audit log via
   auth.log_event() the same way password changes and admin actions already are.

Two categories of "make it ready" action, with very different reliability:
- Pulling a MODEL (once the Ollama server is already running) is fully automatable and safe: it's
  just a POST to the server's own /api/pull endpoint, no OS permissions needed, streamed progress,
  reused via the existing bg_jobs.py background-job pattern (web_automation.py's Environment Check
  tab pioneered this pattern in Scout - fixing a missing Playwright browser works the same way).
- Installing the OLLAMA SERVER ITSELF (if nothing is listening on the configured address at all) is
  only ever best-effort: it needs OS-level package managers (Homebrew/winget/apt) or a signed
  installer, some of which need the user's own admin/sudo approval that Python cannot supply or
  bypass. This module attempts the common, permission-safe cases and otherwise hands back a direct
  link + exact command, never silently failing or pretending success.
"""
import platform
import re
import subprocess

import requests
import streamlit as st

import auth
import bg_jobs

OLLAMA_DEFAULT_BASE_URL = "http://localhost:11434"

# (model tag, approx RAM needed in GB, one-line description) - RAM estimate is a rule-of-thumb
# (roughly 1 GB of RAM per billion parameters at typical 4-bit quantization, plus headroom) meant
# to warn someone before a multi-GB download fails or thrashes their machine, not an exact figure -
# actual requirement varies by quantization level and is shown as an estimate in the UI, never a
# guarantee.
SUGGESTED_MODELS = [
    ("llama3.2:3b", 4, "Meta Llama 3.2, 3B - smallest/fastest, lowest quality"),
    ("phi3:mini", 4, "Microsoft Phi-3 Mini, 3.8B - small, strong for its size"),
    ("mistral:7b", 8, "Mistral 7B - good general-purpose default"),
    ("llama3.1:8b", 8, "Meta Llama 3.1, 8B - solid general-purpose default"),
    ("qwen2.5:7b", 8, "Qwen 2.5, 7B - strong at structured/JSON output"),
    ("gemma2:9b", 9, "Google Gemma 2, 9B"),
]
DEFAULT_MODEL = SUGGESTED_MODELS[0][0]


def _api_root(base_url):
    """Ollama's own API (used for /api/tags and /api/pull) lives at the bare host:port - if the
    Base URL field has an OpenAI-compat "/v1" suffix (what ai_client.call_model_text actually
    talks to), strip it back off to reach the native endpoints these checks/actions need."""
    root = (base_url or OLLAMA_DEFAULT_BASE_URL).strip().rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return root or OLLAMA_DEFAULT_BASE_URL


def estimate_ram_gb_for_model(model_name):
    """Best-effort parse of a size hint like '8b'/'70b' out of a model tag; falls back to a
    middle-of-the-road guess (8 GB) for tags this can't parse (e.g. a custom/unknown model name)."""
    for tag, ram_gb, _ in SUGGESTED_MODELS:
        if tag == model_name:
            return ram_gb
    match = re.search(r"(\d+(?:\.\d+)?)\s*b\b", (model_name or "").lower())
    if match:
        params_b = float(match.group(1))
        return max(2, round(params_b * 1.1))
    return 8


def system_ram_gb():
    try:
        import psutil
        return round(psutil.virtual_memory().total / (1024 ** 3), 1)
    except Exception:
        return None


def system_disk_free_gb(path="/"):
    try:
        import shutil
        return round(shutil.disk_usage(path).free / (1024 ** 3), 1)
    except Exception:
        return None


def check_ollama_reachable(base_url, timeout=2.5):
    """Deterministic, non-AI check (same spirit as web_automation.py's Playwright Environment
    Check): is anything actually listening at this address, and if so, which models does it
    already have pulled? Fast and synchronous - unlike a Playwright browser launch this is a single
    small HTTP call, so it does not need the bg_jobs background-thread treatment the Playwright
    check (and the pull/install actions further down) do."""
    root = _api_root(base_url)
    try:
        resp = requests.get(f"{root}/api/tags", timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        models = sorted(m.get("name", "") for m in data.get("models", []) if m.get("name"))
        return True, models, ""
    except requests.exceptions.ConnectionError:
        return False, [], "Nothing answered at this address - Ollama does not appear to be running here."
    except requests.exceptions.Timeout:
        return False, [], "The address did not respond in time."
    except Exception as e:
        return False, [], f"Unexpected error: {e}"


def _run_pull_job(job, base_url, model):
    """Background job (via bg_jobs.py) that pulls a model through Ollama's own /api/pull endpoint -
    a plain HTTP call, no subprocess/CLI/OS permissions involved, so this part is fully reliable
    regardless of where Scout is running. Streams progress percentage as it downloads."""
    root = _api_root(base_url)
    job["note"] = f"Requesting {model} from the Ollama server..."
    try:
        with requests.post(f"{root}/api/pull", json={"name": model, "stream": True},
                            timeout=1800, stream=True) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                try:
                    import json as _json
                    evt = _json.loads(line)
                except Exception:
                    continue
                status = evt.get("status", "")
                total = evt.get("total")
                completed = evt.get("completed")
                if total and completed:
                    job["progress"] = min(0.99, completed / total)
                    job["note"] = f"{status} - {completed // (1024*1024)} / {total // (1024*1024)} MB"
                else:
                    job["note"] = status or job["note"]
                if evt.get("error"):
                    job["status"] = "error"
                    job["error"] = evt["error"]
                    job["messages"].append(("error", f"Ollama reported an error pulling {model}: {evt['error']}"))
                    return
        job["progress"] = 1.0
        job["messages"].append(("success", f"{model} is now pulled and ready to use."))
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)
        job["messages"].append(("error", f"Couldn't pull {model}: {e}"))


# Best-effort, permission-safe install attempts per OS. Each is a command that a normal (non-admin)
# user account can typically run to completion; anything needing an interactive sudo/admin password
# prompt is intentionally NOT attempted here (Streamlit's server process cannot supply or bypass
# that prompt) - those cases fall back to a plain instruction + link instead.
_INSTALL_COMMANDS = {
    "Darwin": (["brew", "install", "ollama"],
               "This uses Homebrew (brew). If you don't have Homebrew installed, this will fail - "
               "in that case, download Ollama directly instead."),
    "Linux": (["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"],
              "This runs Ollama's own official install script. It may ask for your sudo password "
              "in the terminal Scout's server is running in - if Scout is running as a background "
              "service with no attached terminal, this step will hang/fail and you'll need to run "
              "it yourself directly on that machine instead."),
}
_MANUAL_INSTALL_LINKS = {
    "Darwin": "https://ollama.com/download/mac",
    "Windows": "https://ollama.com/download/windows",
    "Linux": "https://ollama.com/download/linux",
}


def _run_install_job(job):
    system = platform.system()
    cmd_info = _INSTALL_COMMANDS.get(system)
    if not cmd_info:
        job["status"] = "error"
        job["error"] = f"No automated install path for {system} - use the manual download link instead."
        return
    cmd, _ = cmd_info
    job["note"] = "Running install command..."
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        tail = lambda s: (s or "")[-2000:]
        if result.returncode == 0:
            job["messages"].append(("success", "Install command finished. Re-checking..."))
            job["messages"].append(("info", tail(result.stdout)))
        else:
            job["status"] = "error"
            job["error"] = f"Install command exited with code {result.returncode}."
            job["messages"].append(("error", tail(result.stderr) or tail(result.stdout)))
    except FileNotFoundError:
        job["status"] = "error"
        job["error"] = "Required tool not found on this machine (e.g. Homebrew not installed)."
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)


def render_ollama_setup(base_url, model_name, key_prefix=""):
    """Renders the environment feasibility check + consent-gated install/pull actions, called
    inline from Settings' BYOK tab (and the post-login BYOK gate screen, since both share
    render_byok_fields) the moment "Local LLM (Ollama)" is the selected provider."""
    st.info(
        "**\"Local\" means the machine actually running Scout's server process - not necessarily "
        "the computer you're viewing this page on.** If you're running Scout yourself on your own "
        "laptop (`streamlit run app.py`), that's the same machine, and the checks below apply to "
        "it directly. If Scout is centrally hosted for your team (for example the AWS deployment "
        "in DEPLOY_AWS.md), this checks and installs on that shared server instead - for real "
        "network isolation in that setup, point the Base URL below at a separate machine your team "
        "runs Ollama on, rather than relying on the install button here.",
        icon="ℹ️")

    reachable, pulled_models, err = check_ollama_reachable(base_url)
    ram = system_ram_gb()
    disk = system_disk_free_gb()
    cols = st.columns(3)
    cols[0].metric("Ollama server", "Reachable" if reachable else "Not reachable")
    cols[1].metric("This machine's RAM", f"{ram} GB" if ram else "Unknown")
    cols[2].metric("Free disk space", f"{disk} GB" if disk else "Unknown")

    need_ram = estimate_ram_gb_for_model(model_name)
    if ram and need_ram and ram < need_ram:
        st.warning(f"**{model_name}** needs roughly {need_ram} GB of RAM as a rule of thumb; this "
                   f"machine reports {ram} GB total. It may run very slowly or fail to load - a "
                   f"smaller model (e.g. {SUGGESTED_MODELS[0][0]}) is safer here.")

    if not reachable:
        st.error(f"Couldn't reach Ollama at `{_api_root(base_url)}`. {err}")
        system = platform.system()
        with st.expander("Set up Ollama on this machine", expanded=True):
            link = _MANUAL_INSTALL_LINKS.get(system)
            if link:
                st.markdown(f"**Recommended:** download and run the official installer yourself: [{link}]({link})")
            cmd_info = _INSTALL_COMMANDS.get(system)
            if cmd_info:
                cmd, note = cmd_info
                st.caption(note)
                st.code(" ".join(cmd), language="bash")
                consent_key = f"{key_prefix}ollama_install_consent"
                consented = st.checkbox(
                    "I understand this will run the command above on the machine currently running "
                    "Scout's server process, and I want to proceed.", key=consent_key)
                if st.button("Attempt install now", disabled=not consented, key=f"{key_prefix}ollama_install_btn"):
                    auth.log_event(st.session_state.get("auth_email", ""), "ollama_install_consented",
                                    "local_llm", f"Command: {' '.join(cmd)}")
                    bg_jobs.start("ollama_install", _run_install_job)
                job = bg_jobs.get("ollama_install")
                if job and job["status"] == "running":
                    st.info(job.get("note", "Installing..."))
                    bg_jobs.poll_and_rerun()
                elif job and job["status"] in ("done", "error"):
                    _, messages, error = bg_jobs.finish("ollama_install")
                    bg_jobs.replay_messages(messages)
                    if error:
                        st.error(error)
                    else:
                        st.success("Install finished - reload this page to re-check.")
            else:
                st.caption("No automated install path for this OS from here - use the download link above.")
        return

    st.success(f"Ollama is reachable. {len(pulled_models)} model(s) already pulled."
               + (f" ({', '.join(pulled_models)})" if pulled_models else ""))

    if model_name and model_name not in pulled_models:
        st.warning(f"**{model_name}** is not pulled on this server yet - Scout can't use it until it is.")
        consent_key = f"{key_prefix}ollama_pull_consent"
        consented = st.checkbox(
            f"I want to download {model_name} now (this can be several GB and take a few minutes).",
            key=consent_key)
        if st.button(f"Pull {model_name} now", disabled=not consented, key=f"{key_prefix}ollama_pull_btn"):
            auth.log_event(st.session_state.get("auth_email", ""), "ollama_pull_consented",
                            "local_llm", f"Model: {model_name}")
            bg_jobs.start("ollama_pull", _run_pull_job, base_url, model_name)
        job = bg_jobs.get("ollama_pull")
        if job and job["status"] == "running":
            st.progress(job.get("progress", 0.0), text=job.get("note", "Pulling..."))
            bg_jobs.poll_and_rerun()
        elif job and job["status"] in ("done", "error"):
            _, messages, error = bg_jobs.finish("ollama_pull")
            bg_jobs.replay_messages(messages)
            if error:
                st.error(error)
    elif model_name:
        st.success(f"**{model_name}** is pulled and ready to use.")
