"""Automation Testing module for Scout, with two sub-modules under one page (tabs):

- Web Application: a 3-stage pipeline (Feasibility Check -> Generate Script -> Execute & Report)
  built in web_automation.py - see that module's docstring for the full design. Replaced the old
  single-tab manual step-builder in v5.9.7.
- Mobile Applications: real-device automation via a device cloud (BrowserStack App Automate or
  LambdaTest App Automation), driven through the standard Appium WebDriver protocol. Upload or
  reference your .apk/.ipa, pick a device, build a step recipe (tap/fill/wait/assert text/
  screenshot), and run it on a real remote device. Requires the `Appium-Python-Client` package.

Both sub-modules fail gracefully with setup instructions if their package/binary isn't installed,
rather than crashing the page. Split out of app.py; imported and called from app.py's nav router."""
import io
import json
import time
import zipfile

import requests
import streamlit as st

import auth
import bg_jobs
import web_automation
import sap_automation
from widget_persist import persist_widget, save_widget
from ai_client import call_model_text, extract_json_object

try:
    from appium import webdriver as appium_webdriver
    from appium.options.common import AppiumOptions
    from appium.webdriver.common.appiumby import AppiumBy
    APPIUM_IMPORT_ERROR = None
except ImportError as e:
    appium_webdriver = None
    AppiumOptions = None
    AppiumBy = None
    APPIUM_IMPORT_ERROR = str(e)


# =====================================================================================
# Mobile Applications sub-module: real-device automation via a device cloud (BrowserStack App
# Automate or LambdaTest App Automation), driven through the standard Appium WebDriver protocol
# rather than a heavier vendor SDK - so it's the same lightweight step-recipe idea as the Web
# Application tab, just executed against a real remote device instead of local headless Chromium.
# =====================================================================================
MOBILE_PROVIDERS = ["BrowserStack", "LambdaTest"]
MOBILE_UPLOAD_URL = {
    "BrowserStack": "https://api-cloud.browserstack.com/app-automate/upload",
    "LambdaTest": "https://manual-api.lambdatest.com/app/upload/realDevice",
}
MOBILE_PLAN_CHECK_URL = {
    "BrowserStack": "https://api-cloud.browserstack.com/app-automate/plan.json",
    "LambdaTest": "https://api.lambdatest.com/automation/api/v1/user",
}
MOBILE_HUB_HOST = {
    "BrowserStack": "hub-cloud.browserstack.com/wd/hub",
    "LambdaTest": "mobile-hub.lambdatest.com/wd/hub",
}

MOBILE_STEP_TYPES = ["tap", "fill", "wait_for_text", "assert_text_visible", "wait", "screenshot"]
MOBILE_STEP_HELP = {
    "tap": "Tap the first element matching an accessibility ID, or (if left blank) the first "
           "element containing the given visible text.",
    "fill": "Type a value into the element matching the given accessibility ID.",
    "wait_for_text": "Wait until the given text appears anywhere on screen (up to 15s).",
    "assert_text_visible": "Fail this step if the given text is NOT visible on screen.",
    "wait": "Pause for a fixed number of milliseconds (value = ms).",
    "screenshot": "Capture a screenshot at this point, labeled with the value you give it.",
}
MOBILE_STEP_TIMEOUT_S = 15

MOBILE_STEP_SYSTEM_PROMPT = """You convert a manual QA test case (title, steps, expected result) \
into a mobile app automation recipe for a simple Appium-based step runner. The runner supports \
exactly these step types: tap (target=accessibility id OR leave blank and put visible text in \
value), fill (target=accessibility id, value=text to type), wait_for_text (value=text), \
assert_text_visible (value=text), wait (value=milliseconds as a string), screenshot (value=a short \
label). Only ever use these 6 step types.

Return ONLY a valid JSON array (no markdown fences, no prose) of step objects, each with exactly \
these keys: "type" (one of the 6 above), "target" (accessibility id or empty string), "value" \
(text/ms/label or empty string). Keep it to a reasonable number of steps (roughly 3-10). If the \
test case doesn't give you enough concrete detail (real accessibility IDs, exact visible text) to \
automate reliably, still produce your best-effort steps using whatever labels/text are mentioned."""


def _ensure_mobile_steps():
    if "mobile_automation_steps" not in st.session_state:
        st.session_state["mobile_automation_steps"] = []


