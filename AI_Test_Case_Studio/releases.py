"""Releases module for Scout: version/changelog history, visible to every user. Admins can add
a new entry here for each future build/release - please do this for every new version that ships."""
import streamlit as st

import auth

# Seeded once, the first time this page is opened after a fresh install/DB. Everything before
# v1.1.0 couldn't be cleanly split into separate prior versions, so - per instruction - it's all
# grouped under the first release, 1.1.0.
DEFAULT_RELEASES = [
    {
        "version": "1.1.0",
        "title": "Initial release",
        "notes": (
            "- Core Scout app: BYOK (Anthropic Claude or OpenAI GPT) test case generation from "
            "BRD/FRD/TRD documents, Figma exports, architecture/sequence diagrams, and source code\n"
            "- Knowledge graph generation and requirement-level traceability matrix\n"
            "- Versioned Excel export, organized into per-project folders with version history\n"
            "- Full authentication: registration, admin approval, login, two fixed Admin identities\n"
            "- 48-hour first-login window and 30-minute idle auto-logout\n"
            "- Per-user feature entitlement matrix (Test Case Generation, Knowledge Graph, "
            "Traceability Matrix, plus placeholders for API/Performance/Automation/Chaos Testing) "
            "with a self-service Request Access flow\n"
            "- Admin Panel: Approvals, All Users, User Administration, User Entitlements, Activity "
            "Log, Email settings\n"
            "- Role-aware Dashboards (org-wide charts for admins, personal usage for users)\n"
            "- Sidebar organized into AI Powered Quality / Operations / Administration / Configuration\n"
            "- Settings page for BYOK provider/model/API key\n"
            "- Bug Reporting, Billing (estimated AI usage cost + plan/seats), Summary reports "
            "(dashboard + email), Jira integration (push/pull), Feedback Survey with optional "
            "Google Drive sync\n"
            "- 3 consecutive failed logins auto-deactivates an account, with a dedicated admin "
            "reactivation list\n"
            "- User Administration and User Entitlements as searchable, paginated (10/page) tables\n"
            "- Codebase split into modules (ui_theme, admin_panel, dashboard, billing, bugs, "
            "survey, gdrive, jira_integration)\n"
            "- UI: light-amber sidebar, light-blue banner, welcome/role/login-time in the sidebar, "
            "version + author footer"
        ),
    },
    {
        "version": "2.0.0",
        "title": "Survey rebuild, demo booking, real billing, layout pass",
        "notes": (
            "- Survey rebuilt: admins can amend the question set and view/download responses; "
            "users can only fill in and submit, with an optional screenshot attachment\n"
            "- Book an appointment: public lead-capture form on the login screen (name, company, "
            "phone, role, demo interest, preferred date), reviewed by admins under Admin Panel > "
            "Demo Requests\n"
            "- Billing: optional connection to real provider-reported spend via an organization "
            "Admin API key\n"
            "- Upload source materials now fit on one row with clearer icons\n"
            "- Knowledge Graph / Traceability Matrix / Test Case settings sit side by side\n"
            "- Test-case count uses a +/- stepper with no upper cap, plus a new \"Let Scout decide "
            "the count\" option\n"
            "- Save-folder / load-previous-export controls sit on one row\n"
            "- Post-login banner reuses the exact login-screen icon\n"
            "- Logout message moved to the very top of the page; login/register card sits higher\n"
            "- Sidebar \"Request activation\" control merged into its feature tile"
        ),
    },
    {
        "version": "3.0.0",
        "title": "Human vs AI, User Guide, Releases, sidebar cleanup",
        "notes": (
            "- Human vs AI: new module comparing manually-written test cases against Scout-"
            "generated ones - upload your manual suite, pick a Scout-generated set, and get a "
            "side-by-side diff, a missing-coverage impact assessment, a drift chart, anomaly notes, "
            "and suggestions. Automatically granted for 24 hours after account activation; admins "
            "can re-grant it afterward via User Entitlements\n"
            "- User Guide: versioned documentation admins can upload/amend, seeded with Feature, "
            "Billing, API Keys, and Architecture guides\n"
            "- Releases: this changelog page, visible to all users, with admins able to add entries\n"
            "- Sidebar cleanup: entitled features shown as light-green tiles (no \"Active\" label), "
            "tighter spacing, slightly deeper amber background\n"
            "- Output folder and Upload source materials sections now sit inside bordered, curved "
            "boxes; the saved-output path displays on one line in gray\n"
            "- Author credit and version number now also appear centered at the bottom of the main "
            "app pages, not just the login screen"
        ),
    },
    {
        "version": "3.1.0",
        "title": "Transcript uploads, Mind Map rename, sidebar Activate, footer fixes",
        "notes": (
            "- New \"Meeting/chat transcript\" upload category under Upload source materials - "
            "treated as a source of user requirements, same as any other document\n"
            "- \"Knowledge Graph\" renamed to \"Mind Map\" everywhere it's shown, labeled, or "
            "downloaded (internal file/sheet names still load old exports for backward compatibility)\n"
            "- Generation settings sub-items relabeled a. Mind map / b. Traceability matrix / "
            "c. Test case generation settings\n"
            "- Test categories selector: smaller, left-to-right chips instead of a bulky stacked list\n"
            "- Sidebar: the separate \"Request activation\" button is gone - each locked feature tile "
            "is now a single click labeled \"... Activate\" (or \"... Pending\" once requested)\n"
            "- Fixed the bottom-centered version/author credit: it's now a proper fixed footer bar "
            "with reserved page space, so scrolling content never overlaps it, on the login screen too"
        ),
    },
    {
        "version": "3.2.2",
        "title": "Light Security Scan, login page no longer scrolls, banner/icon/layout fixes",
        "notes": (
            "- Light Security Scan: new module - enter a URL (with an authorization checkbox) and Scout "
            "runs a passive, read-only check (security headers, cookie flags, TLS certificate, a few "
            "known-sensitive paths, Subresource Integrity) mapped to the OWASP Top 10 (2021), with an "
            "overall grade and a downloadable report. Never sends attack payloads or touches anything "
            "beyond ordinary page requests\n"
            "- Login page no longer scrolls, even while a flash message (e.g. \"You have been logged "
            "out.\") is showing\n"
            "- The Scout icon's gear-spin/spark animation now plays on the post-login banner too, not "
            "just the login screen\n"
            "- Human vs AI sidebar tile now has its own dark-blue, sparkling style instead of the plain "
            "green blink used by other entitled tiles\n"
            "- \"Saved under\" path is a true one-line, small gray caption; the default output folder is "
            "now a short `~/Scout/generated_outputs`-style path instead of a long nested one; the "
            "Project name field shows placeholder text instead of a prefilled example\n"
            "- Removed the empty gap above the Scout banner (Streamlit's default header chrome is now "
            "collapsed)\n"
            "- \"3. Generation settings\" now sits inside a bordered box like the other two sections"
        ),
    },
    {
        "version": "3.2.3",
        "title": "Human vs AI tile fix",
        "notes": (
            "- Fixed the Human vs AI sidebar tile: the button itself had kept its default white "
            "background, making the white sparkle text unreadable - it's now light yellow with "
            "black text on the dark-blue tile, and the sparkles are twice the size"
        ),
    },
    {
        "version": "4.0.0",
        "title": "Chaos Testing, Automation Testing (Playwright), and Performance Testing",
        "notes": (
            "- Chaos Testing: a library of 20 industry-standard chaos engineering experiments "
            "(Netflix Chaos Monkey/Simian Army, Principles of Chaos Engineering, Gremlin, Chaos "
            "Mesh, AWS Fault Injection Simulator) across Network/Resource/State/Application "
            "categories, an AI-tailored test plan generator for your own architecture, and a "
            "small, safe, consent-gated live resilience probe (timeout tolerance, a light "
            "concurrent burst, odd-header handling) against a URL\n"
            "- Automation Testing: real browser automation over headless Chromium via Playwright "
            "- build a step recipe (goto/click/fill/wait/assert text/screenshot), optionally have "
            "Scout suggest steps from an existing test case, then run it and get a pass/fail "
            "report with screenshots. Requires a one-time `playwright install chromium` (see "
            "README) - the page shows clear setup instructions if that hasn't been done yet\n"
            "- Performance Testing: a lightweight in-process load generator against a URL with "
            "industry-standard workload models (constant/ramp-up/spike/soak), up to 50 virtual "
            "users, throughput and latency-percentile metrics, status-code breakdown, CPU/memory "
            "graphs of the load generator itself (clearly labeled as such - not the target "
            "server's own metrics), and AI-generated tuning suggestions from the results\n"
            "- All three new modules require the consent checkbox you'll see on Light Security "
            "Scan too - only test/automate/load-test targets you own or are authorized for\n"
            "- Internal: AI-calling helpers moved into a new ai_client.py module shared by every "
            "page, fixing a bug where the new pages could crash with a duplicate-widget-key error"
        ),
    },
    {
        "version": "4.1.0",
        "title": "Locust engine, Mobile Automation, 11 new chaos scenarios",
        "notes": (
            "- Performance Testing: added a real Locust engine alongside the built-in generator - "
            "pick \"Locust (industry-standard)\" to run the actual `locust` CLI headlessly with "
            "the same workload models (constant/ramp-up/spike/soak), see throughput/failures/"
            "active-users charts sourced from Locust's own stats, and download the generated "
            "locustfile.py to run yourself for the full Locust web UI\n"
            "- Automation Testing is now two sub-modules under one page: **Web Application** "
            "(the existing Playwright browser automation, unchanged) and a new **Mobile "
            "Applications** tab - upload or reference a .apk/.ipa, connect a BrowserStack App "
            "Automate or LambdaTest App Automation account, pick a real device, build a step "
            "recipe (tap/fill/wait/assert text/screenshot), and run it on an actual remote device "
            "over the standard Appium protocol - no local emulator or Appium server required\n"
            "- Chaos Testing: 11 new industry/SRE-practice scenarios covering data failures (cache "
            "stampede, DB failover, message queue outage, poison message/backpressure, backup/"
            "restore validation) and deployment failures (bad deploy/rollback failure, secrets "
            "rotation failure, feature-flag kill switch, container image pull failure), plus a "
            "load-balancer misconfiguration and an idempotency-key collision scenario - the "
            "library is now 31 experiments across 6 categories\n"
            "- Human vs AI sidebar tile: button background changed from sky blue to a paler light "
            "blue for better contrast with the dark-pink sparkles"
        ),
    },
    {
        "version": "4.2.0",
        "title": "Per-account project history, folder Browse, 101 chaos experiments",
        "notes": (
            "- Fixed a gap where test cases/traceability/mind maps you'd generated before weren't "
            "easy to find again unless you remembered the exact folder and project name you used - "
            "Step 1 now has a **Your previous projects** list, scoped to your own account, showing "
            "every project you've personally exported to with a one-click Open that reloads the "
            "latest version\n"
            "- \"Folder to save output files\" now has a **Browse** popover (navigate folders, "
            "create a new subfolder) right next to the existing free-text field - type a path or "
            "browse for one, whichever's easier\n"
            "- Human vs AI sidebar tile: button background changed to black with bold white text; "
            "sparkles stay dark pink\n"
            "- Chaos Testing library expanded from 31 to **101** experiments, adding four new "
            "categories - Security (mTLS/secrets/IAM/WAF/audit-log failures), Concurrency/Scaling "
            "(thundering herd, lock contention, hot partitions, bulkhead isolation), Observability "
            "(monitoring-the-monitors, log/metrics pipeline overload, alert fatigue), and "
            "People/Process (runbook accuracy, communication-channel outage, key-person risk, "
            "rollback-decision drills) - alongside more scenarios in every existing category"
        ),
    },
    {
        "version": "5.0.0",
        "title": "Report module, chaos experiments you can actually run, generation reliability fixes",
        "notes": (
            "- New **Report** page in the sidebar: every project you've personally generated test "
            "cases/traceability matrix/mind map for, in one place - survives logout and relogin, "
            "with one-click reload back into Generate Testcase and direct downloads of the "
            "workbook, mind map, and traceability matrix\n"
            "- Fixed test case generation failing with \"The model's response could not be parsed "
            "as JSON\" on larger requests (many source documents and/or several categories at "
            "once) - generation now runs one call per category instead of one giant combined call, "
            "so a single category's response is far less likely to get cut off, and if one "
            "category still fails the others still succeed instead of losing the whole run; JSON "
            "parsing also now recovers whatever complete test cases exist even if a response was "
            "truncated, instead of discarding everything\n"
            "- Chaos Testing: the Live Resilience Probe now runs 6 safe checks instead of 3 (added "
            "DNS resolution timing, HTTPS-enforcement, and duplicate-request consistency), and a "
            "new **Get a Runnable Script** tab generates a ready-to-run script or manifest "
            "(Chaos Mesh YAML, a stress-ng/tc/docker bash script, or an AWS CLI/FIS template) for "
            "any of the 101 experiments, tailored to your own Kubernetes/Docker/AWS/host "
            "environment - Scout doesn't execute it, you run it yourself where you have access\n"
            "- Human vs AI sidebar tile: fixed a sparkle rendering behind the button instead of in "
            "front of it, and changed the button back to light green with black bold text\n"
            "- Test-case-count +/- stepper: the \"+\"/\"-\" glyphs are now forced to a larger, bold, "
            "high-contrast size so they're never too small/faint to notice\n"
            "- Fixed a big empty gap that had reappeared above the Scout banner (a Streamlit update "
            "had quietly renamed an internal CSS class our layout fix depended on)\n"
            "- \"Book an appointment\" on the login screen now gently zooms/pulses to draw the eye"
        ),
    },
    {
        "version": "5.1.0",
        "title": "Reliability, login-screen fixes, and a visual design refresh",
        "notes": (
            "- Fixed generation badly under-delivering on large requested counts (e.g. asking for "
            "700 test cases in a custom prompt returning only a handful) - Scout now detects a "
            "large explicit count and automatically splits the request into several smaller "
            "batched calls instead of one that gets cut off; the same batching also now applies "
            "if the +/- stepper's per-category count itself is set very high\n"
            "- Fixed \"Book an appointment\" trapping users with no way back to the login screen "
            "short of a hard refresh - the taller form was being clipped by CSS meant for the "
            "short login card; it now scrolls normally and has a Back-to-login control at both "
            "the top and bottom\n"
            "- \"Book an appointment\" now sits pinned at the bottom-center of the login page "
            "instead of wherever it fell in the page flow\n"
            "- Fixed the Scout icon's square canvas poking past its rounded badge's corners "
            "(looked like it was being cut off) on the main banner\n"
            "- Renamed \"Human vs AI\" to \"AI vs Human\" throughout the app\n"
            "- App-wide visual design refresh: a proper Inter typeface everywhere (was relying on "
            "browser defaults), consistent rounded corners/shadows/hover states on buttons and "
            "cards, refined section headers, and clearer input focus states"
        ),
    },
    {
        "version": "5.2.0",
        "title": "AI vs Human rework, icon-overlap fix, and export/display bug fixes",
        "notes": (
            "- Fixed a Streamlit rendering quirk that dumped raw internal object text onto the "
            "screen after a large custom test-case generation run finished (a status line was "
            "written in a way Streamlit tried to auto-display twice)\n"
            "- Fixed overlapping text showing up across the app (most visibly in Chaos Testing's "
            "experiment cards) - the recent typeface refresh had accidentally overridden "
            "Streamlit's own icon font, turning small arrow/chevron icons into overlapping literal "
            "text instead of glyphs\n"
            "- Fixed an export crash (\"Table with name ... already exists\") that could happen with "
            "long, similarly-named test case categories - sheet names and table names are now "
            "de-duplicated independently instead of assuming one dedup pass covers both\n"
            "- Fixed a dataframe display/export error that could occur when the AI returned a "
            "structured value (instead of plain text) for a field like Test Data - such values are "
            "now flattened to text automatically\n"
            "- AI vs Human: you can now upload multiple manual test case files at once instead of "
            "just one\n"
            "- AI vs Human: the comparison itself is reworked to process large manual/Scout suites "
            "in batches instead of one giant call, fixing wildly undercounted results (e.g. only a "
            "handful of matches reported out of hundreds of test cases on each side)\n"
            "- AI vs Human: added coverage-by-module charts alongside the existing coverage-by-"
            "category chart for more granular analytics"
        ),
    },
    {
        "version": "5.3.0",
        "title": "Long-running actions now survive switching tabs",
        "notes": (
            "- Fixed a major bug where starting a long-running action (generating test cases, "
            "comparing AI vs Human, running a load test, running browser/mobile automation, "
            "running a Chaos resilience probe, running a Light Security Scan) and then switching "
            "to a different tab before it finished would silently abandon the run entirely - "
            "coming back showed no result and the trigger button stuck disabled with a confusing "
            "\"provide an API key / upload a file\" message, even though nothing about your setup "
            "had actually changed\n"
            "- Every one of those actions now runs on a background thread that keeps going "
            "regardless of which tab you're on - switch away freely; the progress bar and results "
            "will be exactly where you left them when you come back\n"
            "- Fixed the underlying cause of the stuck-disabled button: several settings on the "
            "Generate Testcase page (pasted context, Figma link, mind map/traceability choices, "
            "category selections, custom prompt, output folder, project name) plus a few settings "
            "on other pages could silently reset to blank whenever their page wasn't the one on "
            "screen for even a moment - they're now preserved for the whole session"
        ),
    },
    {
        "version": "5.3.1",
        "title": "Critical fix: app crash on startup",
        "notes": (
            "- Fixed a crash introduced in 5.3.0 where the app failed to load entirely with "
            "\"text_input() got an unexpected keyword argument 'persist_state'\" (or the same "
            "error on other fields) - this happened because the fix for settings resetting when "
            "switching tabs relied on a newer Streamlit feature not available in every installed "
            "Streamlit version\n"
            "- Replaced it with a version-independent method that preserves the same settings "
            "(pasted context, Figma link, mind map/traceability choices, category selections, "
            "custom prompt, output folder, project name, and equivalent fields on the Performance, "
            "Automation, Chaos, and Security Scan pages) without depending on any specific "
            "Streamlit version\n"
            "- No feature changes beyond the fix - everything from 5.3.0 (background jobs "
            "surviving tab switches, settings persistence) works the same, just without the crash"
        ),
    },
    {
        "version": "5.4.0",
        "title": "New module: API Testing",
        "notes": (
            "- Added a full API Testing module (sidebar: API Testing) - point Scout at a base URL, "
            "optionally with an OpenAPI/Swagger spec (paste it, upload a file, give a spec URL, or "
            "let Scout auto-discover one with read-only probing if you have neither), and it runs:\n"
            "  - API chaining - creates one real resource per resource group so id-based calls "
            "(GET/PUT/DELETE .../{id}) exercise something that actually exists instead of a guessed id\n"
            "  - Contract testing - checks the API returns the status codes and response shapes the "
            "spec declares\n"
            "  - Negative testing - invalid/boundary/malformed values in every required field, "
            "checking for a clean 4xx instead of a crash (5xx) or silent acceptance (2xx)\n"
            "  - OWASP API Security Top 10 (2023) heuristic checks - broken object level "
            "authorization, broken authentication, excessive data exposure, unrestricted resource "
            "consumption (rate limiting), mass assignment, SSRF, security misconfiguration, SQLi/"
            "NoSQLi/XSS injection, and improper assets management\n"
            "  - Cache behavior and conditional-GET support\n"
            "  - Sustained-load latency drift (a proxy for server-side resource/memory leaks)\n"
            "  - An optional AI layer - uses whatever BYOK provider/key is already set on the "
            "Settings page (no separate key needed) - for extra business-logic test ideas, an "
            "anomaly scan over sampled responses, and an executive summary\n"
            "- Runs on a background thread like every other testing module, so switching tabs "
            "mid-run doesn't stop it\n"
            "- Findings are filterable by severity, each one's full request/response is inspectable "
            "in the page, and the complete report downloads as JSON, CSV, Markdown, or a self-"
            "contained HTML file\n"
            "- Requires explicit confirmation that you own or are authorized to test the target "
            "before a run can start - this sends real requests, including negative/injection/mass-"
            "assignment payloads and burst/sustained load traffic, and API chaining (optional, on "
            "by default) creates real data on the target with no automatic cleanup"
        ),
    },
    {
        "version": "5.4.1",
        "title": "Fix: another Excel export crash on categories differing only by case",
        "notes": (
            "- Fixed a crash on export (\"Table with name Tbl_xxx already exists\") that could "
            "still happen even after the earlier duplicate-table-name fix - the earlier fix only "
            "caught two categories with the same spelling; it missed the case where they differ "
            "only by casing (e.g. \"Functional\" vs \"functional\"). Excel itself treats table "
            "names as case-insensitive workbook-wide, so two such variants collide there even "
            "though they look like different strings to naive dedup logic\n"
            "- Root cause: the AI can return slightly different casing for what's meant to be the "
            "same category across different generation calls, even when explicitly asked for one "
            "specific category each time\n"
            "- Fixed at the source too, not just patched around: every generated test case's "
            "category is now pinned to the exact category Scout asked for (when there is one "
            "fixed category per call), and any remaining case/whitespace variants elsewhere are "
            "normalized into a single consistent label before export - so this class of bug can't "
            "resurface from a different angle\n"
            "- Sheet-title and table-name de-duplication in the Excel export are now both case-"
            "insensitive, matching Excel's own uniqueness rules exactly, as a final safety net"
        ),
    },
    {
        "version": "5.5.0",
        "title": "Enterprise visual redesign - new colors, fonts, sidebar, and cards",
        "notes": (
            "- Full visual overhaul of the app's design system: replaced the navy/amber-sidebar "
            "look with a flat, white, indigo-accented enterprise theme (indigo primary, slate-gray "
            "text, white sidebar, rounded stat cards, colored status pills)\n"
            "- Sidebar rebuilt: small brand mark (icon + \"Scout\") now sits at the very top; the "
            "account block (avatar initial, name, role, login time) moved to a bordered card just "
            "above Log out, matching a modern app-shell layout\n"
            "- Nav items are now flat list rows instead of colored boxes - the current page is "
            "highlighted with a light indigo fill instead of a heavy primary-color button; entitled "
            "feature tiles no longer render a visible box at all (only not-yet-entitled tiles keep "
            "a muted bordered card)\n"
            "- The AI vs Human trial highlight is now a quiet indigo/violet gradient with a small "
            "pulsing dot, replacing the previous dark-blue tile with large pink sparkles\n"
            "- Top-of-page banner rebuilt into a slim, flat header bar (white background, a single "
            "thin bottom border, small icon square) instead of the old gradient hero card with "
            "decorative circles\n"
            "- Every st.metric stat number app-wide (Dashboard and elsewhere) now renders inside a "
            "bordered, shadowed white card automatically, with no per-page code changes needed\n"
            "- Added reusable status-pill CSS classes (green/amber/red/blue/indigo/gray) for future "
            "use across any page\n"
            "- Dashboard's bar charts recolored to the new indigo/violet/teal palette\n"
            "- Login/registration screen's accent color unified with the rest of the app (was a "
            "separate violet/lavender palette; now the same indigo brand color throughout)\n"
            "- Excel-export styling and the Mind Map/Knowledge Graph diagram colors were "
            "intentionally left unchanged - this pass is scoped to the on-screen app UI"
        ),
    },
    {
        "version": "5.5.1",
        "title": "Redesign follow-up: tighter sidebar, account card moved to top, one Scout icon, register-form fix",
        "notes": (
            "- Sidebar nav rows are now noticeably more compact - removed most of the large default "
            "gap Streamlit puts between sidebar elements, so modules read as a tight list instead of "
            "having big empty gaps between them\n"
            "- The logged-in account card (avatar initial, name, role, since-date) moved back to the "
            "TOP of the sidebar, right under the Scout brand mark - only the Log out button stays "
            "pinned at the bottom\n"
            "- The Scout icon now renders identically everywhere it appears (sidebar brand mark, "
            "top-of-page banner, login screen) - the top banner's icon tile was a lighter, washed-out "
            "background before; it's now the same solid indigo square as the sidebar and login icon\n"
            "- Fixed the Register tab on the login screen: its extra fields (company, country/phone, "
            "role, purpose) could run taller than the screen, and the login screen's fixed no-scroll "
            "layout was clipping the bottom of the form (including the Submit button) with no way to "
            "scroll down to it, and on some trackpads no way to scroll back up to the Log in tab "
            "either. The auth screen now scrolls normally when content is taller than the viewport"
        ),
    },
    {
        "version": "5.5.2",
        "title": "Sidebar spacing root-cause fix + header/tile clearance",
        "notes": (
            "- Found and fixed the real source of the oversized gaps between sidebar nav rows: "
            "Streamlit's default spacing lives on the sidebar's top-level content container, not "
            "the nested block our previous CSS targeted, so tightening the wrong element left the "
            "large gaps in place. Nav rows are now genuinely compact\n"
            "- Removed a large empty gap that was showing up above the Scout brand mark, caused by "
            "extra top padding stacking on top of Streamlit's own reserved header row\n"
            "- Added guaranteed clearance around the \"AI Powered Quality\" section label so it can "
            "no longer sit flush against (and look overlapped by) the AI vs Human tile directly "
            "below it"
        ),
    },
    {
        "version": "5.5.3",
        "title": "Real fix: collapsed sidebar had no working way to expand it again",
        "notes": (
            "- Found and fixed a genuine bug (confirmed with an actual browser test, not just code "
            "review): collapsing the left sidebar left its \"expand again\" arrow rendered mostly "
            "above the top edge of the page, where it couldn't be seen or clicked - caused by an "
            "earlier CSS change that shrank Streamlit's top toolbar down to zero height, which also "
            "squeezed that arrow's positioning off-screen along with it. The toolbar now keeps a "
            "small amount of height so the arrow renders fully on-screen and works normally, while "
            "still keeping the empty space above the Scout banner removed\n"
            "- If your sidebar still looks like the old design (nav rows far apart, section labels "
            "overlapping the tiles below them, or a bluish sidebar background) after this update, "
            "that means your browser/session isn't actually running these latest files yet - fully "
            "close the app's browser tab and restart it rather than relying on an in-app rerun"
        ),
    },
    {
        "version": "5.5.4",
        "title": "App-wide typography standard: nothing bold except the Scout name and Log out",
        "notes": (
            "- Rebuilt text weight/size across the entire app to one consistent standard, matching "
            "a reference enterprise design: only two things are bold anywhere in the app now - the "
            "\"Scout\" name (sidebar brand mark and the banner at the top of every page) and the "
            "Log out button. Everything else - sidebar nav items, section labels, page titles, "
            "dashboard stat numbers, status pills, tabs, buttons, and any bold text used inside "
            "individual page modules - now renders at a lighter, consistent weight\n"
            "- Standardized font sizes down to one small, consistent scale (mainly 14px for body/"
            "nav/button text, with a couple of small necessary exceptions for stat numbers and page "
            "titles) instead of the previous mix of many different sizes\n"
            "- The standalone downloadable API-testing HTML report (a separate dark-themed export "
            "file, like the Excel export and Mind Map diagrams) was intentionally left as-is - this "
            "pass is scoped to the on-screen app UI"
        ),
    },
    {
        "version": "5.6.0",
        "title": "Cloud deployment readiness: Postgres support, Docker image, AWS deploy configs",
        "notes": (
            "- New db_backend.py: Scout can now run against AWS RDS (or any) Postgres instead of "
            "the local SQLite file, by setting a DATABASE_URL environment variable. With no "
            "DATABASE_URL set, everything works exactly as before on local SQLite - no config "
            "changes needed for existing local/single-machine use\n"
            "- auth.py's database layer (_connect/init_db) now goes through db_backend.py; every "
            "other module is unchanged, since auth.py was the only file touching the database "
            "directly\n"
            "- Added a production Dockerfile (Python 3.11-slim, installs Playwright's Chromium at "
            "build time) and a docker-compose.yml that runs Scout next to a real local Postgres "
            "container, for testing the Postgres path before touching real AWS\n"
            "- Added AWS deployment configs: an App Runner service definition (recommended, "
            "simplest path), an ECS Fargate task definition (alternative, more configurable), and "
            "an IAM policy for reading Scout's secrets (DB connection string, AI provider keys, "
            "SMTP) from AWS Secrets Manager\n"
            "- Added DEPLOY_AWS.md: step-by-step runbook from creating the RDS instance through a "
            "first smoke test, including an important caveat about keeping this to a single running "
            "instance until Streamlit's in-memory session state is moved out of the process\n"
            "- Verified: the SQLite path was run end-to-end (registration, duplicate-email "
            "rejection, approval, audit log, usage tracking) and the full 32-check app regression "
            "suite passed with these changes in place. The Postgres path could not be tested "
            "end-to-end in the environment this was built in (no reachable Postgres server) - "
            "run docker-compose.yml yourself before pointing this at production RDS"
        ),
    },
    {
        "version": "5.7.0",
        "title": "Self-service password reset/change, mandatory post-login BYOK screen, Gemini + custom-endpoint providers",
        "notes": (
            "- Settings now has two sub-tabs: AI Provider (BYOK) - unchanged - and a new Change "
            "Password tab. Changing your password requires your current password, takes effect "
            "immediately at the database and authentication layer, and needs no admin approval - "
            "your previous password stops working the instant it's changed\n"
            "- New \"Forgot password?\" link on the login screen, with a fully validated, "
            "self-service reset flow: (1) checks the account is genuine, registered, active, and "
            "not blocked/deactivated before proceeding; (2) emails a one-time 6-digit verification "
            "code to that account's own registered email as a second factor, so only the real "
            "owner of the inbox can reset it - the code expires after 10 minutes and locks out "
            "after 5 wrong attempts; (3) new password + confirmation, applied immediately with the "
            "same no-admin-approval, old-password-stops-working guarantee as the Settings change\n"
            "- New mandatory screen shown once per login, after a successful sign-in and before "
            "the main app: choose your AI provider and (optionally) supply an API key upfront. "
            "Providing keys is optional - \"Provide keys and proceed\" or \"Proceed without BYOK\" "
            "both continue into the app; skipping just means setting it up later from Settings, "
            "exactly as before\n"
            "- Added Gemini (Google) as a full BYOK provider - real backend integration via "
            "Google's google-genai SDK, not a placeholder - plus \"Other (OpenAI-compatible "
            "endpoint)\" for any provider that speaks the OpenAI API shape (Together.ai, Groq, "
            "Fireworks, Azure OpenAI, a self-hosted server, etc.), configured with a base URL and "
            "your own model name. All 13 existing AI-call sites across the app (Generate Testcase, "
            "AI vs Human, Chaos, Automation, Performance, API Testing) work unchanged - the new "
            "providers plug into the same shared call_model_text() function\n"
            "- Verified: full 46-check regression sweep passed (including new checks for the BYOK "
            "gate, the Settings tabs, the Forgot Password entry point, and the provider list), plus "
            "direct functional testing of change-password, the OTP request/verify/complete cycle, "
            "wrong-code rejection, replay-after-use rejection, and reset blocking for blocked or "
            "non-existent accounts. The Gemini and \"Other\"-endpoint code paths were verified "
            "against the real google-genai/openai SDK signatures but not against a live paid API "
            "call in this environment - test with a real key before relying on them in production"
        ),
    },
    {
        "version": "5.7.1",
        "title": "Login layout fix, password-reset email crash fix",
        "notes": (
            "- Login screen: \"Forgot password?\" and \"Log in\" now sit side by side in one row "
            "instead of stacked - Forgot password reads as a plain, underlined text link on the "
            "left, Log in stays the prominent primary button on the right\n"
            "- Fixed a crash where requesting a password-reset verification code could fail with "
            "\"'ascii' codec can't encode character '\\xa0'...\". Root cause: SMTP host/username/"
            "app-password/from-address values copy-pasted from a browser, email client, or Word "
            "doc can carry an invisible non-breaking space (or similar Unicode whitespace) instead "
            "of a plain space - harmless-looking, but the SMTP login step requires plain ASCII and "
            "crashed on it. Scout now strips these invisible characters from email settings "
            "whenever they're saved or read, so a stray copy-paste character can no longer take "
            "down Forgot Password or any other outgoing email (registration confirmations, admin "
            "approval notices, etc.)\n"
            "- Verified: reproduced the exact crash with a deliberately \"dirty\" app password "
            "containing a non-breaking space, confirmed it's cleaned to plain ASCII on save and "
            "read, and re-ran the full 46-check regression sweep with no regressions"
        ),
    },
    {
        "version": "5.8.0",
        "title": "Welcome emails, rate-limited password resets, multi-tenant projects, redesigned dashboard",
        "notes": (
            "- New HTML welcome email sent automatically the moment an admin approves a "
            "registration: greets the user by name in bold, gives 4-5 bullet points on what Scout "
            "does, and includes a clickable link to the application (set your real URL in Admin "
            "Panel > Email Settings > Application URL - it defaults to a placeholder until you do)\n"
            "- Self-service \"Forgot password\" is now rate-limited to 2 reset requests per "
            "calendar day per account, to prevent abuse of the OTP email flow. Admins are never "
            "limited: a new \"Reset Password\" tab in the Admin Panel lets an admin reset any "
            "user's password directly, with no OTP and no daily cap\n"
            "- New multi-tenant Projects system, sitting between login and the rest of the app: "
            "every user's email domain becomes their organization (e.g. everyone @acme.com shares "
            "the \"acme.com\" organization). After logging in, a Project bar at the top of the page "
            "lets you pick or create a project - all Generate Testcase, AI vs Human, and Reports "
            "output for a user now lives inside their selected project's own storage folder, fully "
            "separated from every other user's and every other organization's data. Two people in "
            "the same organization can each name a project the same thing (each is still tied to "
            "its own creator), but the same person can't create two projects with an identical name\n"
            "- Org Super User role: an admin can grant any user \"Org Super User\" status, either "
            "at approval time or later from User Entitlements. A super user sees and can work in "
            "every project created by anyone in their own organization, not just their own - the "
            "two fixed global Admin accounts continue to see every project across every "
            "organization, as before\n"
            "- Dashboard redesigned with a row of summary stat cards, one per module you've used "
            "(Test Cases Generated, Mind Maps, Traceability Matrices, AI vs Human Comparisons, "
            "Chaos Experiments, Automation Runs, Performance Tests, API Tests, Security Scans), each "
            "showing a running total plus \"+N this week\" - built from Scout's existing usage-log "
            "data, not placeholder numbers. Admins see the same cards rolled up organization-wide\n"
            "- Known limitation: the \"Load previous output\" pickers in Generate Testcase/Reports "
            "are still scoped to your own generation history - a super user browsing a colleague's "
            "project won't yet see that colleague's past export versions in that specific picker "
            "(storage isolation itself is unaffected; this is a UI convenience gap planned for a "
            "future update)\n"
            "- Verified: full 64-check regression sweep passed, including new checks for the "
            "project-isolation rules (same name/different owner allowed, same name/same owner "
            "rejected, cross-organization visibility, ordinary/super-user/admin access matrix), the "
            "Admin Panel Reset Password tab, the HTML welcome email content and MIME type, and the "
            "new dashboard cards"
        ),
    },
    {
        "version": "5.9.0",
        "title": "Admin Architecture page, top project toolbar, sidebar reorder, per-page titles, typography/search refresh",
        "notes": (
            "- New **Architecture** page (Admin-only, under Administration in the sidebar): an "
            "always-up-to-date reference covering Scout's technology stack, security posture, and "
            "where/how it's deployed, including a component/data-flow diagram and a reference AWS "
            "deployment-topology diagram - grounded in the actual codebase and deployment files "
            "(Dockerfile, DEPLOY_AWS.md, db_backend.py), not a separate doc that can drift out of "
            "date\n"
            "- The Project selector moved to a slim, single-row toolbar at the very top of the "
            "page (Project name + dropdown + an organization badge + \"+ New project\"), styled "
            "as a persistent menu bar rather than a boxed widget lower down the page\n"
            "- Sidebar reordered: Dashboard is now the first nav item, directly below your account "
            "card, followed by AI Powered Quality and the rest of the sections unchanged\n"
            "- The Scout icon/wordmark at the top of the sidebar is now a real click-to-home "
            "button from anywhere in the app - it returns you to the main landing page "
            "(Generate Testcase), the same page you land on right after login\n"
            "- Removed the generic repeating \"Scout\" banner that used to sit above every page. "
            "Each feature page now shows its own bold title (e.g. \"API Testing\", \"Dashboard\", "
            "\"Reports\") as the first thing at the top of that page instead\n"
            "- Typography: bold is now reserved for page/section titles and specifically labeled "
            "items (like a field name before its value); everything else stays regular weight, so "
            "bold reads as a clear signal rather than being sprinkled everywhere\n"
            "- Every search box across the app (Admin Panel's user/entitlement search, the "
            "Activity Log, Reports) is now a large, rounded pill-style bar with placeholder text "
            "inside the box instead of a label above it; the Activity Log also gained an inline "
            "search alongside its existing action filter and CSV export\n"
            "- A full backup of the pre-5.9.0 codebase was taken before this batch of changes\n"
            "- Verified: extended the regression sweep to 72 checks (adding the Architecture page's "
            "admin-only access, the sidebar home button, the per-page title convention, and the "
            "project toolbar's organization badge) - all 72 pass. Visual/pixel-level QA in a real "
            "browser was not possible in this environment (the sandbox is missing system libraries "
            "a headless browser needs) - please give the new toolbar, sidebar order, and search "
            "bars a quick look after installing, in case any spacing needs a follow-up tweak"
        ),
    },
    {
        "version": "5.9.1",
        "title": "Top toolbar overhaul: BYOK reminder, profile menu, Settings shortcut, sticky positioning; new Welcome/home page",
        "notes": (
            "- The \"No AI provider is configured yet\" message no longer interrupts the middle "
            "of a feature page. It's now a small, flashing \"Configure your BYOK\" reminder in the "
            "top toolbar, next to \"+ New project\" - visible on every page while unconfigured, "
            "and gone entirely the moment a BYOK key is set\n"
            "- Your account details (name, email, role, login time) and Log out moved out of the "
            "sidebar into a profile menu on the far right of the top toolbar - click the avatar "
            "circle to open it. (Streamlit has no hover-triggered menu, so this opens on click, "
            "the closest equivalent the framework supports)\n"
            "- Settings moved out of the sidebar too, into a shortcut button in the top toolbar, "
            "just left of the profile menu\n"
            "- The top toolbar is now fixed in place (it stays visible while the page scrolls "
            "underneath it) and uses a light indigo tint instead of plain white, so it reads as a "
            "distinct, persistent menu bar\n"
            "- New: clicking the Scout icon/wordmark in the sidebar (the \"home\" button) now opens "
            "a proper Welcome page instead of dropping straight into Generate Testcase - a feature "
            "overview with icons for every module, plus three quick actions: open the User Guide, "
            "jump to Settings to set up BYOK, and a 5-step \"Quick Tour\" walkthrough of a typical "
            "Scout session\n"
            "- Verified: extended the regression sweep to 81 checks (adding the BYOK reminder's "
            "appear/disappear behavior, the toolbar Settings shortcut, the profile menu, the "
            "sticky/tinted toolbar styling, and the new Welcome page) - all 81 pass. As with the "
            "previous release, real-browser visual QA wasn't possible in this sandbox (missing "
            "headless-browser system libraries) - worth a quick look at the toolbar and profile "
            "menu after installing"
        ),
    },
    {
        "version": "5.9.2",
        "title": "Top toolbar polish: clickable BYOK reminder, no gap above it, darker on-brand color, no text wrapping, real sticky fix, human profile icon",
        "notes": (
            "- \"Configure your BYOK\" in the top toolbar is now a real clickable link, not just "
            "text - clicking it jumps straight to Settings' \"AI Provider (BYOK)\" tab specifically, "
            "not just the Settings page in general\n"
            "- Removed the white gap that used to sit above the top toolbar - it now sits flush "
            "against the very top of the page\n"
            "- The toolbar's background is now a darker, more saturated indigo (matching the "
            "Scout icon's own blue/purple color), rather than the very pale tint from the "
            "previous release\n"
            "- Fixed \"Project:\" and other toolbar labels/buttons wrapping onto two lines - "
            "everything in the toolbar now stays on one line\n"
            "- Fixed the toolbar not actually staying fixed while scrolling: Streamlit's own "
            "block-container was clipping it, which silently broke the sticky positioning added "
            "in 5.9.1 (it would scroll away once the page moved). That clipping is now removed, "
            "so the toolbar genuinely stays pinned to the top as you scroll down any page\n"
            "- The profile menu trigger is now a person icon instead of a plain letter, so it "
            "reads clearly as \"this is your account menu\" at a glance\n"
            "- Verified: extended the regression sweep to 82 checks (adding a direct check that "
            "the BYOK reminder is a real clickable button that routes to the correct Settings "
            "tab, and re-verifying the sticky/color styling) - all 82 pass. Real-browser visual "
            "QA still isn't possible in this sandbox (missing headless-browser system libraries), "
            "so please confirm the toolbar looks and scrolls correctly on your machine"
        ),
    },
    {
        "version": "5.9.3",
        "title": "Hotfix: Settings page crash on older Streamlit installs (st.tabs key= argument)",
        "notes": (
            "- Fixed a crash opening Settings (\"TypeError: tabs() got an unexpected keyword "
            "argument 'key'\") on Streamlit installations older than the version this feature was "
            "developed against. The previous release used a `key=` argument on st.tabs() to let "
            "the toolbar's \"Configure your BYOK\" reminder jump straight to the BYOK sub-tab - "
            "that argument only exists in fairly recent Streamlit releases, newer than what some "
            "installs (including yours) have. Settings now tries the richer version first and "
            "automatically falls back to a plain st.tabs() call if that argument isn't supported, "
            "so the page works on either version. On an older Streamlit, the BYOK reminder still "
            "takes you to Settings, it just can't force that specific sub-tab open for you\n"
            "- Root cause, for transparency: this app's own requirements.txt targets streamlit>=1.35, "
            "but the fix in 5.9.2 relied on a newer, version-specific argument without checking it "
            "against that floor - my test environment happens to run a newer Streamlit than some "
            "real installs, so the regression suite passed there without ever exercising the older "
            "code path that actually crashed for you\n"
            "- Verified: the try/except fallback was tested directly by simulating the exact older "
            "st.tabs() signature (rejecting the key argument) to confirm it degrades cleanly "
            "instead of crashing, in addition to the full 82-check regression sweep passing "
            "against this environment's own Streamlit version"
        ),
    },
    {
        "version": "5.9.4",
        "title": "Real fix for the toolbar staying in place + Scout-icon home button, plus a testing-method correction",
        "notes": (
            "- Testing-method note, for transparency: the last two releases reported the toolbar's "
            "\"stays in place while scrolling\" behavior and the Scout-icon home button as verified, "
            "based on this app's own automated test suite. That suite can confirm the code runs "
            "without errors and that the right HTML/CSS text gets generated, but it cannot actually "
            "render a page in a browser or simulate a real mouse click landing on real pixels - so it "
            "was blind to exactly the two problems reported. This release changes both to use an "
            "approach that doesn't depend on that gap\n"
            "- The toolbar previously used position:sticky, which only stays in place if every "
            "container between it and the page's real scrolling area allows it to - if any one of "
            "them doesn't, sticky just silently does nothing. It's now position:fixed instead, "
            "pinned to the browser window itself regardless of how the page underneath is "
            "structured, matching the one \"stays put while scrolling\" element already proven to "
            "work correctly in this app (the floating \"Book an appointment\" button)\n"
            "- The Scout icon's home button used to be an invisible clickable layer placed exactly "
            "on top of the visible icon - if that invisible layer was even slightly misaligned in a "
            "given browser, clicks on the icon would do nothing, which is what happened. It's now a "
            "small, plainly visible \"Home\" button under the Scout wordmark - less decorative, but "
            "there is nothing invisible for a click to miss\n"
            "- Fixed \"Project:\" being visibly cut off in the toolbar - its column was simply too "
            "narrow for the text, and forcing it onto one line clipped it instead of showing it in "
            "full; widened that space and removed an unused empty column to make room\n"
            "- As before, this environment cannot run a real browser to visually confirm these render "
            "correctly - please check on your end after refreshing, and report back if the toolbar "
            "still moves or the Home button still doesn't respond"
        ),
    },
    {
        "version": "5.9.5",
        "title": "Toolbar boundary + scroll-overlap fix, Welcome page as the actual landing page, slimmer dashboard bar charts",
        "notes": (
            "- Fixed the top toolbar's project dropdown rendering partly hidden behind the left "
            "sidebar. It was made full-width behind the sidebar on the assumption the sidebar's own "
            "background would simply cover the unused overlap - instead its actual content (the "
            "\"Project:\" label and dropdown) also started at that same left edge, so a real chunk of "
            "it rendered underneath the sidebar rather than stopping short of it. It's now offset to "
            "start right where the sidebar ends by default; if the sidebar is manually resized wider "
            "than its default width the toolbar's start point won't perfectly re-track that, but "
            "nothing will render hidden underneath it the way \"Project\" was cut off before\n"
            "- Fixed the page's own title scrolling up and overlapping the fixed toolbar while "
            "scrolling. The space reserved below the toolbar for real page content only accounted for "
            "one of two container names Streamlit has used for this across different releases (this "
            "codebase already had to work around exactly this once before, for an older Settings-page "
            "crash) - only the newer name was covered, so on an older Streamlit install the reserved "
            "space silently didn't apply at all. Both names are now covered, with a taller safety "
            "margin\n"
            "- The Welcome/home page (added two releases ago) is now genuinely the landing page after "
            "login - the session default that used to send a fresh login straight to Generate "
            "Testcase now points at Welcome instead\n"
            "- Dashboard bar charts (\"Users by company\", \"Users by persona/role\", overall product "
            "usage, uploads by document type) and the similar charts in Billing and Performance "
            "Testing now render with much slimmer bars, matching the rest of Scout's flat, minimal "
            "design instead of the thick default blocks - built with Altair (already bundled with "
            "Streamlit, so no new dependency or version risk) rather than a CSS override, since the "
            "old bars render as an SVG chart, not styled page elements a stylesheet can reach into. "
            "The two multi-series \"Coverage by category/module\" charts in AI vs Human were "
            "deliberately left as-is for this release rather than converted to the same narrower "
            "style, to avoid introducing new version risk to a chart nobody has reported a problem "
            "with\n"
            "- As with the last two releases, this environment still cannot render a real browser to "
            "visually confirm the toolbar/scroll fixes - please check after refreshing"
        ),
    },
    {
        "version": "5.9.6",
        "title": "Real fix for page titles scrolling over the fixed toolbar",
        "notes": (
            "- The last release tried to stop page titles scrolling up over the fixed top toolbar by "
            "overriding Streamlit's own top padding via CSS, targeting the two container names "
            "Streamlit has used for that across different releases. Reported again, in a real "
            "browser, as still not fixed - confirmed this time by directly inspecting the actual "
            "order elements render in, not just checking that the CSS text was present. Rather than "
            "guess at yet another possible container name, the CSS-based approach has been dropped "
            "entirely. In its place, a plain, ordinary block of empty space is now rendered as real "
            "page content immediately after the toolbar - it pushes every page's own title and "
            "content down by pushing on it directly, in the normal flow, instead of asking a CSS rule "
            "to correctly guess which ancestor element to pad on a machine this environment can't see. "
            "That doesn't depend on Streamlit's internal container naming at all, so it can't be "
            "broken by the same kind of version difference that undid the previous two attempts\n"
            "- One known, narrow exception: opening the \"+ New project\" panel makes the toolbar "
            "itself taller than this reserved space accounts for, so titles can still sit slightly "
            "close to the toolbar for that brief, self-dismissing state specifically - not the "
            "everyday case, but worth knowing about\n"
            "- As before, please check after refreshing and report back if anything still overlaps"
        ),
    },
    {
        "version": "5.9.7",
        "title": "Web Application automation rebuilt as a 3-stage pipeline: Feasibility Check, Generate Script, Execute & Report",
        "notes": (
            "- Automation Testing's Web Application tab is now a guided 3-stage flow instead of a "
            "single manual step-builder:\n"
            "- Feasibility Check: bring in test cases from Scout's own generated output, paste your "
            "own, or upload a .csv/.xlsx - the AI reviews each one against what this automation "
            "runner can actually do, flags which test data each one will need (username, password, "
            "order number, etc.), and calls out anything that can't be automated (CAPTCHAs, OTP "
            "codes, and similar)\n"
            "- Generate Script: turns a chosen test case into an editable step recipe and a real, "
            "downloadable Playwright Python script - built by plain deterministic code from the step "
            "list (never generated as free-form text by the AI), so the script is always valid "
            "Python. Any required test data is kept out of the script as a literal and referenced "
            "through a clearly-marked TEST_DATA section instead\n"
            "- New: Record instead of describing - opens a real, visible browser window on whichever "
            "machine is running Scout for you to click/type through live, then converts what you did "
            "into the same editable step format. This needs a real display on that machine (it works "
            "when you run Scout on your own desktop; it can't work on a headless server deployment, "
            "like the AWS setup this app was also built to support - Scout detects that and says so "
            "rather than hanging or failing silently)\n"
            "- Execute & Report: collects any real test data the script needs (kept only for the "
            "session, never written to disk in plaintext), runs on Chromium, Firefox, or WebKit, in "
            "headless or headed mode, and produces a self-contained HTML report - test description, "
            "every step with pass/fail and timing, and all screenshots embedded inline - plus a .zip "
            "with the JSON results, the HTML report, and the raw screenshots\n"
            "- Not changed in this release: the multi-series \"Coverage by category/module\" charts, "
            "and Automation Testing's Mobile Applications tab, which still works exactly as before\n"
            "- This environment can exercise the feasibility/script-generation logic and confirm the "
            "generated script is always valid Python, but - as documented elsewhere in this app - it "
            "cannot run a real headed browser session itself (missing system libraries, no permission "
            "to install them), so live recording and headed execution could not be visually verified "
            "here; they're built to the same pattern as this app's existing, working headless "
            "automation, and report a clear error rather than hang if the machine actually running "
            "Scout can't support them either"
        ),
    },
    {
        "version": "5.9.8",
        "title": "Record Script is now its own tab, and recordings must pass Feasibility Check like "
                  "any other test case",
        "notes": (
            "- Web Application automation is now a 4-tab flow: Feasibility Check, Record Script, "
            "Generate Script, Execute & Report - recording is no longer tucked inside Generate "
            "Script, it's a first-class step of its own\n"
            "- Record Script: enter a URL, click Start recording to open a real, visible browser "
            "window (needs a real display on whichever machine runs Scout, same limitation as "
            "before), click/type through the flow, then close the window - Scout converts what you "
            "did into a plain-English step summary and a raw Playwright script, both downloadable\n"
            "- A recorded flow does not go straight to script generation any more - it must first be "
            "sent to Feasibility Check (a new button on the Record tab does this), where it appears "
            "as a selectable source alongside Scout-generated, pasted, and uploaded test cases, and "
            "goes through the same AI review for what can/can't be automated and what test data it "
            "will need\n"
            "- Only after a recorded flow has been picked up in Feasibility Check does \"Use this "
            "test case in Generate Script\" become available for it - the step recipe carries over "
            "directly (no redundant re-generation), ready to download or execute\n"
            "- Not changed in this release: Execute & Report, the deterministic script-generation "
            "logic, and Automation Testing's Mobile Applications tab\n"
            "- Verified in this environment: all 4 tabs render with no errors, the recording-gating "
            "path was exercised end-to-end with a simulated recorded flow (confirms it only appears "
            "in Feasibility Check once present, and flows through to Generate Script correctly) - "
            "the actual live browser recording window still can't be opened in this sandbox (same "
            "missing display/system-library limitation noted in 5.9.7), so that specific step still "
            "needs a real desktop run to see visually"
        ),
    },
    {
        "version": "5.9.9",
        "title": "Clearer error when Record Script can't find its browser binaries",
        "notes": (
            "- If Start recording fails because this machine hasn't run Playwright's one-time "
            "browser download yet, Record Script now says so plainly and gives the exact command "
            "to run (`playwright install`), instead of showing the raw Node error dump\n"
            "- The full original error is still available underneath, in a collapsed \"Full error "
            "details\" expander, for anyone who wants to see exactly what happened\n"
            "- No behavior change for any other recording failure - those still show their real "
            "error message as before"
        ),
    },
    {
        "version": "5.10.0",
        "title": "New Environment Check tab - find and fix missing browser binaries before you hit "
                  "the error",
        "notes": (
            "- Web Application automation is now a 5-tab flow: Environment Check, Feasibility "
            "Check, Record Script, Generate Script, Execute & Report - Environment Check is the "
            "new first tab, ahead of everything else\n"
            "- Check environment: tries a real (headless) launch of Chromium, Firefox, and WebKit "
            "on whichever machine is running Scout, and shows plainly which ones are ready and "
            "which aren't - the exact same check recording and Execute & Report would themselves "
            "hit, run up front instead of discovered by trial and error\n"
            "- Install missing (...): one click runs the official `playwright install` command for "
            "just the browsers that need it, waits for it to finish, and automatically re-checks - "
            "no separate terminal step needed when it works\n"
            "- If the automatic install can't finish (no internet, a company firewall/proxy, no "
            "disk space, no permission on that machine), the real install log is shown and Scout "
            "gives the exact manual command to run instead, plus the most common reasons it might "
            "have failed\n"
            "- This directly replaces the raw Node/Playwright stack trace a user could previously "
            "only discover by clicking Start recording and having it fail\n"
            "- Verified in this environment: the check and both outcomes (all-clear, and one "
            "browser missing with the install button) render correctly with no errors, and the "
            "full 82-check regression sweep still passes - the actual browser download itself "
            "wasn't exercised here (this sandbox has no network path for it), so the very first "
            "real install should still be tried once on your own machine to confirm it end to end"
        ),
    },
    {
        "version": "5.11.0",
        "title": "Editable steps with real if/else logic, sensitive-value masking, CSV-driven "
                  "data, a persistent Recording repo, and run-from-anywhere execution",
        "notes": (
            "- Every step recipe - recorded, AI-generated, or hand-edited - now has a dedicated "
            "editor with TWO boxes: a read-only \"Original\" copy that never changes, and a "
            "separate editable working copy where you can add, change, reorder, or delete steps. "
            "\"Reset to original\" is always one click away, so editing can never lose what was "
            "actually recorded or generated\n"
            "- The step editor now supports real conditional automation logic beyond the original "
            "8 step types: set_variable (store a value for later steps to check), and if_start / "
            "if_else / if_end (run a block of steps only if a condition is true - element visible, "
            "text visible, or a variable equals something). Both the downloadable Playwright script "
            "and Scout's own execution engine implement the identical branching behavior, and the "
            "generated script is still guaranteed valid Python even if an if is left unclosed\n"
            "- Sensitive-looking test data (password, PIN, OTP, token, etc.) is masked everywhere "
            "it could appear on screen: the step editor's Value column, and any raw recorded script "
            "- which is now regex-redacted the moment recording finishes, before it's ever shown, "
            "saved to disk, or sent to the AI for normalization\n"
            "- Execute & Report can now pull test data from an uploaded CSV file instead of typing "
            "it: map each required field to a column (auto-guessed, always overridable), then either "
            "run once against a single picked row, or run once per row for full data-driven testing "
            "- the latter produces one combined zip with a summary index.html plus every row's own "
            "full HTML report and screenshots\n"
            "- Record Script now keeps a Recording repository - every recording made for a project, "
            "not just the most recent one - each with its own redacted script, a \"Send to "
            "Feasibility Check\" action, an edit-steps option once normalized, and delete\n"
            "- Every automation artifact (recordings, generated script versions, and run reports - "
            "single and batch) is now saved to the ACTIVE PROJECT's own folder (a new `automation/` "
            "subfolder alongside Scout's other per-project outputs), as real files plus a JSON "
            "index - not just kept in-session - so they survive logout/restart like everything else "
            "Scout saves per project\n"
            "- Execute & Report can now run any recorded flow that's passed Feasibility Check "
            "directly, via a picker at the top of the tab - it no longer has to be routed through "
            "Generate Script first\n"
            "- Fixed a real bug surfaced while building this: programmatically loading a URL into "
            "\"Starting URL\" from Feasibility Check or the new Execute & Report picker was being "
            "silently overwritten back to blank on the very next screen refresh, because that "
            "text box's own remembered state was winning over the new value - a known Streamlit "
            "quirk, now handled at both call sites\n"
            "- Verified in this environment: generated scripts with if/else and variables were "
            "checked for valid Python syntax across nested, unbalanced, and variable-comparison "
            "cases; the editor's masking/round-trip logic; CSV column auto-matching and mapping; "
            "the full record -> feasibility -> edit -> generate -> execute (single row and batch) "
            "path end-to-end with a real project folder, confirming persistence actually writes to "
            "disk; and the full 82-check regression sweep still passes. Not verified here (same "
            "sandbox limitation as prior rounds): actually opening a live recording browser window, "
            "and a real end-to-end browser execution of the if/else runtime logic - both need a "
            "real desktop run to see visually"
        ),
    },
    {
        "version": "5.11.1",
        "title": "Fixed: typing test data in Execute & Report could look like the loaded script "
                  "had closed",
        "notes": (
            "- Reported issue: after loading a recorded script in Execute & Report, typing "
            "values into the test data fields (e.g. username/password) made the \"ready to run\" "
            "area appear to close or minimize, blocking the run\n"
            "- Root cause: each keystroke was triggering a full page rerun, which resets browser "
            "scroll position back to the top - so the run button wasn't actually gone, just "
            "scrolled out of view repeatedly, which looked like the loaded script had collapsed\n"
            "- Fix: test data entry (manual or a picked CSV row), the browser/mode choices, and "
            "the Run button are now grouped into a single form - typing no longer causes any "
            "rerun at all; only clicking \"Run automation\" does, exactly once. If required test "
            "data is still missing at that point, a clear inline warning explains what to fill in "
            "rather than silently blocking the button\n"
            "- Verified in this environment: loading a recorded script, then typing multiple test "
            "data values back to back, keeps the script/steps/URL intact with the Run button "
            "still present and clickable throughout; submitting with missing required data shows "
            "the new warning instead of failing silently; the full 82-check regression sweep "
            "still passes. Not verified here (needs a real browser): the actual visual scroll "
            "behavior before vs. after this fix"
        ),
    },
    {
        "version": "5.11.2",
        "title": "Fixed: clicking Run automation could hide the real result behind a \"no "
                  "script loaded\" message",
        "notes": (
            "- Reported issue: clicking \"Run automation\" appeared to do nothing - the screen "
            "reverted to \"Generate a script in the Generate Script tab first...\" instead of "
            "showing what actually happened to the run\n"
            "- Root cause: Execute & Report checked \"is a script currently loaded\" before it "
            "checked \"is a run in progress or did one just finish\" - so on the specific rerun "
            "right after a run started, if that first check ever read the loaded script as "
            "momentarily empty, the run's real status (in progress, finished, or a launch error) "
            "was never shown at all, just the generic \"no script loaded\" message\n"
            "- The most common way to hit this in practice: this same click also launches a real "
            "browser via Playwright - if that browser's binaries aren't installed on the machine "
            "(the exact issue fixed for Recording back in 5.9.9), the launch fails immediately, "
            "and the resulting \"Couldn't launch chromium - playwright install chromium\" message "
            "was the one getting hidden behind the generic message instead of being shown\n"
            "- Fix: run status, a launch error, and past run results are now always checked and "
            "shown first, before the \"no script loaded\" message can ever apply - that message "
            "only appears now when there genuinely is nothing loaded to run\n"
            "- Verified in this environment: forcing the exact race condition (wiping the loaded "
            "script state at the moment a run finishes) now correctly shows the run's real "
            "outcome instead of the generic message; a full load -> fill data -> run cycle keeps "
            "the loaded script intact throughout and correctly surfaces \"Couldn't launch "
            "chromium\" in this sandbox (which has no real browser binaries installed, the same "
            "way a fresh machine that hasn't run `playwright install` would); the full 82-check "
            "regression sweep still passes. If you're seeing a launch failure rather than a full "
            "report after a run, the Environment Check tab (first tab) will confirm whether "
            "`playwright install` still needs to be run on your machine"
        ),
    },
    {
        "version": "5.11.3",
        "title": "Execute & Report now explains exactly what's (or isn't) loaded, instead of a "
                  "dead-end message",
        "notes": (
            "- Re-tested the full record -> \"Send to Feasibility Check\" -> load-in-Execute flow "
            "end-to-end in this environment with a real project, BYOK configured, and a mocked AI "
            "step-conversion call, and it completed correctly: the recording's steps and URL both "
            "carried through to Execute & Report with no error - so this exact path is confirmed "
            "working as designed here\n"
            "- Since some users are still seeing \"Generate a script...\" after loading a recorded "
            "script, Execute & Report now shows an expandable \"Why am I seeing this?\" panel "
            "alongside that message with the literal current state: how many steps are loaded, "
            "what starting URL is loaded, and (if any) how many of your project's recordings are "
            "ready to load - so this is now self-diagnosing instead of a dead end\n"
            "- If you still hit this: open that new panel, and check the version number in the "
            "footer reads 5.11.3 - an old browser tab or a `streamlit run` process that hasn't "
            "been restarted since a recent update can keep running stale code that looks like the "
            "same bug even after a fix\n"
            "- Verified in this environment: the diagnostic panel renders correctly with accurate "
            "counts in a forced no-script state; the full record -> convert -> load flow (with a "
            "mocked AI call standing in for a real BYOK request) carries steps and the starting "
            "URL through with no error; the full 82-check regression sweep still passes"
        ),
    },
    {
        "version": "5.12.0",
        "title": "Web Automation Testing now walks you forward automatically - Record, then "
                  "Feasibility, then Generate, then Execute",
        "notes": (
            "- The 5 stages (Environment Check, Feasibility Check, Record Script, Generate "
            "Script, Execute & Report) are no longer independent tabs you have to click over to "
            "yourself - they're now one guided pipeline. Finishing a stage jumps you straight "
            "into the next one, already set up with what you just did\n"
            "- Record Script: once a recording is converted (\"➕ Send to Feasibility "
            "Check\"), you're taken straight to Feasibility Check with \"Recorded script(s)\" "
            "already selected as the source - just pick it and run the check. Any recording "
            "that's ready also now has a \"▶️ Skip straight to Execute & Report\" "
            "button for when you want to just run it, no check needed\n"
            "- Feasibility Check: clicking \"Use this test case in Generate Script\" now takes "
            "you there directly with the steps and starting URL already loaded, instead of just "
            "telling you to go click that tab yourself\n"
            "- Generate Script: once a script has a starting URL, a new \"▶️ Go to "
            "Execute & Report\" button takes you to the run screen with everything already in "
            "place\n"
            "- Under the hood this replaced independent tabs (which all silently re-ran on every "
            "single interaction anywhere in the module) with a single active stage at a time - "
            "besides enabling the jump-forward buttons above, this removes a whole class of "
            "stale-widget-state bugs from stages needlessly re-rendering behind the scenes\n"
            "- Verified in this environment: the complete pipeline end-to-end - record a script, "
            "convert it, land on Feasibility Check with the right source pre-picked, run the "
            "check, jump to Generate Script with steps/URL intact, jump to Execute & Report and "
            "see \"Ready to run\" with no gate message - plus the direct Record-to-Execute "
            "shortcut button; the full 82-check regression sweep still passes"
        ),
    },
    {
        "version": "5.13.0",
        "title": "New AI Provider option: Local LLM (Ollama) - keep sensitive documents off the "
                  "public internet entirely",
        "notes": (
            "- Settings > AI Provider (BYOK) now offers \"Local LLM (Ollama)\" alongside "
            "Anthropic/OpenAI/Gemini/a custom endpoint - point it at an Ollama server (on this "
            "machine, or a shared one your team runs) and every AI-using module (Generate "
            "Testcase, Mind Map, AI vs Human, Web/Mobile Automation, Chaos, Performance, API "
            "Testing) uses it exactly like any other provider, no separate setup per module\n"
            "- Choosing it runs an immediate environment feasibility check: is the server "
            "reachable, which models are already pulled, and does this machine's RAM/disk look "
            "sufficient for the selected model (rule-of-thumb estimate, shown before anything "
            "downloads)\n"
            "- Nothing installs or downloads without an explicit click: a checkbox names exactly "
            "what will happen (the model being pulled, or - on macOS/Linux only - the exact "
            "install command) before a button to proceed appears; every one of these consent "
            "actions is written to the Activity Log. Windows always gets a direct download link "
            "instead of an unattended install attempt\n"
            "- The setup screen is explicit that \"this machine\" means wherever Scout's own "
            "server process runs, not the browser/laptop viewing the page - if Scout is centrally "
            "hosted (e.g. the AWS deployment in DEPLOY_AWS.md), real network isolation means "
            "pointing this at a separate machine your team runs Ollama on, not relying on the "
            "in-browser install button for a shared server nobody has a terminal open on\n"
            "- Also delivered: Scout_AI_Data_Privacy_Governance.docx - a plain-language breakdown "
            "of exactly what data leaves the organization today (full source-document text and "
            "images, for Requirement Extraction/Mind Map/Test Case Generation specifically - "
            "confirmed by tracing every call site through the shared ai_client.py), what each "
            "provider's current policy says happens to it, and prioritized recommendations, this "
            "local-model option being one of them\n"
            "- Verified in this environment: selecting the new provider renders with no exception "
            "with no Ollama server actually present (the common first-run state), fails closed "
            "with a clear message rather than crashing, and the full regression sweep (now 88 "
            "checks) passes"
        ),
    },
]


