# Scout

A local GUI application (runs in your browser via Streamlit) that turns requirement documents,
diagrams/Figma screenshots, and source code into a knowledge graph, a requirement-level
traceability matrix, and categorized, exportable test cases.

## What it does

- **Project folders**: pick a base output folder, then give each run a project name; every
  export, version log, and history is kept in its own subfolder, since multiple projects' files
  get uploaded here over time. The exact save path is always shown on screen.
- **Load previous outputs**: pick an earlier export from that project's folder (or upload one
  from anywhere) to reload its test cases, traceability matrix, and knowledge graph back into
  the app.
- **Seven labeled upload zones** with icons: Business requirement doc, Functional requirement doc,
  Technical requirement doc, Figma (exported screens), Architecture diagram, Sequence diagram, and
  Source code (any language — Java, Node/JS, Python, COBOL, SAP ABAP, JCL, SQL, etc.). Word, PDF,
  Excel/CSV, and images are all parsed directly; anything else is read as plain text. Each file is
  tagged with the category you dropped it under, so the model knows each source's role.
- **Knowledge graph**: optionally have the model extract a graph of key entities (modules, roles,
  screens, data, business rules, systems) and their relationships, shown in its own tab as a
  resizable interactive diagram (drag the bottom-right corner), plus saved to your project folder
  and downloadable as a standalone HTML file or raw Mermaid source.
- **Traceability matrix**: optionally have the model parse the uploaded requirement documents into
  unique, atomic requirements (REQ-001, REQ-002, ...), then map each one to the test case IDs that
  verify it, with a coverage percentage and a filter for uncovered requirements. Shown in its own
  tab (separate from both the knowledge graph and the test cases), saved to your project folder,
  downloadable as CSV, and included as a sheet in the exported workbook.
- **Test case generation**: either use the default mode (pick categories + an approximate count
  per category) or switch to a custom prompt to describe exactly what you want (specific counts,
  focus areas, modules). Categories: Functional, Positive/Happy Flow, Negative, Regression (Full
  Suite), UI/UX, Boundary Value, Edge Scenarios, and a Quick Smoke/Regression suite.
- **World-standard test case columns**: Test Case ID, Module, Title, Preconditions, Steps, Test
  Data, Expected Result, Actual Result, Status, Priority, Severity, Automation Status,
  Screenshot/Evidence, Defect ID, Remarks, Executed By, Execution Date, Source Reference — matching
  the fields used in common test-management tools (TestRail/Zephyr/qTest-style trackers). Only the
  design-time fields (up through Priority/Severity/Automation Status) are AI-generated; the
  execution-time fields are left blank for the tester to fill in.
- Export everything to a versioned `.xlsx` workbook (Summary Dashboard, ReadMe/Version History, one
  sheet per category, plus Traceability Matrix and Knowledge Graph sheets). Every export is a new
  file (`v1.0`, `v1.1`, ...) in that project's folder — nothing is overwritten, so it becomes a
  running version history.

## Login and access control

Scout now requires an approved account before anyone can use it.

- **Two fixed Admins**: the Admin role is hardcoded to exactly two emails, in `auth.py`'s
  `ADMIN_EMAILS` — `mosaj.gohar@skillquotientgroup.com` and `mosajgohar@gmail.com` — no one else
  can ever hold the Admin role. The Gmail address is a deliberate, named exception to the
  corporate-email rule below; it's only exempt because it's one of these two fixed identities,
  not a general Gmail allowance. Until a given Admin email has a password set, an **"Admin
  setup"** tab appears next to Log in/Register letting you (or the other admin) create it — this
  doesn't block logins for whichever admin (or approved user) already has an account.
