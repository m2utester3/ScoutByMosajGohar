"""Architecture module for Scout: an admin-only, living reference page describing the system from
an architect's perspective - technology stack, security posture, and how/where it's deployed, with
diagrams. Split out of app.py like every other feature module; imported and called from app.py's
nav router, and only reachable there when auth_role == "admin" (see app.py's nav_choice dispatch).

Every fact below is grounded in this codebase and its deployment collateral (Dockerfile,
DEPLOY_AWS.md, db_backend.py, requirements.txt) rather than invented - where something is a
recommended/available path that hasn't been exercised against live infrastructure in this
environment, that is stated explicitly rather than glossed over."""
import streamlit as st
import streamlit.components.v1 as components

import auth


def _mermaid(code, height=360):
    html = f"""
    <div style="resize:both; overflow:auto; border:1px solid #E2E8F0; border-radius:8px;
                padding:12px; width:100%; height:{height}px; min-width:320px; min-height:220px;
                background:#fff;">
      <div class="mermaid">{code}</div>
    </div>
    <div style="font-size:11px; color:#8a8a8a; margin-top:4px;">Drag the bottom-right corner to resize.</div>
    <script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>
    <script>mermaid.initialize({{startOnLoad:true, theme:'neutral', securityLevel:'loose'}});</script>
    """
    components.html(html, height=height + 40, scrolling=True)


TECH_STACK = [
    ("Frontend / UI", "Streamlit (Python) with a custom design system (ui_theme.py) - no separate "
                       "JS frontend framework; the UI is server-rendered Python."),
    ("Application server", "Streamlit's built-in server (Tornado-based), listening on port 8501. "
                            "In production this sits behind a managed HTTPS endpoint - App Runner's "
                            "own load balancer, or an Application Load Balancer in front of ECS."),
    ("Web / ingress layer", "AWS App Runner's managed HTTPS ingress (recommended path) or an "
                             "Application Load Balancer for ECS Fargate - either way, TLS "
                             "termination happens here, not in the Streamlit process itself."),
    ("Language / runtime", "Python 3.11 (the production Docker image is python:3.11-slim)."),
    ("Database", "SQLite by default (a local file, zero config) - and, when a DATABASE_URL "
                 "environment variable is set, Postgres (e.g. Amazon RDS) via a pluggable backend "
                 "(db_backend.py) that both auth.py and every other module use unchanged."),
    ("AI / LLM providers (BYOK)", "Anthropic Claude, OpenAI GPT, Google Gemini, or any "
                                   "OpenAI-compatible endpoint (Together.ai, Groq, Azure OpenAI, a "
                                   "self-hosted server) - each user supplies their own API key, held "
                                   "only in in-memory session state and wiped on logout."),
    ("Background processing", "In-process background threads (bg_jobs.py) for long-running "
                               "generation/automation jobs, polled from the user's own Streamlit "
                               "session - not a separate task queue/worker service."),
    ("Automation & testing engines", "Playwright (web automation, Chromium), Appium "
                                      "(mobile, via BrowserStack/LambdaTest device clouds), and "
                                      "Locust (load/performance testing, run headlessly as a "
                                      "subprocess)."),
    ("Authentication & access control", "bcrypt password hashing; self-registration with admin "
                                         "approval; per-user feature entitlement matrix; org "
                                         "super-user role; account lockout after 3 failed logins; "
                                         "30-minute idle session timeout; full activity/audit log."),
    ("Email", "SMTP (configurable host/port/credentials), sending both HTML (welcome, "
              "password-reset) and plain-text (registration, summary-report) messages."),
    ("Integrations", "Jira (push/pull of generated test cases), Google Drive (OAuth, survey export)."),
    ("Containerization", "Docker, Debian slim base image, health-checked via /_stcore/health."),
    ("Reference cloud deployment", "AWS App Runner (recommended) or ECS Fargate, RDS for "
                                    "PostgreSQL, Secrets Manager, ECR, a VPC connector/ALB - see "
                                    "\"Deployment\" below for what's been verified vs. what's only "
                                    "been written and locally reviewed."),
]