def test_mobile_connection(cfg):
    """Confirms the device-cloud username/access key are valid. Returns (ok, message)."""
    provider = cfg.get("provider", "BrowserStack")
    try:
        resp = requests.get(MOBILE_PLAN_CHECK_URL[provider],
                             auth=(cfg.get("username", ""), cfg.get("access_key", "")), timeout=20)
        if resp.status_code != 200:
            return False, f"Connection failed ({resp.status_code}): {resp.text[:300]}"
        return True, f"Connected to {provider}."
    except Exception as e:
        return False, str(e)


def upload_mobile_app(cfg, file_bytes, file_name):
    """Uploads a .apk/.ipa to the device cloud. Returns (ok, app_id_or_error) - app_id looks like
    'bs://...' (BrowserStack) or 'lt://...' (LambdaTest), used as the `appium:app` capability."""
    provider = cfg.get("provider", "BrowserStack")
    auth_tuple = (cfg.get("username", ""), cfg.get("access_key", ""))
    try:
        if provider == "BrowserStack":
            resp = requests.post(MOBILE_UPLOAD_URL[provider], auth=auth_tuple,
                                  files={"file": (file_name, file_bytes)}, timeout=180)
            if resp.status_code not in (200, 201):
                return False, f"({resp.status_code}) {resp.text[:300]}"
            return True, resp.json().get("app_url", "")
        else:
            resp = requests.post(MOBILE_UPLOAD_URL[provider], auth=auth_tuple,
                                  files={"appFile": (file_name, file_bytes)},
                                  data={"name": file_name}, timeout=180)
            if resp.status_code not in (200, 201):
                return False, f"({resp.status_code}) {resp.text[:300]}"
            data = resp.json()
            return True, (data.get("app_url") or data.get("appId") or "")
    except Exception as e:
        return False, str(e)


def _build_mobile_options(cfg, app_id, platform_name, device_name, platform_version, build_name):
    provider = cfg.get("provider", "BrowserStack")
    options = AppiumOptions()
    options.set_capability("platformName", platform_name)
    options.set_capability("appium:deviceName", device_name)
    options.set_capability("appium:platformVersion", platform_version)
    options.set_capability("appium:app", app_id)
    options.set_capability("appium:automationName", "UiAutomator2" if platform_name == "Android" else "XCUITest")
    if provider == "BrowserStack":
        options.set_capability("bstack:options", {
            "userName": cfg.get("username", ""), "accessKey": cfg.get("access_key", ""),
            "projectName": "Scout Mobile Automation", "buildName": build_name,
        })
    else:
        options.set_capability("lt:options", {
            "username": cfg.get("username", ""), "accessKey": cfg.get("access_key", ""),
            "isRealMobile": True, "project": "Scout Mobile Automation", "build": build_name,
        })
    return options


def _mobile_hub_url(cfg):
    provider = cfg.get("provider", "BrowserStack")
    username = cfg.get("username", "")
    access_key = cfg.get("access_key", "")
    return f"https://{username}:{access_key}@{MOBILE_HUB_HOST[provider]}"


def _run_mobile_recipe(cfg, app_id, platform_name, device_name, platform_version, steps):
    """Runs the step recipe against a real remote device via Appium's WebDriver protocol. Returns
    (step_results, screenshots, error) - error is None on success, or a short message if the
    session itself couldn't be started (bad credentials/device/app id)."""
    options = _build_mobile_options(cfg, app_id, platform_name, device_name, platform_version,
                                     "Scout Automation Run")
    try:
        driver = appium_webdriver.Remote(_mobile_hub_url(cfg), options=options)
    except Exception as e:
        return [], {}, str(e)

    step_results = []
    screenshots = {}
    try:
        for i, step in enumerate(steps, start=1):
            t0 = time.monotonic()
            s_type = step.get("type", "")
            target = (step.get("target") or "").strip()
            value = (step.get("value") or "").strip()
            detail = ""
            status = "Pass"
            try:
                if s_type == "tap":
                    if target:
                        driver.find_element(AppiumBy.ACCESSIBILITY_ID, target).click()
                    else:
                        driver.find_element(AppiumBy.XPATH, f"//*[contains(@text,'{value}') or "
                                                             f"contains(@label,'{value}') or "
                                                             f"contains(@name,'{value}')]").click()
                elif s_type == "fill":
                    driver.find_element(AppiumBy.ACCESSIBILITY_ID, target).send_keys(value)
                elif s_type == "wait_for_text":
                    deadline = time.monotonic() + MOBILE_STEP_TIMEOUT_S
                    found = False
                    while time.monotonic() < deadline:
                        if value in (driver.page_source or ""):
                            found = True
                            break
                        time.sleep(0.5)
                    if not found:
                        raise TimeoutError(f"Text '{value}' did not appear within "
                                           f"{MOBILE_STEP_TIMEOUT_S}s.")
                elif s_type == "assert_text_visible":
                    if value not in (driver.page_source or ""):
                        raise AssertionError(f"Text '{value}' was not visible on screen.")
                elif s_type == "wait":
                    time.sleep((float(value) if value else 1000) / 1000.0)
                elif s_type == "screenshot":
                    label = value or f"step_{i}"
                    screenshots[label] = driver.get_screenshot_as_png()
                    detail = f"Captured as '{label}'"
                else:
                    status = "Fail"
                    detail = f"Unknown step type: {s_type}"
            except Exception as e:
                status = "Fail"
                detail = str(e)
            elapsed = time.monotonic() - t0
            step_results.append({"step": i, "type": s_type, "target": target or value,
                                  "status": status, "detail": detail, "elapsed": round(elapsed, 2)})
        try:
            screenshots["final"] = driver.get_screenshot_as_png()
        except Exception:
            pass
    finally:
        try:
            driver.quit()
        except Exception:
            pass
    return step_results, screenshots, None


