"""
auth.py - User registration, admin approval, and login for Scout.

Security notes (read before hosting this anywhere beyond your own machine):
- Passwords are hashed with bcrypt and are never stored, logged, or emailed in plaintext.
- Accounts lock out for a cooldown period after repeated failed logins (basic brute-force
  protection).
- This module provides an access-control layer for a single local Streamlit process running
  on your machine. It is NOT, by itself, a production-grade auth service. If you later host
  this for a team over a network, you should additionally: put it behind HTTPS/TLS (e.g. via
  a reverse proxy such as nginx/Caddy, or a platform that terminates TLS for you), move the
  SMTP credentials out of the local email_config.json into a real secrets manager or
  environment variables injected by your host, and add rate limiting at the network layer too
  (not just this app's login lockout).
- Database: set the DATABASE_URL environment variable (e.g. an AWS RDS Postgres connection
  string) to run against Postgres instead of the local SQLite file - see db_backend.py. With no
  DATABASE_URL set, this still uses local SQLite exactly as before, so nothing changes for
  local/single-machine use.
"""
import os
import re
import json
import secrets
import string
import smtplib
from email.mime.text import MIMEText
from datetime import date, datetime, timedelta

import bcrypt

import db_backend

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# Deliberately NOT stored next to app.py inside the project folder: that folder may be shared
# with clients/vendors or live in a synced drive (iCloud/OneDrive/Dropbox), and a credential
# store doesn't belong there - both for confidentiality and because some sync/network
# filesystems don't support the file locking SQLite needs. ~/.scout is local to this machine.
DATA_DIR = os.path.join(os.path.expanduser("~"), ".scout")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "scout_users.db")
EMAIL_CONFIG_PATH = os.path.join(DATA_DIR, "email_config.json")
JIRA_CONFIG_PATH = os.path.join(DATA_DIR, "jira_config.json")
GDRIVE_CONFIG_PATH = os.path.join(DATA_DIR, "gdrive_config.json")
SURVEY_CONFIG_PATH = os.path.join(DATA_DIR, "survey_config.json")
BILLING_PROVIDER_CONFIG_PATH = os.path.join(DATA_DIR, "billing_provider_config.json")
MOBILE_PROVIDER_CONFIG_PATH = os.path.join(DATA_DIR, "mobile_provider_config.json")

# The permanent Admin identities. Only these exact emails can ever hold the Admin role;
# everyone else who registers gets role="user" and must be approved by an Admin.
ADMIN_EMAILS = {"mosaj.gohar@skillquotientgroup.com", "mosajgohar@gmail.com"}
# Kept for backwards compatibility with any code that expects a single primary admin email.
ADMIN_EMAIL = "mosaj.gohar@skillquotientgroup.com"

FREE_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com",
    "outlook.com", "hotmail.com", "hotmail.co.uk", "hotmail.co.in", "live.com", "msn.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "protonmail.com", "proton.me", "pm.me",
    "gmx.com", "gmx.net", "mail.com", "zoho.com", "yandex.com", "yandex.ru", "rediffmail.com",
    "rediff.com", "qq.com", "163.com", "126.com", "inbox.com", "fastmail.com", "tutanota.com",
    "hey.com", "rocketmail.com", "web.de", "libero.it", "naver.com", "daum.net",
}

COUNTRY_CODES = [
    ("+1", "US / Canada"), ("+44", "United Kingdom"), ("+91", "India"), ("+61", "Australia"),
    ("+971", "UAE"), ("+65", "Singapore"), ("+60", "Malaysia"), ("+63", "Philippines"),
    ("+62", "Indonesia"), ("+66", "Thailand"), ("+84", "Vietnam"), ("+86", "China"),
    ("+81", "Japan"), ("+82", "South Korea"), ("+49", "Germany"), ("+33", "France"),
    ("+34", "Spain"), ("+39", "Italy"), ("+31", "Netherlands"), ("+41", "Switzerland"),
    ("+46", "Sweden"), ("+47", "Norway"), ("+45", "Denmark"), ("+358", "Finland"),
    ("+353", "Ireland"), ("+27", "South Africa"), ("+234", "Nigeria"), ("+254", "Kenya"),
    ("+20", "Egypt"), ("+966", "Saudi Arabia"), ("+974", "Qatar"), ("+965", "Kuwait"),
    ("+973", "Bahrain"), ("+968", "Oman"), ("+92", "Pakistan"), ("+880", "Bangladesh"),
    ("+94", "Sri Lanka"), ("+977", "Nepal"), ("+64", "New Zealand"), ("+52", "Mexico"),
    ("+55", "Brazil"), ("+54", "Argentina"), ("+56", "Chile"), ("+57", "Colombia"),
    ("+51", "Peru"), ("+90", "Turkey"), ("+7", "Russia"), ("+380", "Ukraine"),
    ("+48", "Poland"), ("+420", "Czech Republic"), ("+36", "Hungary"), ("+30", "Greece"),
    ("+351", "Portugal"), ("+972", "Israel"),
]

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

MAX_FAILED_ATTEMPTS = 3  # on the 3rd consecutive failed login, the account is fully deactivated
LOCKOUT_MINUTES = 15  # kept for reference/backward compat; no longer the primary brute-force control

# A newly-approved user must complete their first login within this window, or their account
# automatically reverts to "pending" and needs a fresh Admin approval.
LOGIN_WINDOW_HOURS = 48

# Per-user feature access matrix, set by an Admin at approval time (or later, under User
# Entitlements).
FEATURE_DEFS = [
    ("hva", "AI vs Human Comparison"),
    ("tc", "Test Case Generation"),
    ("kg", "Mind Map"),
    ("tm", "Traceability Matrix"),
    ("sec_scan", "Light Security Scan"),
    ("api", "API Testing"),
    ("perf_testing", "Performance Testing"),
    ("automation_testing", "Automation Testing"),
    ("chaos_testing", "Chaos Testing"),
]
FEATURE_KEYS = [k for k, _ in FEATURE_DEFS]
FEATURE_LABELS = dict(FEATURE_DEFS)
DEFAULT_APPROVAL_FEATURES = ["tc", "kg", "tm"]

# Human vs AI gets a free trial window, separate from the normal approval-time feature matrix:
# every time an account is (re)activated it gets HVA_TRIAL_HOURS of automatic access, after which
# it silently expires - an Admin has to explicitly grant it again (via User Entitlements) for
# ongoing access.
HVA_TRIAL_HOURS = 24


# =====================================================================================
# DB helpers
# =====================================================================================
def _connect():
    return db_backend.connect(DB_PATH)


def init_db():
    """Creates every table Scout needs if they don't already exist.

    Two code paths, chosen automatically by db_backend.IS_POSTGRES (i.e. whether DATABASE_URL is
    set):
    - Postgres (production/RDS): a fresh instance starts empty, so we create each table with its
      full, final column set directly - no incremental ALTER TABLE dance needed.
    - SQLite (local dev, no DATABASE_URL): unchanged from Scout's original behavior, including the
      ALTER TABLE migrations for columns added after the initial release, so any existing local
      ~/.scout database keeps working exactly as before.
    """
    conn = _connect()
    if db_backend.IS_POSTGRES:
        _init_db_postgres(conn)
    else:
        _init_db_sqlite(conn)
    conn.commit()
    _backfill_user_domains(conn)
    conn.commit()
    conn.close()


def _backfill_user_domains(conn):
    """The `domain` column (organization grouping, derived from each user's email) was added
    after accounts already existed in some installs - a fresh ALTER TABLE/CREATE TABLE leaves it
    NULL for those rows. Backfilled once, in Python (not raw SQL), so the same logic works
    identically whether the string-splitting happens against SQLite or Postgres."""
    rows = conn.execute("SELECT email FROM users WHERE domain IS NULL OR domain = ''").fetchall()
    for r in rows:
        email = dict(r)["email"]
        conn.execute("UPDATE users SET domain = ? WHERE email = ?", (get_user_domain(email), email))


