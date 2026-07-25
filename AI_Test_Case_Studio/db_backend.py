"""
db_backend.py - database backend abstraction for Scout.

Scout was originally built against a local SQLite file (~/.scout/scout_users.db) - simple, but
it lives on the container's local disk, which is wiped on every redeploy/restart, and can't be
shared across more than one running instance. This module lets auth.py (the only file in Scout
that touches the database - see the migration scoping notes in DEPLOY_AWS.md) run *unchanged*
against either backend:

- No DATABASE_URL set  -> local SQLite file, exactly as before. Zero config, good for running
  Scout on a single machine or for local development.
- DATABASE_URL set (e.g. "postgresql://user:pass@host:5432/dbname", the format RDS gives you)
  -> Postgres, with real connection pooling, for production/multi-instance deployments.

Every one of auth.py's ~76 call sites does `conn.execute(sql, params).fetchone()` or
`.fetchall()`, and expects dict-style row access (`row["col"]`, `dict(row)`). This module
preserves that exact interface for both backends, so nothing in auth.py needs to change except
`_connect()` and `init_db()` (the DDL differs slightly between SQLite and Postgres - see below).

IMPORTANT - not tested against a live Postgres server: this was written and syntax-checked in a
sandboxed environment with no network access to spin up a real Postgres instance. The SQLite path
is unchanged from Scout's original code (well-exercised already). Before pointing this at
production RDS, test the Postgres path against a real instance first - e.g. `docker compose up`
with a local `postgres:16` container, or a small free-tier RDS instance - and run through
registration, login, approval, and a few admin-panel actions.
"""
import os
import sqlite3

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_POSTGRES = DATABASE_URL.startswith("postgres://") or DATABASE_URL.startswith("postgresql://")

if IS_POSTGRES:
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool

    # A small pool, not one fresh connection per call (the SQLite-era pattern in auth.py's
    # _connect(), called ~49 times per page load). Streamlit can have several concurrent user
    # sessions plus background threads (bg_jobs.py) all hitting the DB at once - opening a new
    # TCP connection to RDS for each one would be slow and can exhaust RDS's max_connections
    # under load. minconn=1 keeps cold-start cheap; maxconn=20 comfortably covers a single Scout
    # instance's expected concurrency - raise it if you scale to more app instances or see
    # "connection pool exhausted" errors.
    _pool = psycopg2.pool.ThreadedConnectionPool(1, 20, dsn=DATABASE_URL)

    # Exposed so auth.py can catch "duplicate email" the same way regardless of backend, without
    # importing psycopg2/sqlite3 itself just for this one except clause.
    IntegrityError = psycopg2.IntegrityError
else:
    IntegrityError = sqlite3.IntegrityError


class _CursorWrapper:
    """Wraps a psycopg2 cursor so `.execute(sql_with_question_marks, params)` behaves like
    sqlite3's `conn.execute(...)`: translates `?` placeholders to psycopg2's `%s` and returns
    itself so `.fetchone()`/`.fetchall()` can be chained exactly the way every call site in
    auth.py already does for SQLite."""
    __slots__ = ("_cur",)

    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=()):
        # Safe as a blanket replace: none of Scout's queries contain a literal "?" character
        # outside of placeholders (verified when this migration was scoped), and any literal "%"
        # needed for LIKE patterns is passed as parameter *data* (e.g. f"{month_prefix}%"), never
        # written into the SQL text itself - so this won't collide with psycopg2's %s/%% parsing.
        self._cur.execute(sql.replace("?", "%s"), tuple(params))
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount


class _PgConnectionWrapper:
    """Wraps a pooled psycopg2 connection so callers can use it exactly like a sqlite3.Connection:
    conn.execute(...), conn.commit(), conn.close(). close() here returns the connection to the
    pool (and defensively rolls back first) rather than actually closing the socket."""
    __slots__ = ("_conn", "_cur")

    def __init__(self, conn):
        self._conn = conn
        self._cur = _CursorWrapper(conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor))

    def execute(self, sql, params=()):
        return self._cur.execute(sql, params)

    def commit(self):
        self._conn.commit()

    def close(self):
        # If the last statement raised (e.g. a duplicate-email IntegrityError in create_user()),
        # the pooled connection is left in an aborted-transaction state; the next caller to reuse
        # it from the pool would get "current transaction is aborted" on their very first query.
        # Rolling back here is always safe: if commit() already ran, there's nothing pending to
        # undo and this is a harmless no-op; if an error left the transaction open, this clears it
        # before the connection goes back in the pool for someone else to use.
        try:
            self._conn.rollback()
        except Exception:
            pass
        _pool.putconn(self._conn)


def connect(sqlite_path):
    """Returns a connection with the same .execute()/.commit()/.close() surface regardless of
    backend, and rows that support both row["col"] access and dict(row) - matching what every
    existing call site in auth.py already expects from sqlite3.Row. `sqlite_path` is ignored when
    DATABASE_URL is set (Postgres)."""
    if IS_POSTGRES:
        raw = _pool.getconn()
        raw.autocommit = False
        return _PgConnectionWrapper(raw)
    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    return conn