def _render_mobile_setup_notice():
    st.error("Appium isn't ready to run mobile automation yet.")
    st.markdown(
        "The `Appium-Python-Client` package isn't installed. From a terminal in this project's "
        "folder, run:\n\n"
        "```\npip install Appium-Python-Client\n```\n\n"
        "No local Appium server or emulator needed - Scout talks directly to your BrowserStack or "
        "LambdaTest device cloud over the network."
    )


def _run_mobile_automation_job(job, cfg, app_id, platform_name, device_name, platform_version, steps,
                                auth_email):
    """Background-thread worker for the Run mobile automation button (see bg_jobs.py) - real
    device provisioning on a device cloud can take a while, so this must survive the user
    switching tabs mid-run."""
    job["note"] = f"Launching a real {platform_name} device on {cfg.get('provider')} and running the recipe..."
    results, screenshots, error = _run_mobile_recipe(cfg, app_id, platform_name, device_name,
                                                       platform_version, steps)
    if error:
        job["messages"].append(("error", f"Could not start the device session: {error}"))
        job["result"] = {"results": None, "screenshots": None}
    else:
        auth.log_usage(auth_email, "mobile_automation_run", cfg.get("provider", ""))
        auth.log_event(auth_email, "mobile_automation_run", cfg.get("provider", ""),
                        f"{platform_name} {device_name}")
        job["result"] = {"results": results, "screenshots": screenshots}
    job["progress"] = 1.0
    job["note"] = "Done."