def _init_db_postgres(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            full_name TEXT,
            company_name TEXT,
            phone_country_code TEXT,
            phone_number TEXT,
            purpose TEXT,
            role TEXT NOT NULL DEFAULT 'user',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT,
            approved_at TEXT,
            approved_by TEXT,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            login_deadline TEXT,
            first_login_at TEXT,
            enabled_features TEXT,
            role_title TEXT,
            deactivation_reason TEXT,
            hva_trial_expires_at TEXT,
            domain TEXT,
            is_org_super INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            actor_email TEXT,
            action TEXT NOT NULL,
            target_email TEXT,
            details TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usage_log (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            event_type TEXT NOT NULL,
            details TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS feature_requests (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            feature_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            decided_at TEXT,
            decided_by TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS token_usage_log (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            provider TEXT,
            model TEXT,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS summary_reports (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            project_name TEXT,
            tc_count INTEGER NOT NULL DEFAULT 0,
            kg_generated INTEGER NOT NULL DEFAULT 0,
            tm_generated INTEGER NOT NULL DEFAULT 0,
            coverage_pct REAL NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS survey_responses (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            company_name TEXT,
            rating INTEGER NOT NULL,
            would_recommend TEXT,
            liked_most TEXT,
            could_improve TEXT,
            synced_to_drive INTEGER NOT NULL DEFAULT 0,
            nps INTEGER,
            answers_json TEXT,
            screenshot_path TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS demo_requests (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            name TEXT NOT NULL,
            company TEXT NOT NULL,
            phone TEXT NOT NULL,
            role_title TEXT NOT NULL,
            interest TEXT NOT NULL,
            preferred_date TEXT,
            status TEXT NOT NULL DEFAULT 'new'
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS guide_docs (
            id SERIAL PRIMARY KEY,
            title TEXT NOT NULL,
            category TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            file_path TEXT NOT NULL,
            uploaded_by TEXT,
            uploaded_at TEXT NOT NULL,
            is_current INTEGER NOT NULL DEFAULT 1
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS release_notes (
            id SERIAL PRIMARY KEY,
            version TEXT NOT NULL,
            release_date TEXT NOT NULL,
            title TEXT,
            notes TEXT NOT NULL,
            added_by TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS project_history (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            project_name TEXT NOT NULL,
            output_dir TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT 'v1.0',
            tc_count INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bug_reports (
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            reporter_email TEXT NOT NULL,
            reporter_name TEXT,
            company_name TEXT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'Medium',
            area TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            resolved_at TEXT,
            resolved_by TEXT,
            admin_notes TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS password_reset_otp (
            id SERIAL PRIMARY KEY,
            email TEXT NOT NULL,
            otp_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id SERIAL PRIMARY KEY,
            domain TEXT NOT NULL,
            owner_email TEXT NOT NULL,
            name TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(domain, owner_email, name)
        )
    """)


def _init_db_sqlite(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            full_name TEXT,
            company_name TEXT,
            phone_country_code TEXT,
            phone_number TEXT,
            purpose TEXT,
            role TEXT NOT NULL DEFAULT 'user',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT,
            approved_at TEXT,
            approved_by TEXT,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT
        )
    """)
    # Migration: add columns introduced after the initial release, if this DB predates them.
    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    migrations = {
        "login_deadline": "ALTER TABLE users ADD COLUMN login_deadline TEXT",
        "first_login_at": "ALTER TABLE users ADD COLUMN first_login_at TEXT",
        "enabled_features": "ALTER TABLE users ADD COLUMN enabled_features TEXT",
        "role_title": "ALTER TABLE users ADD COLUMN role_title TEXT",
        "deactivation_reason": "ALTER TABLE users ADD COLUMN deactivation_reason TEXT",
        "hva_trial_expires_at": "ALTER TABLE users ADD COLUMN hva_trial_expires_at TEXT",
        "domain": "ALTER TABLE users ADD COLUMN domain TEXT",
        "is_org_super": "ALTER TABLE users ADD COLUMN is_org_super INTEGER NOT NULL DEFAULT 0",
    }
    for col, ddl in migrations.items():
        if col not in existing_cols:
            conn.execute(ddl)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            actor_email TEXT,
            action TEXT NOT NULL,
            target_email TEXT,
            details TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usage_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            event_type TEXT NOT NULL,
            details TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS feature_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            feature_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            decided_at TEXT,
            decided_by TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS token_usage_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            provider TEXT,
            model TEXT,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS summary_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            project_name TEXT,
            tc_count INTEGER NOT NULL DEFAULT 0,
            kg_generated INTEGER NOT NULL DEFAULT 0,
            tm_generated INTEGER NOT NULL DEFAULT 0,
            coverage_pct REAL NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS survey_responses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            company_name TEXT,
            rating INTEGER NOT NULL,
            would_recommend TEXT,
            liked_most TEXT,
            could_improve TEXT,
            synced_to_drive INTEGER NOT NULL DEFAULT 0
        )
    """)
    existing_survey_cols = {row["name"] for row in conn.execute("PRAGMA table_info(survey_responses)").fetchall()}
    survey_migrations = {
        "nps": "ALTER TABLE survey_responses ADD COLUMN nps INTEGER",
        "answers_json": "ALTER TABLE survey_responses ADD COLUMN answers_json TEXT",
        "screenshot_path": "ALTER TABLE survey_responses ADD COLUMN screenshot_path TEXT",
    }
    for col, ddl in survey_migrations.items():
        if col not in existing_survey_cols:
            conn.execute(ddl)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS demo_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            name TEXT NOT NULL,
            company TEXT NOT NULL,
            phone TEXT NOT NULL,
            role_title TEXT NOT NULL,
            interest TEXT NOT NULL,
            preferred_date TEXT,
            status TEXT NOT NULL DEFAULT 'new'
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS guide_docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            category TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            file_path TEXT NOT NULL,
            uploaded_by TEXT,
            uploaded_at TEXT NOT NULL,
            is_current INTEGER NOT NULL DEFAULT 1
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS release_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            version TEXT NOT NULL,
            release_date TEXT NOT NULL,
            title TEXT,
            notes TEXT NOT NULL,
            added_by TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS project_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            user_email TEXT NOT NULL,
            project_name TEXT NOT NULL,
            output_dir TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT 'v1.0',
            tc_count INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bug_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            reporter_email TEXT NOT NULL,
            reporter_name TEXT,
            company_name TEXT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'Medium',
            area TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            resolved_at TEXT,
            resolved_by TEXT,
            admin_notes TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS password_reset_otp (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL,
            otp_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL,
            owner_email TEXT NOT NULL,
            name TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(domain, owner_email, name)
        )
    """)


def is_admin_email(email):
    return (email or "").strip().lower() in ADMIN_EMAILS


def admin_exists(email=None):
    """With no argument: True if at least one of the fixed Admin accounts has been set up.
    With an email argument: True only if that specific admin account has been set up."""
    conn = _connect()
    if email:
        row = conn.execute("SELECT 1 FROM users WHERE email = ? AND role = 'admin'",
                            (email.strip().lower(),)).fetchone()
    else:
        placeholders = ",".join("?" for _ in ADMIN_EMAILS)
        row = conn.execute(
            f"SELECT 1 FROM users WHERE role = 'admin' AND email IN ({placeholders})",
            tuple(e.lower() for e in ADMIN_EMAILS),
        ).fetchone()
    conn.close()
    return row is not None


def pending_admin_emails():
    """Admin emails that don't have an account set up yet."""
    conn = _connect()
    rows = conn.execute("SELECT email FROM users WHERE role = 'admin'").fetchall()
    conn.close()
    existing = {r["email"] for r in rows}
    return [e for e in sorted(ADMIN_EMAILS) if e.lower() not in existing]


# =====================================================================================
# Validation
# =====================================================================================
def is_corporate_email(email):
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        return False, "That doesn't look like a valid email address."
    if email in ADMIN_EMAILS:
        # The fixed Admin identities are exempt from the corporate-domain rule (e.g. a personal
        # Gmail address deliberately designated as one of the two Admin accounts).
        return True, ""
    domain = email.split("@")[-1]
    if domain in FREE_EMAIL_DOMAINS:
        return False, f"Please use your corporate email address, not a personal @{domain} account."
    return True, ""


def password_policy_errors(password):
    password = password or ""
    errors = []
    if len(password) < 10:
        errors.append("at least 10 characters")
    if not re.search(r"[a-z]", password):
        errors.append("a lowercase letter")
    if not re.search(r"[A-Z]", password):
        errors.append("an uppercase letter")
    if not re.search(r"[0-9]", password):
        errors.append("a digit")
    if not re.search(r"[^A-Za-z0-9]", password):
        errors.append("a special character")
    return errors


# =====================================================================================
# Passwords
# =====================================================================================
def hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password, password_hash):
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


# =====================================================================================
# User CRUD
# =====================================================================================
def get_user_by_email(email):
    conn = _connect()
    row = conn.execute("SELECT * FROM users WHERE email = ?", ((email or "").strip().lower(),)).fetchone()
    conn.close()
    return dict(row) if row else None


def create_user(email, password, full_name, company_name, phone_country_code, phone_number,
                 purpose, role="user", status="pending", role_title=""):
    """domain is derived automatically from the email (not a caller-supplied argument) - it's the
    basis for the organization/project isolation model: every user's "organization" is simply the
    domain of their corporate email, so no call site needs to change to pass it explicitly."""
    conn = _connect()
    try:
        conn.execute("""
            INSERT INTO users (email, password_hash, full_name, company_name, phone_country_code,
                                phone_number, purpose, role, status, created_at, role_title, domain)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (email.strip().lower(), hash_password(password), full_name, company_name,
              phone_country_code, phone_number, purpose, role, status,
              datetime.now().isoformat(timespec="seconds"), role_title, get_user_domain(email)))
        conn.commit()
        return True, ""
    except db_backend.IntegrityError:
        return False, "An account with this email already exists."
    finally:
        conn.close()


def list_users_by_status(status):
    conn = _connect()
    rows = conn.execute("SELECT * FROM users WHERE status = ? ORDER BY created_at", (status,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def list_all_users():
    conn = _connect()
    rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_user_status(email, status, approved_by, features=None):
    """When approving (status='approved'), also starts the LOGIN_WINDOW_HOURS clock
    (login_deadline) and resets first_login_at, and optionally records the granted feature
    access matrix (features: list of keys from FEATURE_KEYS)."""
    conn = _connect()
    email = email.strip().lower()
    now = datetime.now()
    if status == "approved":
        deadline = (now + timedelta(hours=LOGIN_WINDOW_HOURS)).isoformat(timespec="seconds")
        feature_str = ",".join(f for f in (features or DEFAULT_APPROVAL_FEATURES) if f in FEATURE_KEYS)
        hva_trial = (now + timedelta(hours=HVA_TRIAL_HOURS)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE users SET status = ?, approved_at = ?, approved_by = ?, login_deadline = ?, "
            "first_login_at = NULL, enabled_features = ?, hva_trial_expires_at = ? WHERE email = ?",
            (status, now.isoformat(timespec="seconds"), approved_by, deadline, feature_str,
             hva_trial, email),
        )
    else:
        conn.execute(
            "UPDATE users SET status = ?, approved_at = ?, approved_by = ?, login_deadline = NULL "
            "WHERE email = ?",
            (status, now.isoformat(timespec="seconds"), approved_by, email),
        )
    conn.commit()
    conn.close()


def set_user_features(email, features):
    """Lets an Admin add/remove features for an existing user at any time, independent of
    approving/rejecting/deactivating them (operational access control, not just at signup)."""
    feature_str = ",".join(f for f in (features or []) if f in FEATURE_KEYS)
    conn = _connect()
    conn.execute("UPDATE users SET enabled_features = ? WHERE email = ?",
                 (feature_str, email.strip().lower()))
    conn.commit()
    conn.close()


def deactivate_user(email, actor_email, reason="admin_action"):
    """Immediately blocks a user from logging in (or continuing an open session - app.py
    re-checks status on every rerun). Admin accounts can never be deactivated."""
    email = email.strip().lower()
    if is_admin_email(email):
        return False, "Admin accounts can't be deactivated."
    conn = _connect()
    conn.execute("UPDATE users SET status = 'deactivated', deactivation_reason = ?, approved_at = ?, "
                 "approved_by = ? WHERE email = ?",
                 (reason, datetime.now().isoformat(timespec="seconds"), actor_email, email))
    conn.commit()
    conn.close()
    return True, ""


def reactivate_user(email, actor_email):
    """Restores a deactivated account to 'approved' and resets the failed-login counter (so a
    security-triggered deactivation doesn't immediately re-trigger). If they'd already completed
    a first login before being deactivated, no new 48h login window is imposed; otherwise a fresh
    one starts."""
    email = email.strip().lower()
    conn = _connect()
    row = conn.execute("SELECT first_login_at FROM users WHERE email = ?", (email,)).fetchone()
    now = datetime.now()
    hva_trial = (now + timedelta(hours=HVA_TRIAL_HOURS)).isoformat(timespec="seconds")
    if row and row["first_login_at"]:
        conn.execute("UPDATE users SET status = 'approved', approved_at = ?, approved_by = ?, "
                     "login_deadline = NULL, deactivation_reason = NULL, failed_attempts = 0, "
                     "locked_until = NULL, hva_trial_expires_at = ? WHERE email = ?",
                     (now.isoformat(timespec="seconds"), actor_email, hva_trial, email))
    else:
        deadline = (now + timedelta(hours=LOGIN_WINDOW_HOURS)).isoformat(timespec="seconds")
        conn.execute("UPDATE users SET status = 'approved', approved_at = ?, approved_by = ?, "
                     "login_deadline = ?, first_login_at = NULL, deactivation_reason = NULL, "
                     "failed_attempts = 0, locked_until = NULL, hva_trial_expires_at = ? WHERE email = ?",
                     (now.isoformat(timespec="seconds"), actor_email, deadline, hva_trial, email))
    conn.commit()
    conn.close()


def list_deactivated_by_reason(reason):
    conn = _connect()
    rows = conn.execute(
        "SELECT * FROM users WHERE status = 'deactivated' AND deactivation_reason = ? ORDER BY approved_at DESC",
        (reason,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_user(email):
    """Permanently removes the account. Admin accounts can never be deleted."""
    email = email.strip().lower()
    if is_admin_email(email):
        return False, "Admin accounts can't be deleted."
    conn = _connect()
    conn.execute("DELETE FROM users WHERE email = ?", (email,))
    conn.commit()
    conn.close()
    return True, ""


def get_user_features(user):
    """Returns the set of enabled feature keys for a user dict. Admins implicitly get every
    feature. A NULL/blank enabled_features (e.g. accounts approved before this field existed)
    also defaults to full access, so no previously-approved user is silently locked out.

    "hva" (Human vs AI) is additionally granted while the user's free trial window is still
    running, even if it isn't in their permanent enabled_features list."""
    if not user:
        return set()
    if user.get("role") == "admin":
        return set(FEATURE_KEYS)
    raw = user.get("enabled_features")
    if raw is None or raw == "":
        # Legacy accounts (approved before a given feature existed) default to the original
        # core three; none of the "coming soon" placeholders are silently granted.
        features = set(DEFAULT_APPROVAL_FEATURES)
    else:
        features = {f for f in raw.split(",") if f in FEATURE_KEYS}

    trial_expiry = user.get("hva_trial_expires_at")
    if trial_expiry:
        try:
            if datetime.now() < datetime.fromisoformat(trial_expiry):
                features = features | {"hva"}
        except ValueError:
            pass
    return features


def hva_trial_status(user):
    """Returns a small dict describing this user's Human vs AI trial: whether it's active, and
    when it expires/expired - used to show a countdown or an expired notice in the UI."""
    if not user:
        return {"active": False, "expires_at": None}
    if user.get("role") == "admin":
        return {"active": True, "expires_at": None}
    expiry = user.get("hva_trial_expires_at")
    if not expiry:
        return {"active": False, "expires_at": None}
    try:
        expires_at = datetime.fromisoformat(expiry)
    except ValueError:
        return {"active": False, "expires_at": None}
    return {"active": datetime.now() < expires_at, "expires_at": expires_at}


def revert_expired_hva_trials():
    """Best-effort sweep clearing any lapsed Human vs AI trial timestamps, so a stale future
    date can never be misread as still-active. Cheap to call on every page load - most rows
    won't match."""
    conn = _connect()
    conn.execute(
        "UPDATE users SET hva_trial_expires_at = NULL "
        "WHERE hva_trial_expires_at IS NOT NULL AND hva_trial_expires_at < ?",
        (datetime.now().isoformat(timespec="seconds"),),
    )
    conn.commit()
    conn.close()


def mark_first_login(email):
    conn = _connect()
    conn.execute("UPDATE users SET first_login_at = ? WHERE email = ?",
                 (datetime.now().isoformat(timespec="seconds"), email.strip().lower()))
    conn.commit()
    conn.close()


def check_login_window(user):
    """Returns (ok, expired). 'expired' is True only when an approved user's first login is
    happening after their LOGIN_WINDOW_HOURS deadline - admins and users who already completed
    a first login are never subject to this check."""
    if not user or user.get("role") == "admin" or user.get("first_login_at"):
        return True, False
    deadline = user.get("login_deadline")
    if not deadline:
        return True, False
    if datetime.now() > datetime.fromisoformat(deadline):
        return False, True
    return True, False


def revert_expired_approval(email):
    """Called when a user's first login arrives after their approval window has lapsed:
    sends the account back to 'pending' so an Admin has to approve it again."""
    conn = _connect()
    conn.execute("UPDATE users SET status = 'pending', login_deadline = NULL WHERE email = ?",
                 (email.strip().lower(),))
    conn.commit()
    conn.close()


# =====================================================================================
# Audit log - tracked separately so Admins have a record of registrations, approvals,
# rejections, logins/logouts, lockouts, and approval-window expiries.
# =====================================================================================
def log_event(actor_email, action, target_email=None, details=""):
    conn = _connect()
    conn.execute(
        "INSERT INTO audit_log (ts, actor_email, action, target_email, details) VALUES (?, ?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), (actor_email or "").strip().lower(),
         action, (target_email or "").strip().lower(), details or ""),
    )
    conn.commit()
    conn.close()


def list_audit_log(limit=500):
    conn = _connect()
    rows = conn.execute("SELECT * FROM audit_log ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# =====================================================================================
# Usage tracking - product-usage metrics (uploads, generations) for the user/admin dashboards.
# Separate from audit_log, which is a security/access trail, not a usage-analytics one.
# =====================================================================================
def log_usage(user_email, event_type, details=""):
    conn = _connect()
    conn.execute(
        "INSERT INTO usage_log (ts, user_email, event_type, details) VALUES (?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), (user_email or "").strip().lower(),
         event_type, details or ""),
    )
    conn.commit()
    conn.close()


# =====================================================================================
# Project history - remembers which project folders/exports each user's account has actually
# generated, so a user can find their own past work again from inside the app without needing to
# remember and retype the exact output folder + project name they used before (the previous-export
# picker in the main flow only looks inside whatever folder/project name is currently typed in).
# =====================================================================================
def record_project_export(user_email, project_name, output_dir, version, tc_count=0):
    conn = _connect()
    conn.execute(
        "INSERT INTO project_history (ts, user_email, project_name, output_dir, version, tc_count) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), (user_email or "").strip().lower(),
         project_name or "Untitled Project", output_dir, str(version), int(tc_count)),
    )
    conn.commit()
    conn.close()


def list_user_projects(user_email):
    """Returns one row per distinct (project_name, output_dir) this user has exported to, most
    recently used first, each annotated with its most recent export's version/tc_count/timestamp.
    Dedupes in Python (rather than SQL MAX()) since version is a free-form string like 'v1.9', not
    numerically sortable - taking the row with the latest ts per group is the correct "latest"."""
    conn = _connect()
    rows = conn.execute(
        # Order by id DESC, not just ts DESC: two exports within the same second (ts has only
        # second resolution) would otherwise tie and sort arbitrarily - id is monotonically
        # increasing, so it's a reliable tiebreaker for "which one actually happened last."
        "SELECT * FROM project_history WHERE user_email = ? ORDER BY id DESC",
        ((user_email or "").strip().lower(),),
    ).fetchall()
    conn.close()
    seen = {}
    ordered_keys = []
    for r in rows:
        d = dict(r)
        gkey = (d["project_name"], d["output_dir"])
        if gkey not in seen:
            seen[gkey] = {"project_name": d["project_name"], "output_dir": d["output_dir"],
                          "latest_version": d["version"], "last_generated": d["ts"],
                          "tc_count": d["tc_count"]}
            ordered_keys.append(gkey)
    return [seen[k] for k in ordered_keys]


# =====================================================================================
# Organizations & Projects
#
# An "organization" isn't its own table - it's simply the domain of a user's corporate email
# (skillquotientgroup.com, acmecorp.com, ...), computed once at registration and stored on the
# user row (`domain`) and on every project they create. A "Project" is the top-level container
# every generated test case / mind map / traceability matrix / AI-vs-Human comparison lives
# inside, with storage Scout manages itself (never a folder path the user types) so that one
# organization's or user's data can never end up inside another's:
#
#   - Ordinary user: sees and can generate into only the projects THEY created.
#   - Organization super-user (`is_org_super`, granted by a global Admin - see set_org_super()):
#     sees and can access every project inside their OWN organization, created by anyone.
#   - Global Admin (the two fixed ADMIN_EMAILS): sees and can access every project in every
#     organization - the same unrestricted-oversight posture Admin already has everywhere else.
#
# Uniqueness is (domain, owner_email, name), NOT (domain, name): the same user can't create two
# projects with the same name, but two different users in the same organization each having a
# project called e.g. "Regression Suite" is fine - they're distinct rows, distinct folders.
# =====================================================================================
PROJECTS_BASE_DIR = os.path.join(os.path.expanduser("~"), "Scout", "org_projects")


def get_user_domain(email):
    email = (email or "").strip().lower()
    return email.split("@")[-1] if "@" in email else ""


def sanitize_project_component(name):
    """Filesystem-safe slug for one path segment (organization domain, owner email, or project
    name) used to build an isolated, Scout-managed storage path. Every segment goes through this -
    it's the only thing standing between one organization's/user's project files and another's on
    disk, so nothing here is ever taken as a raw, unsanitized path component."""
    name = (name or "").strip() or "untitled"
    return re.sub(r"[^A-Za-z0-9_\-.]+", "_", name).strip("_") or "untitled"


def project_storage_path(domain, owner_email, project_name):
    return os.path.join(PROJECTS_BASE_DIR, sanitize_project_component(domain),
                         sanitize_project_component(owner_email), sanitize_project_component(project_name))


def create_project(owner_email, project_name):
    """Creates a new project, scoped to the caller's organization (domain of their own email) and
    owned by them. Returns (ok, message, project_dict_or_None). Storage is created immediately
    (os.makedirs) so the folder exists the moment the project does."""
    owner_email = (owner_email or "").strip().lower()
    domain = get_user_domain(owner_email)
    project_name = (project_name or "").strip()
    if not project_name:
        return False, "Project name is required.", None
    storage_path = project_storage_path(domain, owner_email, project_name)
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO projects (domain, owner_email, name, storage_path, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (domain, owner_email, project_name, storage_path, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
    except db_backend.IntegrityError:
        conn.close()
        return False, f'You already have a project named "{project_name}".', None
    row = conn.execute(
        "SELECT * FROM projects WHERE domain = ? AND owner_email = ? AND name = ? ORDER BY id DESC LIMIT 1",
        (domain, owner_email, project_name),
    ).fetchone()
    conn.close()
    os.makedirs(storage_path, exist_ok=True)
    return True, "", dict(row) if row else None


def list_visible_projects(user):
    """The single access-control chokepoint for project visibility. `user` is a user dict (as
    returned by get_user_by_email) - needs at least email, role, is_org_super, domain."""
    email = (user.get("email") or "").strip().lower()
    conn = _connect()
    if user.get("role") == "admin":
        rows = conn.execute("SELECT * FROM projects ORDER BY domain, owner_email, name").fetchall()
    elif user.get("is_org_super"):
        domain = user.get("domain") or get_user_domain(email)
        rows = conn.execute("SELECT * FROM projects WHERE domain = ? ORDER BY owner_email, name",
                             (domain,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM projects WHERE owner_email = ? ORDER BY name",
                             (email,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_project_by_id(project_id):
    conn = _connect()
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def set_org_super(email, is_super, actor_email=""):
    """Grants/revokes organization super-user access - only a global Admin should ever call this
    (enforced by the caller in admin_panel.py, not here, matching every other admin-only action in
    this module). Independent of `role` ("admin"/"user" stays untouched) so it composes cleanly
    with the existing entitlement/feature-access system rather than replacing any of it."""
    conn = _connect()
    conn.execute("UPDATE users SET is_org_super = ? WHERE email = ?",
                 (1 if is_super else 0, (email or "").strip().lower()))
    conn.commit()
    conn.close()
    log_event(actor_email, "org_super_granted" if is_super else "org_super_revoked", email, "")


def get_usage_counts(user_email):
    """Per-user counts by event_type, e.g. {'upload_brd': 3, 'kg_generated': 2, ...}."""
    conn = _connect()
    rows = conn.execute(
        "SELECT event_type, COUNT(*) AS n FROM usage_log WHERE user_email = ? GROUP BY event_type",
        ((user_email or "").strip().lower(),),
    ).fetchall()
    conn.close()
    return {r["event_type"]: r["n"] for r in rows}


def get_admin_usage_stats():
    """Rollups for the Admin dashboard: registrations by company, by role_title (persona),
    and total usage-event counts by type across all users."""
    conn = _connect()
    by_company = conn.execute(
        "SELECT COALESCE(NULLIF(TRIM(company_name), ''), '(none)') AS company, COUNT(*) AS n "
        "FROM users WHERE role = 'user' GROUP BY company ORDER BY n DESC"
    ).fetchall()
    by_persona = conn.execute(
        "SELECT COALESCE(NULLIF(TRIM(role_title), ''), '(not specified)') AS persona, COUNT(*) AS n "
        "FROM users WHERE role = 'user' GROUP BY persona ORDER BY n DESC"
    ).fetchall()
    by_status = conn.execute(
        "SELECT status, COUNT(*) AS n FROM users WHERE role = 'user' GROUP BY status"
    ).fetchall()
    usage_by_type = conn.execute(
        "SELECT event_type, COUNT(*) AS n FROM usage_log GROUP BY event_type ORDER BY n DESC"
    ).fetchall()
    conn.close()
    return {
        "by_company": {r["company"]: r["n"] for r in by_company},
        "by_persona": {r["persona"]: r["n"] for r in by_persona},
        "by_status": {r["status"]: r["n"] for r in by_status},
        "usage_by_type": {r["event_type"]: r["n"] for r in usage_by_type},
    }


def get_usage_counts_recent(user_email, days=7):
    """Same shape as get_usage_counts(), but only counting events from the last `days` days -
    powers the "+N this week" style deltas on the per-module Dashboard summary cards."""
    conn = _connect()
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = conn.execute(
        "SELECT event_type, COUNT(*) AS n FROM usage_log WHERE user_email = ? AND ts >= ? GROUP BY event_type",
        ((user_email or "").strip().lower(), since),
    ).fetchall()
    conn.close()
    return {r["event_type"]: r["n"] for r in rows}


def get_admin_usage_stats_recent(days=7):
    """Org-wide equivalent of get_usage_counts_recent(), for the Admin dashboard's cards."""
    conn = _connect()
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = conn.execute(
        "SELECT event_type, COUNT(*) AS n FROM usage_log WHERE ts >= ? GROUP BY event_type",
        (since,),
    ).fetchall()
    conn.close()
    return {r["event_type"]: r["n"] for r in rows}


# =====================================================================================
# Feature access requests - lets a user ask for a feature they weren't granted; an Admin
# approves/rejects it under User Entitlements.
# =====================================================================================
def create_feature_request(user_email, feature_key):
    if feature_key not in FEATURE_KEYS:
        return False, "Unknown feature."
    conn = _connect()
    existing = conn.execute(
        "SELECT 1 FROM feature_requests WHERE user_email = ? AND feature_key = ? AND status = 'pending'",
        ((user_email or "").strip().lower(), feature_key),
    ).fetchone()
    if existing:
        conn.close()
        return False, "You already have a pending request for this feature."
    conn.execute(
        "INSERT INTO feature_requests (ts, user_email, feature_key, status) VALUES (?, ?, ?, 'pending')",
        (datetime.now().isoformat(timespec="seconds"), (user_email or "").strip().lower(), feature_key),
    )
    conn.commit()
    conn.close()
    return True, ""


def has_pending_request(user_email, feature_key):
    conn = _connect()
    row = conn.execute(
        "SELECT 1 FROM feature_requests WHERE user_email = ? AND feature_key = ? AND status = 'pending'",
        ((user_email or "").strip().lower(), feature_key),
    ).fetchone()
    conn.close()
    return row is not None


def list_feature_requests(status="pending"):
    conn = _connect()
    rows = conn.execute(
        "SELECT * FROM feature_requests WHERE status = ? ORDER BY ts", (status,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_feature_request_status(request_id, status, actor_email):
    conn = _connect()
    conn.execute(
        "UPDATE feature_requests SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
        (status, datetime.now().isoformat(timespec="seconds"), actor_email, request_id),
    )
    conn.commit()
    conn.close()


# =====================================================================================
# User Guide - admin-uploaded, versioned documentation. Users can view/download the current
# version of each title; admins can upload a new version (previous ones are kept, marked not-current).
# =====================================================================================
GUIDE_DOCS_DIR = os.path.join(DATA_DIR, "guide_docs")


def create_guide_doc(title, category, file_path, uploaded_by):
    conn = _connect()
    prev = conn.execute("SELECT MAX(version) AS v FROM guide_docs WHERE title = ?", (title,)).fetchone()
    next_version = (prev["v"] or 0) + 1
    conn.execute("UPDATE guide_docs SET is_current = 0 WHERE title = ?", (title,))
    conn.execute(
        "INSERT INTO guide_docs (title, category, version, file_path, uploaded_by, uploaded_at, "
        "is_current) VALUES (?, ?, ?, ?, ?, ?, 1)",
        (title, category, next_version, file_path, uploaded_by, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()


def list_guide_docs(current_only=True):
    conn = _connect()
    query = "SELECT * FROM guide_docs" + (" WHERE is_current = 1" if current_only else "")
    rows = conn.execute(query + " ORDER BY category, title, version DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def list_guide_doc_versions(title):
    conn = _connect()
    rows = conn.execute("SELECT * FROM guide_docs WHERE title = ? ORDER BY version DESC",
                         (title,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# =====================================================================================
# Releases - version/changelog entries. Visible to all users; Admins can add new entries
# (and the app should get a new entry added here for each future build/release).
# =====================================================================================
def create_release_note(version, notes, added_by, title="", release_date=None):
    conn = _connect()
    conn.execute(
        "INSERT INTO release_notes (version, release_date, title, notes, added_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (version, release_date or datetime.now().strftime("%Y-%m-%d"), title, notes, added_by,
         datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()


def list_release_notes():
    conn = _connect()
    rows = conn.execute("SELECT * FROM release_notes ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def release_notes_exist():
    conn = _connect()
    row = conn.execute("SELECT 1 FROM release_notes LIMIT 1").fetchone()
    conn.close()
    return row is not None


# =====================================================================================
# Bug reporting
# =====================================================================================
BUG_SEVERITIES = ["Low", "Medium", "High", "Critical"]
BUG_STATUSES = ["open", "in_progress", "resolved", "closed"]


def create_bug_report(reporter_email, reporter_name, company_name, title, description, severity, area):
    conn = _connect()
    conn.execute(
        "INSERT INTO bug_reports (ts, reporter_email, reporter_name, company_name, title, description, "
        "severity, area, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open')",
        (datetime.now().isoformat(timespec="seconds"), (reporter_email or "").strip().lower(),
         reporter_name, company_name, title.strip(), description.strip(), severity, area),
    )
    conn.commit()
    conn.close()


def list_bug_reports(status=None, reporter_email=None):
    conn = _connect()
    query = "SELECT * FROM bug_reports"
    clauses, params = [], []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if reporter_email:
        clauses.append("reporter_email = ?")
        params.append(reporter_email.strip().lower())
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY ts DESC"
    rows = conn.execute(query, tuple(params)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_bug_report_status(report_id, status, actor_email, notes=""):
    conn = _connect()
    resolved_at = datetime.now().isoformat(timespec="seconds") if status in ("resolved", "closed") else None
    conn.execute(
        "UPDATE bug_reports SET status = ?, resolved_at = ?, resolved_by = ?, admin_notes = ? WHERE id = ?",
        (status, resolved_at, actor_email, notes, report_id),
    )
    conn.commit()
    conn.close()


# =====================================================================================
# Summary reports (one per generation run - shown on Dashboard + emailed to the user)
# =====================================================================================
def create_summary_report(user_email, project_name, tc_count, kg_generated, tm_generated, coverage_pct):
    conn = _connect()
    conn.execute(
        "INSERT INTO summary_reports (ts, user_email, project_name, tc_count, kg_generated, "
        "tm_generated, coverage_pct) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), (user_email or "").strip().lower(), project_name,
         tc_count, int(bool(kg_generated)), int(bool(tm_generated)), coverage_pct or 0),
    )
    conn.commit()
    conn.close()


def list_summary_reports(user_email=None, limit=50):
    conn = _connect()
    if user_email:
        rows = conn.execute(
            "SELECT * FROM summary_reports WHERE user_email = ? ORDER BY ts DESC LIMIT ?",
            (user_email.strip().lower(), limit),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM summary_reports ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# =====================================================================================
# Billing - AI usage cost estimate + plan/seats view (styled after cloud-provider billing)
# =====================================================================================
# Approximate, aggregated per-1,000,000-token USD rates (input, output) as of mid-2026, based on
# third-party pricing aggregators rather than each provider's live pricing page. These are
# ESTIMATES for visibility only - not an invoice, and not a substitute for the provider's own
# billing dashboard. Verify current rates directly with Anthropic/OpenAI before relying on them.
MODEL_RATE_CARD = {
    "claude-sonnet-5": (2.00, 10.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
}
DEFAULT_RATE = (3.00, 15.00)  # fallback for a model name not in the rate card above

PLAN_NAME = "Scout Team (illustrative)"
PLAN_MONTHLY_PRICE_USD = 0.00  # Scout itself has no license fee in this BYOK deployment
PLAN_SEAT_LIMIT = 25  # illustrative seat cap for this workspace; adjust to your actual agreement


def _rate_for_model(model):
    return MODEL_RATE_CARD.get(model, DEFAULT_RATE)


def estimate_cost_usd(model, input_tokens, output_tokens):
    in_rate, out_rate = _rate_for_model(model)
    return round((input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate, 6)


def log_token_usage(user_email, provider, model, input_tokens, output_tokens):
    """Best-effort call-site logging of token usage/estimated cost - never raises, so a logging
    hiccup can never break an actual generation request."""
    try:
        cost = estimate_cost_usd(model, input_tokens or 0, output_tokens or 0)
        conn = _connect()
        conn.execute(
            "INSERT INTO token_usage_log (ts, user_email, provider, model, input_tokens, output_tokens, "
            "cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (datetime.now().isoformat(timespec="seconds"), (user_email or "").strip().lower(), provider,
             model, input_tokens or 0, output_tokens or 0, cost),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def get_user_billing_summary(user_email, month_prefix=None):
    """month_prefix e.g. '2026-07' to restrict to a calendar month; None = all-time."""
    conn = _connect()
    query = "SELECT * FROM token_usage_log WHERE user_email = ?"
    params = [(user_email or "").strip().lower()]
    if month_prefix:
        query += " AND ts LIKE ?"
        params.append(f"{month_prefix}%")
    rows = conn.execute(query, tuple(params)).fetchall()
    conn.close()
    total_cost = sum(r["cost_usd"] for r in rows)
    total_in = sum(r["input_tokens"] for r in rows)
    total_out = sum(r["output_tokens"] for r in rows)
    by_model = {}
    for r in rows:
        by_model.setdefault(r["model"] or "unknown", {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
        by_model[r["model"] or "unknown"]["input_tokens"] += r["input_tokens"]
        by_model[r["model"] or "unknown"]["output_tokens"] += r["output_tokens"]
        by_model[r["model"] or "unknown"]["cost_usd"] += r["cost_usd"]
    return {
        "total_cost_usd": round(total_cost, 4), "total_input_tokens": total_in,
        "total_output_tokens": total_out, "call_count": len(rows), "by_model": by_model,
        "rows": [dict(r) for r in rows],
    }


def get_billing_provider_config():
    if os.path.exists(BILLING_PROVIDER_CONFIG_PATH):
        try:
            with open(BILLING_PROVIDER_CONFIG_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return {"anthropic_admin_key": "", "openai_admin_key": ""}


def save_billing_provider_config(cfg):
    with open(BILLING_PROVIDER_CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def get_admin_billing_summary(month_prefix=None):
    conn = _connect()
    query = "SELECT * FROM token_usage_log"
    params = []
    if month_prefix:
        query += " WHERE ts LIKE ?"
        params.append(f"{month_prefix}%")
    rows = conn.execute(query, tuple(params)).fetchall()
    conn.close()
    total_cost = sum(r["cost_usd"] for r in rows)
    by_user = {}
    for r in rows:
        key = r["user_email"]
        by_user.setdefault(key, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0})
        by_user[key]["input_tokens"] += r["input_tokens"]
        by_user[key]["output_tokens"] += r["output_tokens"]
        by_user[key]["cost_usd"] += r["cost_usd"]
        by_user[key]["calls"] += 1
    by_model = {}
    for r in rows:
        key = r["model"] or "unknown"
        by_model.setdefault(key, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
        by_model[key]["input_tokens"] += r["input_tokens"]
        by_model[key]["output_tokens"] += r["output_tokens"]
        by_model[key]["cost_usd"] += r["cost_usd"]
    return {
        "total_cost_usd": round(total_cost, 4), "call_count": len(rows),
        "by_user": by_user, "by_model": by_model,
    }


# =====================================================================================
# Login lockout (basic brute-force protection)
# =====================================================================================
def record_failed_attempt(email):
    """Returns True if this failed attempt just pushed the account over MAX_FAILED_ATTEMPTS and
    deactivated it (email is not an Admin - those are never auto-deactivated)."""
    email = email.strip().lower()
    conn = _connect()
    row = conn.execute("SELECT failed_attempts, role FROM users WHERE email = ?", (email,)).fetchone()
    if row is None:
        conn.close()
        return False
    attempts = (row["failed_attempts"] or 0) + 1
    deactivated = False
    if attempts >= MAX_FAILED_ATTEMPTS and row["role"] != "admin":
        conn.execute(
            "UPDATE users SET failed_attempts = ?, status = 'deactivated', deactivation_reason = ?, "
            "approved_at = ?, approved_by = 'system (failed login attempts)' WHERE email = ?",
            (attempts, "failed_login_attempts", datetime.now().isoformat(timespec="seconds"), email),
        )
        deactivated = True
    else:
        conn.execute("UPDATE users SET failed_attempts = ? WHERE email = ?", (attempts, email))
    conn.commit()
    conn.close()
    return deactivated


def reset_failed_attempts(email):
    conn = _connect()
    conn.execute("UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE email = ?",
                 (email.strip().lower(),))
    conn.commit()
    conn.close()


def is_locked_out(user):
    locked_until = user.get("locked_until")
    if not locked_until:
        return False, None
    until_dt = datetime.fromisoformat(locked_until)
    if datetime.now() < until_dt:
        return True, until_dt
    return False, None


# =====================================================================================
# Change password (logged-in user, from Settings) - and Forgot Password (pre-login, OTP-verified)
#
# Both paths funnel into the same change_password() at the end, so a password change/reset is
# ALWAYS: immediate (no admin approval, no delay), a full overwrite (the old password stops
# working the instant this commits - there is no "keep both valid" grace period), and logged to
# the audit trail.
# =====================================================================================
def change_password(email, new_password):
    """Immediately overwrites the stored password hash for this account. No admin approval, no
    grace period - the previous password stops working the instant this commits, everywhere (any
    other open session isn't logged out automatically, but the next login anywhere must use the
    new password). Callers are expected to have already validated the new password against
    password_policy_errors() and matched it against a confirmation field before calling this."""
    conn = _connect()
    conn.execute("UPDATE users SET password_hash = ? WHERE email = ?",
                 (hash_password(new_password), email.strip().lower()))
    conn.commit()
    conn.close()


OTP_LENGTH = 6
OTP_EXPIRY_MINUTES = 10
OTP_MAX_ATTEMPTS = 5


def can_reset_password(email):
    """Gate-check run before a reset code is ever sent: confirms the account is genuine
    (registered), and currently active (approved) - not pending, rejected, or deactivated.
    Returns (ok, reason). Used by the Forgot Password flow so a verification code is only ever
    emailed for a real, currently-approved account."""
    user = get_user_by_email(email)
    if not user:
        return False, "No account found with that email address."
    if user["status"] == "pending":
        return False, "This account is still awaiting admin approval. Password reset isn't available yet."
    if user["status"] == "rejected":
        return False, "This registration was not approved. Contact your admin for details."
    if user["status"] == "deactivated":
        return False, "This account has been deactivated. Contact your admin to have it reactivated first."
    return True, ""


def _generate_otp():
    # secrets.choice (not random) - this is a security-sensitive code, not a UI nicety.
    return "".join(secrets.choice(string.digits) for _ in range(OTP_LENGTH))


RESET_REQUESTS_PER_DAY = 2  # self-service limit only - see admin_reset_password() for the
                            # unrestricted Admin-initiated path (Admin Panel > Reset Password)


def _reset_requests_today(email):
    conn = _connect()
    today = date.today().isoformat()
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM password_reset_otp WHERE email = ? AND created_at LIKE ?",
        (email, today + "%"),
    ).fetchone()
    conn.close()
    return dict(row)["c"] if row else 0


def request_password_reset(email):
    """Step 1 of Forgot Password: runs can_reset_password()'s genuine/active/registered/not-
    blocked checks, then emails a one-time verification code to the account's OWN registered
    email address - never anywhere else. This is the "second factor": proving the requester
    actually controls that inbox (not just that they know or guessed the account exists) is what
    stops one user from resetting a different user's password. Returns (ok, reason).

    Capped at RESET_REQUESTS_PER_DAY per calendar date (server-local date) - this is a self-service
    control only; it does not apply to admin_reset_password(), which a global Admin uses from
    Admin Panel > Reset Password to reset any user's password immediately regardless of this
    limit."""
    email = (email or "").strip().lower()
    ok, reason = can_reset_password(email)
    if not ok:
        return False, reason
    if _reset_requests_today(email) >= RESET_REQUESTS_PER_DAY:
        return False, (f"You've reached the maximum of {RESET_REQUESTS_PER_DAY} password reset "
                        "requests for today. Please try again tomorrow, or contact your "
                        "Administrator for an immediate reset.")
    if not is_email_configured():
        return False, "Password reset requires email to be configured. Contact your Administrator."
    otp = _generate_otp()
    now = datetime.now()
    expires = (now + timedelta(minutes=OTP_EXPIRY_MINUTES)).isoformat(timespec="seconds")
    conn = _connect()
    conn.execute(
        "INSERT INTO password_reset_otp (email, otp_hash, created_at, expires_at, used, attempts) "
        "VALUES (?, ?, ?, ?, 0, 0)",
        (email, hash_password(otp), now.isoformat(timespec="seconds"), expires),
    )
    conn.commit()
    conn.close()
    sent, err = send_email(
        email, "Scout: password reset verification code",
        "A password reset was requested for your Scout account.\n\n"
        f"Your verification code is: {otp}\n\n"
        f"This code expires in {OTP_EXPIRY_MINUTES} minutes and can only be used once. If you "
        "didn't request this, you can safely ignore this email - your password will not be changed.",
    )
    if not sent:
        return False, f"Could not send the verification email: {err}"
    log_event(email, "password_reset_requested", email, "")
    return True, ""


def verify_reset_otp(email, code):
    """Step 2: checks the code against the most recent unused request for this email, with a
    bounded attempt count so a code can't be brute-forced, and an expiry so a stale code can't be
    used indefinitely. Returns (ok, reason). Does NOT mark the code used yet - that happens in
    complete_password_reset(), once the new password has actually been set, so a user who
    verifies but then abandons the flow can still resume with the same code until it expires."""
    email = (email or "").strip().lower()
    conn = _connect()
    row = conn.execute(
        "SELECT * FROM password_reset_otp WHERE email = ? AND used = 0 ORDER BY id DESC LIMIT 1",
        (email,),
    ).fetchone()
    if not row:
        conn.close()
        return False, "No pending reset request found for this email. Please start again."
    row = dict(row)
    if row["attempts"] >= OTP_MAX_ATTEMPTS:
        conn.close()
        return False, "Too many incorrect attempts. Please request a new code."
    if datetime.now() > datetime.fromisoformat(row["expires_at"]):
        conn.close()
        return False, "This code has expired. Please request a new one."
    if not verify_password((code or "").strip(), row["otp_hash"]):
        conn.execute("UPDATE password_reset_otp SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
        conn.commit()
        conn.close()
        return False, "Incorrect code."
    conn.close()
    return True, ""


def complete_password_reset(email, new_password):
    """Step 3: applies the new password immediately via change_password() (old password stops
    working at once, exactly like a Settings-page change), marks every unused reset code for this
    email as used (so none of them can be replayed), clears any login lockout/failed-attempt state
    (a legitimate reset is a good reason to also lift a brute-force lockout), and logs the event.
    No admin approval anywhere in this path."""
    email = (email or "").strip().lower()
    change_password(email, new_password)
    conn = _connect()
    conn.execute("UPDATE password_reset_otp SET used = 1 WHERE email = ? AND used = 0", (email,))
    conn.commit()
    conn.close()
    reset_failed_attempts(email)
    log_event(email, "password_reset_completed", email, "")


def admin_reset_password(admin_email, target_email, new_password):
    """Lets a global Admin reset any (non-Admin) user's password directly from Admin Panel >
    Reset Password - bypasses the OTP flow AND the RESET_REQUESTS_PER_DAY self-service limit
    entirely, since this is an already-authenticated, already-privileged action rather than a
    self-service request. Applies immediately via change_password() (old password stops working
    at once, same as every other reset path), clears any lockout, and is logged with the acting
    Admin's email as actor - not the target user's, unlike the self-service paths."""
    target_email = (target_email or "").strip().lower()
    change_password(target_email, new_password)
    reset_failed_attempts(target_email)
    log_event(admin_email, "admin_password_reset", target_email, "")


# =====================================================================================
# Email (SMTP) - used for admin notifications and approval/rejection emails
# =====================================================================================
# Unicode characters that look like a plain space/nothing but are NOT ascii - most commonly
# introduced by copy-pasting SMTP host/username/app-password/from-address out of a web page, an
# email client, or a Word doc (e.g. Google's "App passwords" screen renders its 16-character code
# with visual spacing that isn't always a plain U+0020 space when copied). smtplib's AUTH LOGIN/
# PLAIN and the raw SMTP protocol are ascii-only, so a single stray character like this used to
# surface as an opaque "'ascii' codec can't encode character '\xa0'..." crash with no indication
# of which field or why. Stripped out entirely (not just at the ends) since none of these fields
# legitimately contain them.
_INVISIBLE_CHARS = ("\xa0", " ", " ", " ", " ", " ", " ", " ",
                     " ", " ", " ", " ", "​", "‌", "‍",
                     " ", " ", "　", "﻿")


def _clean_ascii_field(value):
    if not isinstance(value, str):
        return value
    for ch in _INVISIBLE_CHARS:
        value = value.replace(ch, "")
    return value.strip()


# Default shown/used until an Admin sets a real one under Admin Panel > Email Settings >
# Application URL (or the SCOUT_APP_URL environment variable is set) - this is what gets embedded
# as the "Open Scout" link in the approval welcome email, so it MUST be updated to wherever this
# app is actually reachable before that email is useful to a real user.
DEFAULT_APP_URL = "https://127.0.0.0/8501"


def get_email_config():
    cfg = {
        "smtp_host": os.environ.get("SCOUT_SMTP_HOST", ""),
        "smtp_port": int(os.environ.get("SCOUT_SMTP_PORT", "587") or 587),
        "smtp_user": os.environ.get("SCOUT_SMTP_USER", ""),
        "smtp_password": os.environ.get("SCOUT_SMTP_PASSWORD", ""),
        "from_email": os.environ.get("SCOUT_SMTP_FROM", ""),
        "use_tls": os.environ.get("SCOUT_SMTP_USE_TLS", "true").lower() != "false",
        "app_url": os.environ.get("SCOUT_APP_URL", DEFAULT_APP_URL),
    }
    if os.path.exists(EMAIL_CONFIG_PATH):
        try:
            with open(EMAIL_CONFIG_PATH) as f:
                file_cfg = json.load(f)
            for k, v in file_cfg.items():
                if not cfg.get(k):
                    cfg[k] = v
        except Exception:
            pass
    for k in ("smtp_host", "smtp_user", "smtp_password", "from_email"):
        cfg[k] = _clean_ascii_field(cfg.get(k, ""))
    return cfg


def save_email_config(cfg):
    for k in ("smtp_host", "smtp_user", "smtp_password", "from_email"):
        if k in cfg:
            cfg[k] = _clean_ascii_field(cfg[k])
    with open(EMAIL_CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def is_email_configured():
    cfg = get_email_config()
    return bool(cfg.get("smtp_host") and cfg.get("smtp_user") and cfg.get("smtp_password") and cfg.get("from_email"))


def send_email(to_email, subject, body, is_html=False):
    if not is_email_configured():
        return False, "Email is not configured yet (Admin Panel > Email Settings)."
    cfg = get_email_config()
    to_email = _clean_ascii_field((to_email or "").strip())
    try:
        msg = MIMEText(body, "html" if is_html else "plain")
        msg["Subject"] = subject
        msg["From"] = cfg["from_email"]
        msg["To"] = to_email
        with smtplib.SMTP(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=15) as server:
            if cfg.get("use_tls", True):
                server.starttls()
            server.login(cfg["smtp_user"], cfg["smtp_password"])
            server.sendmail(cfg["from_email"], [to_email], msg.as_string())
        return True, ""
    except Exception as e:
        return False, str(e)


# =====================================================================================
# Jira integration - connection config (self-serve, one shared config for this Scout install,
# same on-disk pattern as the email config above - never bundled with the app/project folder)
# =====================================================================================
def get_jira_config():
    if os.path.exists(JIRA_CONFIG_PATH):
        try:
            with open(JIRA_CONFIG_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return {"base_url": "", "email": "", "api_token": "", "project_key": ""}


def save_jira_config(cfg):
    with open(JIRA_CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def is_jira_configured():
    cfg = get_jira_config()
    return bool(cfg.get("base_url") and cfg.get("email") and cfg.get("api_token") and cfg.get("project_key"))


# =====================================================================================
# Mobile device-cloud provider (BrowserStack App Automate / LambdaTest App Automation) -
# connection config for the Automation Testing module's Mobile Applications sub-tab.
# =====================================================================================
def get_mobile_provider_config():
    if os.path.exists(MOBILE_PROVIDER_CONFIG_PATH):
        try:
            with open(MOBILE_PROVIDER_CONFIG_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return {"provider": "BrowserStack", "username": "", "access_key": "", "app_id": ""}


def save_mobile_provider_config(cfg):
    with open(MOBILE_PROVIDER_CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def is_mobile_provider_configured():
    cfg = get_mobile_provider_config()
    return bool(cfg.get("username") and cfg.get("access_key"))


# =====================================================================================
# Google Drive integration - connection config (self-serve OAuth 2.0, manual auth-code paste
# flow so it works the same whether Scout is run locally or on a hosted server later)
# =====================================================================================
def get_gdrive_config():
    if os.path.exists(GDRIVE_CONFIG_PATH):
        try:
            with open(GDRIVE_CONFIG_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return {"client_id": "", "client_secret": "", "refresh_token": "", "spreadsheet_id": ""}


def save_gdrive_config(cfg):
    with open(GDRIVE_CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def is_gdrive_configured():
    cfg = get_gdrive_config()
    return bool(cfg.get("client_id") and cfg.get("client_secret") and cfg.get("refresh_token"))


# =====================================================================================
# Survey - admin-manageable question set (form is visible/editable/downloadable by Admins
# only; regular users can only fill it in and submit). Always saved locally; also mirrored to
# Google Sheets when an admin has connected one (see gdrive.py).
# =====================================================================================
FEEDBACK_AREA_OPTIONS = ["Test Case Generation", "Knowledge Graph", "Traceability Matrix",
                         "API Testing", "Performance Testing", "Automation Testing", "Chaos Testing",
                         "Billing", "Jira Integration", "Bug Reporting", "Other"]

DEFAULT_SURVEY_CONFIG = {
    "intro_text": "Your feedback helps us prioritize what to build next - this takes about 2 minutes.",
    "questions": [
        {"key": "satisfaction", "label": "Overall, how satisfied are you with Scout?",
         "type": "rating", "required": True},
        {"key": "nps", "label": "How likely are you to recommend Scout to a colleague? "
                                 "(0 = not at all likely, 10 = extremely likely)",
         "type": "nps", "required": True},
        {"key": "features_used", "label": "Which feature(s) have you used?",
         "type": "multiselect", "required": True, "options": FEEDBACK_AREA_OPTIONS},
        {"key": "liked_most", "label": "What do you like most about Scout?",
         "type": "text", "required": True},
        {"key": "could_improve", "label": "What could be improved?",
         "type": "text", "required": True},
        {"key": "issues", "label": "Did you encounter any bugs or issues? If so, please describe.",
         "type": "text", "required": False},
    ],
    "allow_screenshot": True,
    "allow_contact_optin": True,
}


def get_survey_config():
    if os.path.exists(SURVEY_CONFIG_PATH):
        try:
            with open(SURVEY_CONFIG_PATH) as f:
                cfg = json.load(f)
            if cfg.get("questions"):
                return cfg
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_SURVEY_CONFIG))  # deep copy


def save_survey_config(cfg):
    with open(SURVEY_CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def create_survey_response(user_email, company_name, rating, nps, answers, screenshot_path=None,
                            synced_to_drive=False):
    """`answers` is a dict of {question_key: answer} for the full configured question set;
    `rating`/`nps` are pulled out into their own columns for quick admin analytics."""
    conn = _connect()
    conn.execute(
        "INSERT INTO survey_responses (ts, user_email, company_name, rating, nps, answers_json, "
        "screenshot_path, synced_to_drive) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), (user_email or "").strip().lower(), company_name,
         int(rating) if rating else 0, int(nps) if nps is not None else None,
         json.dumps(answers), screenshot_path, int(bool(synced_to_drive))),
    )
    conn.commit()
    conn.close()


def list_survey_responses(limit=200):
    conn = _connect()
    rows = conn.execute("SELECT * FROM survey_responses ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["answers"] = json.loads(d.get("answers_json") or "{}")
        except Exception:
            d["answers"] = {}
        out.append(d)
    return out


# =====================================================================================
# Demo/appointment requests - captured from the public pre-login screen (no account needed)
# =====================================================================================
def create_demo_request(name, company, phone, role_title, interest, preferred_date):
    conn = _connect()
    conn.execute(
        "INSERT INTO demo_requests (ts, name, company, phone, role_title, interest, preferred_date, "
        "status) VALUES (?, ?, ?, ?, ?, ?, ?, 'new')",
        (datetime.now().isoformat(timespec="seconds"), name, company, phone, role_title, interest,
         preferred_date),
    )
    conn.commit()
    conn.close()


def list_demo_requests(limit=200):
    conn = _connect()
    rows = conn.execute("SELECT * FROM demo_requests ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_demo_request_status(request_id, status):
    conn = _connect()
    conn.execute("UPDATE demo_requests SET status = ? WHERE id = ?", (status, request_id))
    conn.commit()
    conn.close()