def seed_default_releases():
    if auth.release_notes_exist():
        for r in DEFAULT_RELEASES:
            _ensure_release_seeded(r)
        return
    for r in DEFAULT_RELEASES:
        auth.create_release_note(r["version"], r["notes"], "system", title=r["title"])


def _ensure_release_seeded(r):
    """For installs that already have release notes (i.e. every run after the very first),
    seed_default_releases() above is normally a no-op. This adds any DEFAULT_RELEASES entry
    that isn't in the DB yet by version number, so shipping a new default entry here (as part
    of a future Scout update) reaches installs that were already past their first run."""
    existing_versions = {row["version"] for row in auth.list_release_notes()}
    if r["version"] not in existing_versions:
        auth.create_release_note(r["version"], r["notes"], "system", title=r["title"])


def render_releases_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F4C6 Releases</div>', unsafe_allow_html=True)
    seed_default_releases()

    if st.session_state["auth_role"] == "admin":
        with st.expander("Add a release entry"):
            st.caption("Add one of these for every new build/release that ships.")
            with st.form("release_form", clear_on_submit=True):
                version = st.text_input("Version (e.g. 3.1.0)")
                title = st.text_input("Title")
                notes = st.text_area("What's new", height=140,
                                      placeholder="- Added X\n- Fixed Y\n- Improved Z")
                submitted = st.form_submit_button("Add release", type="primary")
                if submitted:
                    if not version.strip() or not notes.strip():
                        st.error("Version and notes are required.")
                    else:
                        auth.create_release_note(version.strip(), notes.strip(),
                                                  st.session_state["auth_email"], title=title.strip())
                        auth.log_event(st.session_state["auth_email"], "release_note_added",
                                        st.session_state["auth_email"], version.strip())
                        st.success("Added.")
                        st.rerun()
        st.divider()

    releases = auth.list_release_notes()
    if not releases:
        st.caption("No release notes yet.")
        return

    for r in releases:
        with st.container(border=True):
            header = f"v{r['version']}" + (f" - {r['title']}" if r.get("title") else "")
            st.markdown(f"**{header}**")
            st.caption(r["release_date"] + (f" · added by {r['added_by']}" if r.get("added_by") not in (None, "system") else ""))
            for line in (r["notes"] or "").splitlines():
                line = line.strip()
                if line.startswith("- "):
                    st.write(f"• {line[2:]}")
                elif line:
                    st.write(line)