SECURITY_NOTES = [
    "**Passwords** are bcrypt-hashed and never stored, logged, or emailed in plaintext.",
    "**BYOK API keys** (Anthropic/OpenAI/Gemini/etc.) are never written to disk - they live only in "
    "the user's in-memory Streamlit session state for that session and are wiped on logout.",
    "**Application secrets** (SMTP credentials, database password, Jira token) are designed to be "
    "read from environment variables in production, sourced from a cloud secret manager (AWS "
    "Secrets Manager, per the reference AWS deployment) rather than hardcoded or committed to git.",
    "**Access control** is layered: two fixed global Admin identities, a per-user feature "
    "entitlement matrix (self-service request + admin approval), and an organization super-user "
    "role that an admin grants at approval time or later - each layer is enforced at the point "
    "data is read (e.g. list_visible_projects()), not just hidden in the UI.",
    "**Multi-tenant data isolation** - every organization (a user's email domain) and every Project "
    "within it has its own Scout-managed storage path; users can no longer type an arbitrary "
    "folder path, which closes the isolation gap that existed before the Project system.",
    "**Self-service password reset** is capped at 2 requests per calendar day per account (OTP "
    "email, 10-minute expiry, locks out after 5 wrong attempts); Admins can reset any user's "
    "password directly with no cap, for legitimate support cases.",
    "**Full audit trail** - registrations, approvals/rejections, logins/logouts, lockouts, feature "
    "requests, and password resets are all written to an activity log Admins can search and export.",
    "**Encryption in transit** - HTTPS is terminated at the load balancer/App Runner ingress in "
    "front of the app, not by the Streamlit process itself; the RDS connection should also enforce "
    "SSL (most managed Postgres services allow unencrypted connections unless you explicitly "
    "require SSL - worth confirming this is turned on).",
]

COMPONENT_DIAGRAM = """
flowchart LR
    U["User's Browser"] -->|"HTTPS"| APP["Streamlit App Server\\n(app.py + feature modules)"]
    APP --> AUTHM["auth.py\\nUsers · Entitlements · Projects · Audit Log"]
    AUTHM --> DB[("SQLite file\\n(default) or Postgres\\nvia DATABASE_URL")]
    APP --> AI["BYOK AI Providers\\nAnthropic / OpenAI / Gemini / Other"]
    APP --> SMTP["SMTP Server\\nRegistration · Approval · Password-reset emails"]
    APP --> JIRA["Jira API"]
    APP --> GDRIVE["Google Drive API"]
    APP --> BG["Background Job Threads\\n(bg_jobs.py)"]
    APP --> FILES[("Project Storage\\nper-organization / per-project folders")]
"""

DEPLOYMENT_DIAGRAM = """
flowchart TB
    DNS["Custom Domain\\n(Route 53, optional)"] --> LB["App Runner HTTPS Endpoint\\n(or an Application Load Balancer)"]
    LB --> SVC["App Runner Service\\nor ECS Fargate Task\\nScout container : 8501"]
    SVC -->|"VPC Connector"| RDS[("RDS PostgreSQL\\nprivate subnet")]
    SVC --> SM["AWS Secrets Manager\\nDB URL · SMTP · API keys"]
    ECR["Amazon ECR\\nscout-app image"] --> SVC
    SVC --> LOGS["CloudWatch Logs\\n(auth.log_event + app logs)"]
"""