- **Everyone else registers**: new users fill in full name, a corporate email, a password, company
  name, phone number (with country code), their role/persona (e.g. "QA Engineer", "Business
  Analyst"), and their purpose for using the app - as two separate fields. Every field on both
  the registration and login forms is required. Registrations start in `pending` status and
  can't log in yet.
- **Corporate email only**: registration blocks common free/personal providers (Gmail, Yahoo,
  Outlook/Hotmail, iCloud, AOL, ProtonMail, Zoho, Yandex, Rediffmail, QQ/163/126, and similar).
  Any other domain is accepted — there's no strict company allowlist.
  Add or remove domains in `auth.py`'s `FREE_EMAIL_DOMAINS` set.
- **Password policy**: at least 10 characters, with a lowercase letter, an uppercase letter, a
  digit, and a special character.
- **Admin approval required**: either Admin can approve or reject a pending registration, from
  the Admin Panel (visible only to Admins, via a "Navigate" switch in the sidebar). Approved
  users can then log in and use the full Scout app; rejected users are told to contact their
  admin. Pending/rejected accounts cannot access any part of the app beyond the login screen.
- **Roles**: `admin` (either of the two fixed accounts — sees the Admin Panel plus the full app)
  and `user` (sees only the Scout app itself, no admin functions).
- **Login lockout**: 5 failed password attempts locks that account out for 15 minutes, as basic
  brute-force protection.
- **Idle auto-logout**: after 30 minutes of inactivity, Scout signs you out automatically and
  shows a message on the login screen. A small hidden timer refreshes the page every 3 minutes
  while you're logged in so this is enforced even if you just leave the tab open (it's paused
  while a generation is actively running, so a long AI call is never interrupted).
- **48-hour first-login window**: once approved, a user has 48 hours to complete their first
  login. If that window passes before they log in, the account automatically reverts to
  `pending` and needs to be approved again (a fresh approval email goes out when that happens).
  This only applies to the *first* login — once completed, later logins are never time-limited.
- **Feature access matrix**: when approving a registration, an Admin checks which features that
  user gets — Test Case Generation, Knowledge Graph, Traceability Matrix, and API Testing (a
  placeholder for a future module; toggling it has no effect yet). Steps 4/5/6 and the results
  tabs only show what that user was granted; admins always see everything. This is editable per
  user afterwards from **Admin Panel → Approvals & Users**.
- **Activity log**: **Admin Panel → Activity Log** records every registration, approval,
  rejection, login (success/failure/lockout), logout, idle timeout, and expired-approval event,
  filterable by action and downloadable as CSV.
- **Session isolation**: logging out (manually or via idle timeout) fully clears the browser
  session, so test cases / knowledge graphs / traceability matrices generated under one login
  never bleed into the next login on the same browser tab.
- **Admin Panel modules**: Approvals, All Users (searchable, 10 rows/page with pagination),
  User Administration, User Entitlements, Activity Log, and Email settings - each its own tab.
- **User Administration**: search-and-select a user, then deactivate (blocks login; reversible
  via Reactivate) or permanently delete them (requires a confirmation checkbox first). Either
  action takes effect immediately, even for an already-open browser session - Scout re-checks
  account status on every rerun and force-logs-out anyone who's been deactivated, deleted, or
  reverted to pending. Admin accounts can never be deactivated or deleted (enforced in `auth.py`,
  not just hidden in the UI).
- **User Entitlements**: search-and-select a user, then add or remove any of the four features at
  any time - not just at initial approval - as an ongoing operational/administrative control.

### Approval emails (SMTP)

When the Admin approves or rejects a registration, Scout tries to send that user an email. Until
SMTP is configured, these sends silently no-op with a message in the Admin Panel — nothing else
breaks. Configure it either:

- **In-app**: Admin Panel → "Email settings" → fill in SMTP host/port/username/password/from
  address. Saved to `~/.scout/email_config.json` (outside any shared project folder).
- **Via environment variables** (useful if you'll host this for a team and want secrets managed
  by your host rather than typed into the UI): `SCOUT_SMTP_HOST`, `SCOUT_SMTP_PORT`,
  `SCOUT_SMTP_USER`, `SCOUT_SMTP_PASSWORD`, `SCOUT_SMTP_FROM`, `SCOUT_SMTP_USE_TLS` (`true`/`false`).
  Env vars take priority over the saved file.

For Gmail/Google Workspace, use an **App Password** (not your normal password) with host
`smtp.gmail.com`, port `587`.