def _render_mobile_automation_tab():
    st.caption("Real-device automation via BrowserStack App Automate or LambdaTest App Automation - "
               "upload or reference your app, pick a device, build a step recipe, and run it on a "
               "real remote device over the standard Appium protocol.")

    if appium_webdriver is None:
        _render_mobile_setup_notice()
        return

    # Runs on a background thread (see bg_jobs.py) so real-device provisioning + the recipe survive
    # the user switching to another tab mid-run instead of being silently abandoned.
    _mobile_job = bg_jobs.get("automation_mobile_job")
    if _mobile_job and _mobile_job["status"] == "running":
        st.info("Mobile automation run is in progress in the background - you can safely switch to "
                "other tabs; it'll keep going and the results will be waiting here when you come back.")
        st.progress(_mobile_job.get("progress", 0.0), text=_mobile_job.get("note", "Working..."))
        bg_jobs.poll_and_rerun()
        return
    elif _mobile_job and _mobile_job["status"] in ("done", "error"):
        _mobile_result, _mobile_messages, _mobile_err = bg_jobs.finish("automation_mobile_job")
        if _mobile_err:
            st.error(f"Mobile automation run failed unexpectedly: {_mobile_err}")
        elif _mobile_result:
            st.session_state["mobile_automation_results"] = _mobile_result.get("results")
            st.session_state["mobile_automation_screenshots"] = _mobile_result.get("screenshots")
        bg_jobs.replay_messages(_mobile_messages)

    _ensure_mobile_steps()
    cfg = auth.get_mobile_provider_config()

    with st.expander("\U0001F511 Device cloud connection", expanded=not auth.is_mobile_provider_configured()):
        with st.form("mobile_config_form"):
            provider = st.selectbox("Provider", MOBILE_PROVIDERS,
                                     index=MOBILE_PROVIDERS.index(cfg.get("provider", "BrowserStack"))
                                     if cfg.get("provider") in MOBILE_PROVIDERS else 0)
            username = st.text_input("Username", value=cfg.get("username", ""))
            access_key = st.text_input("Access key", value=cfg.get("access_key", ""), type="password")
            saved = st.form_submit_button("Save connection", type="primary")
            if saved:
                new_cfg = {"provider": provider, "username": username.strip(),
                           "access_key": access_key.strip(), "app_id": cfg.get("app_id", "")}
                auth.save_mobile_provider_config(new_cfg)
                auth.log_event(st.session_state["auth_email"], "mobile_provider_config_saved",
                                st.session_state["auth_email"], provider)
                st.success("Saved.")
                st.rerun()
        if auth.is_mobile_provider_configured():
            if st.button("Test connection", key="mobile_test_conn"):
                ok, msg = test_mobile_connection(cfg)
                (st.success if ok else st.error)(msg)

    if not auth.is_mobile_provider_configured():
        st.info("Enter your BrowserStack or LambdaTest username and access key above to continue.")
        return

    st.markdown("**App under test**")
    ac1, ac2 = st.columns(2)
    with ac1:
        app_file = st.file_uploader("Upload a .apk / .aab / .ipa", type=["apk", "aab", "ipa"],
                                     key="mobile_app_upload")
        if app_file is not None and st.button("Upload to " + cfg.get("provider", "BrowserStack")):
            with st.spinner("Uploading app..."):
                ok, result = upload_mobile_app(cfg, app_file.getvalue(), app_file.name)
            if ok:
                st.session_state["mobile_app_id"] = result
                st.success(f"Uploaded. App ID: `{result}`")
            else:
                st.error(f"Upload failed: {result}")
    with ac2:
        app_id_input = st.text_input(
            "...or paste an existing app ID", value=st.session_state.get("mobile_app_id", ""),
            placeholder="bs://... (BrowserStack) or lt://... (LambdaTest)", key="mobile_app_id_input")
        if app_id_input.strip():
            st.session_state["mobile_app_id"] = app_id_input.strip()

    st.markdown("**Device**")
    dc1, dc2, dc3 = st.columns(3)
    with dc1:
        persist_widget("mobile_platform", "Android")
        platform_name = st.selectbox("Platform", ["Android", "iOS"], key="mobile_platform")
        save_widget("mobile_platform")
    with dc2:
        persist_widget("mobile_device_name", "")
        device_name = st.text_input("Device name", placeholder="e.g. Google Pixel 7 / iPhone 14",
                                     key="mobile_device_name")
        save_widget("mobile_device_name")
    with dc3:
        persist_widget("mobile_os_version", "")
        platform_version = st.text_input("OS version", placeholder="e.g. 13.0", key="mobile_os_version")
        save_widget("mobile_os_version")

    persist_widget("mobile_consent", False)
    consent = st.checkbox("I own this app, or I have written authorization to automate it on a "
                           "real-device cloud.", key="mobile_consent")
    save_widget("mobile_consent")

    with st.expander("\U0001F9E0 Suggest steps from a test case (optional)"):
        rows = st.session_state.get("rows") or []
        options = ["(write my own)"] + [f"{r.get('id', i)} - {r.get('title', '')[:60]}"
                                         for i, r in enumerate(rows)]
        picked = st.selectbox("Pick a previously generated test case", options, key="mobile_pick_case")
        manual_case = st.text_area("...or paste/describe a test case here",
                                    placeholder="Title, steps, and expected result", height=90,
                                    key="mobile_manual_case")
        provider_ai = st.session_state.get("byok_provider", "Anthropic (Claude)")
        api_key = st.session_state.get("byok_api_key", "")
        model_ai = st.session_state.get("byok_model", "")
        if st.button("Suggest automation steps", disabled=not api_key, key="mobile_suggest_steps"):
            if picked != "(write my own)":
                idx = options.index(picked) - 1
                r = rows[idx]
                case_text = (f"Title: {r.get('title', '')}\nSteps: {r.get('steps', '')}\n"
                             f"Expected: {r.get('expected_result', '')}")
            else:
                case_text = manual_case.strip()
            if not case_text:
                st.warning("Pick a test case or describe one first.")
            else:
                with st.spinner("Suggesting steps..."):
                    try:
                        raw = call_model_text(provider_ai, api_key, model_ai, MOBILE_STEP_SYSTEM_PROMPT,
                                               [{"type": "text", "text": case_text}])
                        suggested = extract_json_object(raw)
                        if isinstance(suggested, dict):
                            suggested = suggested.get("steps") or list(suggested.values())
                        for s in suggested:
                            if isinstance(s, dict) and s.get("type") in MOBILE_STEP_TYPES:
                                st.session_state["mobile_automation_steps"].append(
                                    {"type": s["type"], "target": s.get("target", ""),
                                     "value": s.get("value", "")}
                                )
                        st.success(f"Added {len(suggested)} suggested step(s) below - review before running.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"Could not suggest steps: {e}")

    st.markdown("**Step recipe**")
    with st.form("add_mobile_step_form", clear_on_submit=True):
        c1, c2, c3 = st.columns([1, 1, 1.4])
        with c1:
            s_type = st.selectbox("Step type", MOBILE_STEP_TYPES, key="mobile_step_type")
        with c2:
            target = st.text_input("Accessibility ID (if needed)", key="mobile_step_target")
        with c3:
            value = st.text_input("Value / text / ms / label", key="mobile_step_value")
        st.caption(MOBILE_STEP_HELP.get(s_type, ""))
        if st.form_submit_button("+ Add step"):
            st.session_state["mobile_automation_steps"].append(
                {"type": s_type, "target": target, "value": value})
            st.rerun()

    if st.session_state["mobile_automation_steps"]:
        for i, step in enumerate(st.session_state["mobile_automation_steps"]):
            cols = st.columns([0.6, 1.4, 1.6, 1.6, 0.6])
            cols[0].write(f"{i + 1}.")
            cols[1].write(step["type"])
            cols[2].write(step.get("target", ""))
            cols[3].write(step.get("value", ""))
            if cols[4].button("✕", key=f"del_mobile_step_{i}"):
                st.session_state["mobile_automation_steps"].pop(i)
                st.rerun()
        if st.button("Clear all steps", key="mobile_clear_steps"):
            st.session_state["mobile_automation_steps"] = []
            st.rerun()
    else:
        st.caption("No steps yet - add at least one above (or suggest some from a test case).")

    app_id = st.session_state.get("mobile_app_id", "")
    ready = (bool(app_id) and bool(device_name.strip()) and bool(platform_version.strip())
             and consent and bool(st.session_state["mobile_automation_steps"]))
    if st.button("▶️ Run mobile automation", type="primary", disabled=not ready, key="mobile_run"):
        bg_jobs.start("automation_mobile_job", _run_mobile_automation_job, cfg, app_id, platform_name,
                      device_name.strip(), platform_version.strip(),
                      list(st.session_state["mobile_automation_steps"]), st.session_state["auth_email"])
        st.rerun()
    elif not ready:
        st.caption("Add/select an app, device name, OS version, check the authorization box, and "
                   "add at least one step to enable this.")

    results = st.session_state.get("mobile_automation_results")
    screenshots = st.session_state.get("mobile_automation_screenshots") or {}
    if not results:
        return

    st.divider()
    passed = sum(1 for r in results if r["status"] == "Pass")
    st.markdown(f"**Run result: {passed}/{len(results)} steps passed**")
    st.dataframe(
        [{"#": r["step"], "Type": r["type"], "Target/Value": r["target"], "Status": r["status"],
          "Time (s)": r["elapsed"], "Detail": r["detail"]} for r in results],
        width="stretch", hide_index=True,
    )

    if "final" in screenshots:
        st.image(screenshots["final"], caption="Final device screen", width="stretch")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("report.json", json.dumps(results, indent=2))
        for label, png in screenshots.items():
            zf.writestr(f"screenshots/{label}.png", png)
    st.download_button("\U0001F4E5 Download report + screenshots (.zip)", buf.getvalue(),
                        file_name="Scout_MobileAutomationRun.zip", mime="application/zip",
                        key="mobile_download_zip")


def render_automation_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F916 Automation Testing</div>', unsafe_allow_html=True)
    st.caption("Automate real user flows - drive a headless browser for web apps, a real-device "
               "cloud for mobile apps, or SAP GUI for Windows transactions via a local runner.")
    tab_web, tab_mobile, tab_sap = st.tabs(["\U0001F310 Web Application", "\U0001F4F1 Mobile Applications",
                                             "\U0001F5A5️ SAP GUI"])
    with tab_web:
        web_automation.render_web_automation_tab()
    with tab_mobile:
        _render_mobile_automation_tab()
    with tab_sap:
        sap_automation.render_sap_automation_tab()