def render_architecture_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F3DB️ Architecture</div>',
                unsafe_allow_html=True)
    st.caption("Visible to Admin accounts only. A living reference of how Scout is built and "
               "deployed - kept in sync with the actual codebase and deployment collateral "
               "(Dockerfile, DEPLOY_AWS.md, db_backend.py), not a separate design doc that can "
               "drift out of date.")

    tab_overview, tab_stack, tab_security, tab_deploy, tab_diagrams = st.tabs([
        "Overview", "Technology Stack", "Security", "Deployment", "Diagrams",
    ])

    with tab_overview:
        st.markdown('<div class="tcs-section">Architecture overview</div>', unsafe_allow_html=True)
        st.markdown(
            "Scout is a single, modular **Streamlit application** - one Python process that "
            "renders the entire UI server-side and keeps each logged-in user's working state "
            "(uploaded files, generated test cases, BYOK keys) in that process's memory for the "
            "duration of their session. There is no separate REST API layer and no separate "
            "single-page-app frontend to build or deploy independently: the Python code in "
            "app.py and its feature modules (auth.py, admin_panel.py, dashboard.py, "
            "api_testing.py, automation.py, chaos.py, perf_testing.py, pentest.py, and so on) "
            "*is* both the backend logic and the UI."
        )
        st.markdown(
            "From an architect's perspective this is a deliberate, pragmatic trade-off: it "
            "minimizes moving parts for an internal enterprise tool with a small-to-moderate "
            "user base, at the cost of two well-understood limits that are documented rather "
            "than hidden. First, Streamlit holds session state in the memory of whichever server "
            "process handled that user's connection, so running more than one instance requires "
            "either sticky sessions (session affinity) at the load balancer or moving session "
            "state out of the process entirely - neither is done today, so production deployments "
            "should stay at one running instance until that changes. Second, all persistent data "
            "(users, entitlements, projects, audit log) originally lived in a local SQLite file; "
            "that data-access layer has since been made pluggable (db_backend.py) so the exact "
            "same code can run against Postgres/RDS instead, without touching the ~76 call sites "
            "in auth.py that read and write it."
        )
        st.markdown(
            "Isolation is enforced at the data-access layer, not just in the UI: every "
            "organization (derived from a user's email domain) and every Project within it maps "
            "to a Scout-managed storage path, and the functions that list what a given user is "
            "allowed to see (list_visible_projects) are the single chokepoint every page goes "
            "through - so a UI bug elsewhere can't accidentally expose another organization's data."
        )

    with tab_stack:
        st.markdown('<div class="tcs-section">Technology stack</div>', unsafe_allow_html=True)
        for layer, desc in TECH_STACK:
            st.markdown(f"**{layer}**")
            st.caption(desc)

    with tab_security:
        st.markdown('<div class="tcs-section">Security posture</div>', unsafe_allow_html=True)
        for note in SECURITY_NOTES:
            st.markdown(f"- {note}")
        st.info("This reflects the current codebase. It is not a substitute for a formal security "
                "review before handling sensitive production data at scale.")

    with tab_deploy:
        st.markdown('<div class="tcs-section">Where and how Scout is deployed</div>',
                    unsafe_allow_html=True)
        st.markdown(
            "**Default / local mode.** Out of the box, Scout runs as a single process "
            "(`streamlit run app.py`) with all state - the SQLite database, generated project "
            "files, Jira/Google OAuth config - on the local disk of whatever machine runs it, "
            "under `~/.scout`. This is the simplest path for a single machine or a small pilot, "
            "but that local disk is lost if the machine/container is ever replaced."
        )
        st.markdown(
            "**Reference cloud deployment (AWS).** Scout ships with a Dockerfile "
            "(`python:3.11-slim`, Chromium pre-installed for Playwright, health-checked on "
            "`/_stcore/health`), a `docker-compose.yml` for a local Scout + Postgres test rig, and "
            "an AWS runbook (`DEPLOY_AWS.md`) covering: an RDS PostgreSQL instance in a private "
            "subnet; secrets (database URL, SMTP credentials, AI provider keys) in AWS Secrets "
            "Manager, read as environment variables at container start; a container image pushed "
            "to Amazon ECR; and the container run either on **AWS App Runner** (the recommended "
            "starting point - simpler, built-in HTTPS and autoscaling, needs a VPC connector to "
            "reach RDS) or **ECS Fargate** behind an Application Load Balancer (more control, more "
            "setup - the alternative path)."
        )
        st.markdown(
            "**Single-instance caveat.** Because Streamlit keeps session state in-process, the "
            "runbook explicitly calls for keeping `desired-count` (ECS) / max instances (App "
            "Runner) at **1** until session state is externalized - running more than one instance "
            "today, without sticky sessions, would randomly log users out or drop in-progress work."
        )
        st.markdown(
            "**What's actually been verified vs. what's only been written.** The Postgres "
            "migration code and the SQLite fallback path have both been exercised end-to-end in "
            "this environment (registration, approval, login, audit log, the full regression "
            "suite). The Postgres code path itself, the Dockerfile build, and the AWS resources "
            "(App Runner/ECS/RDS/Secrets Manager) have **not** been run against real AWS "
            "infrastructure in this sandboxed environment (no Docker daemon, no network access to "
            "provision cloud resources here). Before pointing this at production, run "
            "`docker compose up --build` locally first (Scout + a real local Postgres container), "
            "then follow the AWS runbook's own smoke-test checklist."
        )
        st.markdown(
            "**Not yet moved to managed cloud services (documented, not yet done):** generated "
            "report files (Excel exports, mind maps) still write to local/container disk rather "
            "than object storage (S3); Jira and Google Drive credentials still live in local JSON "
            "files rather than Secrets Manager; and there is no CI/CD pipeline running the "
            "regression suite automatically on every change yet."
        )

    with tab_diagrams:
        st.markdown('<div class="tcs-section">Component / data-flow diagram</div>',
                    unsafe_allow_html=True)
        st.caption("How the single application process talks to the database, AI providers, "
                   "email, integrations, background jobs, and project storage today.")
        _mermaid(COMPONENT_DIAGRAM, height=340)

        st.markdown('<div class="tcs-section">Reference AWS deployment topology</div>',
                    unsafe_allow_html=True)
        st.caption("The documented (not yet live-tested in this environment) path to a "
                   "production, multi-user-safe deployment - see the Deployment tab for what's "
                   "verified vs. not.")
        _mermaid(DEPLOYMENT_DIAGRAM, height=380)