Two emails go to a registering user: one right when they submit ("registration received"), and
one when an Admin approves them ("you're approved, here's how to log in"). Both templates are in
`app.py` (`REG_RECEIVED_EMAIL_TEMPLATE`, `APPROVED_EMAIL_TEMPLATE`) as plain, easily-edited
strings — the approval email currently points to `abc.com` as a placeholder login URL; update
`LOGIN_URL_PLACEHOLDER` in `app.py` once this is hosted somewhere real.

### Where credentials are stored, and hosting this for a team later

User accounts and password hashes (bcrypt, never plaintext) live in a local SQLite database at
`~/.scout/scout_users.db` — deliberately outside this project folder, since that folder might be
shared with clients/vendors or live in a synced drive. This setup is appropriate for one person
running Scout locally. If you later host it so a team can reach it over a network, add: HTTPS/TLS
(e.g. a reverse proxy like nginx/Caddy, or a host that terminates TLS for you), a real secrets
manager or host-injected environment variables instead of the local `email_config.json`, network-
level rate limiting (in addition to this app's login lockout), and a proper multi-user database
(e.g. Postgres) in place of the local SQLite file if several people will use it at once.

## Navigation and dashboards

The left sidebar is grouped into sections:

- **AI Powered Quality**: Generate Testcase (the core flow described above) plus roadmap
  placeholders for API Testing, Performance Testing, Automation Testing, and Chaos Testing -
  these show a "coming soon" page for now, no module exists yet.
- **Operations → Dashboard**: role-aware. Admins see registrations broken down by company and by
  persona/role (bar charts), plus overall product usage (uploads, knowledge graphs, traceability
  matrices, test case sets generated) across everyone. Users see only their own counts: files
  uploaded by document type, and how many knowledge graphs/traceability matrices/test case sets
  they've generated.
- **Administration** (Admins only): the full Admin Panel - Approvals, All Users (searchable,
  paginated), User Administration (deactivate/reactivate/delete), User Entitlements (grant/revoke
  features, plus approve/reject access requests), Activity Log, and Email settings.
- **Configuration → Settings**: pick your AI provider (Anthropic/OpenAI), paste your API key, and
  choose a model. This replaces the old always-visible sidebar block - your choice is kept for
  the rest of your session (never written to disk, never cached, cleared on logout) and used
  automatically by Generate Testcase.

### Requesting feature access

If a step (Knowledge Graph, Traceability Matrix, or Test Case Generation) isn't enabled for your
account, you'll see a **"Request access"** button right there instead of just being told to
contact your admin. Clicking it files a request an Admin can approve or reject from
**Administration → User Entitlements → Pending access requests**. Once approved, it's enabled
for you automatically the next time you refresh the browser - no re-login needed.

## Setup (one time)

1. Install Python 3.10 or newer if you don't already have it: https://www.python.org/downloads/
2. Open a terminal in this folder and create a virtual environment (recommended):
   ```
   python3 -m venv venv
   source venv/bin/activate        # on Windows: venv\Scripts\activate
   ```
3. Install dependencies:
   ```
   pip install -r requirements.txt
   ```
4. One-time only, to enable **Automation Testing's Web Application** tab (browser automation over
   Playwright): also run
   ```
   playwright install chromium
   ```
   This downloads the actual Chromium browser binary that Playwright drives - the pip package
   alone isn't enough. On Linux you may also need `playwright install-deps`. Every other module
   (including Chaos Testing, Performance Testing, and the Mobile Applications tab below) works
   without this step.
5. To use the **Locust** engine option in Performance Testing: nothing extra to install - it's
   already in requirements.txt, and Scout runs it headlessly via the CLI in a subprocess.
6. To use **Automation Testing's Mobile Applications** tab: create a free/paid account with
   [BrowserStack App Automate](https://www.browserstack.com/app-automate) or
   [LambdaTest App Automation](https://www.lambdatest.com/app-automation), then enter your
   username and access key on the Mobile Applications tab itself (Scout stores it locally in
   `~/.scout`, the same place as its other integration credentials). No local emulator or Appium
   server needed - Scout talks to the device cloud directly over the network.
7. Get an API key for whichever provider you want to use (BYOK — bring your own key):
   - Anthropic (Claude): https://console.anthropic.com → API Keys. Requires the Developer role
     or higher in your workspace; a "User" role cannot create keys — ask your org admin.
   - OpenAI (GPT): https://platform.openai.com/api-keys
   Either key is separate from any consumer subscription (claude.ai / ChatGPT) and is billed
   per use — check current pricing on the provider's site.

## Running the app

```
python3 -m streamlit run app.py
```

Your browser will open automatically to `http://localhost:8501`. The first time either Admin
email logs in, use the "Admin setup" tab to set its password (see "Login and access control"
above); after that, log in or register as normal. Once logged in, pick your AI provider
(Anthropic or OpenAI) in the sidebar and paste the matching API key. In the main panel, pick a
save folder and project name, upload files, choose what to generate, and click **Generate**.

The app runs entirely on your machine. Your API key is only sent to the provider you selected
(Anthropic or OpenAI) to generate content — it is never stored anywhere except your local browser
session.

## Known limitations (v1)

- **Figma**: there's no live OAuth connection to the Figma API in this version (that requires
  registering an app with Figma and a token-exchange flow). Instead, export the relevant frames
  as PNG/PDF and upload those images, and/or paste the Figma share link for reference.
- **Very large files**: each uploaded file is truncated to roughly 20,000 characters of extracted
  text to keep requests fast and within context limits. For very large specs, split into smaller
  files or paste the most relevant sections into the "additional context" box.
- **Mainframe/SAP formats**: COBOL, JCL, and ABAP files are read as plain text (there's no
  specialized parser), which works well for the model to reason about but doesn't do deep static
  analysis (e.g. call-graph extraction).
- **Excel sheet-name rules**: worksheet names can't contain `[ ] : * ? / \` or exceed 31
  characters. Scout automatically sanitizes and de-duplicates sheet titles (e.g. "UI/UX" becomes
  "UI-UX") so exports never fail on this, but the sheet tab name may differ slightly in punctuation
  from the category name you see on screen.
- Generated test cases are a strong first draft — have a QA lead review before treating them as
  a final, signed-off suite.

## v2.0.0 additions

- **Versioning policy** - bump the patch (rightmost) number for small changes, the minor (middle)
  number for a meaningfully reworked feature, and the major (leftmost) number whenever a brand-new
  module/feature ships (this release: Book-a-demo, real-provider billing connection).
- **Survey rebuilt** - Admins can now amend the actual question set (add/remove/edit questions,
  toggle required/screenshot/contact opt-in) under Survey → Manage form, and are the only ones who
  can view or download responses (Survey → Responses). Users only see the fill-in-and-submit form,
  which now includes an optional screenshot attachment and a "contact me" opt-in.
- **Book an appointment** - a link at the bottom of the pre-login screen opens a public lead form
  (name, company, phone, role, demo interest, preferred date) with no account needed; Admins review
  submissions under Admin Panel → Demo Requests (view, filter status, download CSV).
- **Billing: real provider spend (optional)** - Admins can paste an organization **Admin API key**
  (Anthropic and/or OpenAI - a separate, elevated credential from the BYOK key used for generation)
  to fetch actual provider-reported spend alongside Scout's own token-based estimate. Requires an
  Admin-level key most individual BYOK users won't have; falls back to the estimate if not set.
- **Layout/UX**: Upload source materials now fit on a single row with clearer icons; Knowledge
  graph / Traceability matrix / Test case settings sit side by side; test-case count uses a +/−
  stepper (no upper cap) plus a new "Let Scout decide the count" option; save-folder / load-
  previous-export controls sit on one row; the post-login banner reuses the exact login-screen
  icon; the logout message now appears at the very top of the page; the login/register card sits
  higher with less empty space; the sidebar's "Request activation" control now lives inside the
  same tile as its feature button instead of floating below it.

## v1.1.0 additions

- **Bug Reporting** (sidebar, Operations) — any user can log a bug (summary, area, severity,
  description); Admins see and triage every report (status: open/in progress/resolved/closed, plus
  notes) in the same page, users see their own report history and status.
- **Billing** (sidebar, Operations) — an AWS-style view of plan/seats plus estimated AI usage cost.
  Every AI call (knowledge graph, traceability requirement extraction, test case generation) now
  logs its token usage, converted to an estimated USD cost via a rate card in `auth.py`
  (`MODEL_RATE_CARD`). These are aggregated estimates from public pricing, **not** a live invoice —
  cross-check against Anthropic/OpenAI's own billing dashboards before relying on them financially.
- **Summary reports** — every completed generation run (test cases / KG / traceability matrix) is
  saved as a summary report and shown on the user's Dashboard ("Recent summary reports"); Admins see
  everyone's. If SMTP email is configured (Admin Panel → Email settings), the same summary is also
  emailed to the user's registered address.
- **3-strikes lockout** — 3 consecutive failed logins fully deactivates the account (not a timer),
  with a dedicated "Accounts deactivated by failed logins" list in Admin Panel → User Administration
  for one-click reactivation. Admin accounts are exempt.
- **User Administration & User Entitlements as tables** — both are now searchable, paginated
  (10/page) tables. User Administration lets an Admin tick Select on one or more rows, then
  Deactivate / Reactivate / Delete selected. User Entitlements is an editable grid — one row per
  user, one checkbox column per feature — edit any cell then click **Update features**.
- **Sidebar entitlement status** — every "AI Powered Quality" item shows **Active** (green) or
  **Inactive** (gray) under it. Inactive items are disabled and show a **Request activation**
  button that files a request straight to the Admin's Entitlements queue.
- **Feature set expanded** — the entitlement matrix now covers all 7 product areas: Test Case
  Generation, Knowledge Graph, Traceability Matrix, API/Performance/Automation/Chaos Testing (the
  latter four are placeholder pages until those modules ship, but are already toggleable so access
  can be pre-provisioned).
- **Survey / Google Drive** (sidebar, Configuration) — an in-app feedback form (rating, would-
  recommend, free text) always saved inside Scout; Admins can additionally connect a Google Sheet
  (refresh-token based OAuth, since Scout has no public redirect URL — see the in-page "How to
  connect" instructions) so every response is mirrored there too.
- **Jira Integration** (sidebar, Configuration) — connect a Jira Cloud site (URL, email, API
  token, project key) directly from the page. Once connected: **push** selected generated test
  cases as Jira issues (Task/Bug/Story), and **pull** existing tickets in via JQL to reference
  while generating test cases.
- **UI polish** — light-amber sidebar, light-blue banner with subtle decorative dots (no gap above
  it), "Welcome, {name}" / role / login time in the sidebar identity block, version number
  (`v1.1.0`) and "by Mohammad Mosaj Gohar" centered at the bottom of the screen.
- **Modularized codebase** — `app.py` is now the orchestrator (auth gate, sidebar, nav routing,
  and the core upload/KG/traceability/test-case generation flow). Five pages were split into their
  own files: `ui_theme.py` (CSS/theme), `admin_panel.py`, `dashboard.py`, `billing.py`, `bugs.py`,
  plus two new integration modules, `survey.py` (+ `gdrive.py` for the Sheets calls) and
  `jira_integration.py`. `auth.py` remains the single auth/user-management/data module they all
  import. It's still one Streamlit app, started the same way (`streamlit run app.py`).

## Folder contents

- `app.py` — the application orchestrator: auth gate, sidebar/nav, and the core upload → knowledge
  graph → traceability matrix → test case generation flow
- `auth.py` — registration, admin approval, login, lockout, entitlements, billing/usage tracking,
  bug reports, summary reports, survey responses, Jira/Google Drive config, and SMTP email logic
- `ui_theme.py` — CSS/theme constants and the post-login banner renderer
- `admin_panel.py` — Approvals, All Users, User Administration, User Entitlements, Activity Log,
  Email settings
- `dashboard.py` — admin/user usage dashboards + recent summary reports
- `billing.py` — estimated AI usage cost + plan/seats view
- `bugs.py` — bug reporting form + admin triage view
- `survey.py` / `gdrive.py` — feedback survey + Google Sheets mirroring
- `jira_integration.py` — Jira Cloud connection, push test cases as issues, pull tickets in
- `requirements.txt` — Python dependencies
- `generated_outputs/` — default base output folder (created automatically); each project gets its
  own subfolder here with versioned `.xlsx` files, `version_state.json` (internal version counter),
  and `version_log.csv` (a human-readable history of every export)
