"""PostgreSQL storage for the QA workspace.

The application runs on PostgreSQL only: `QAHELPER_DATABASE_URL` names the
database and the schema is created from `app.pg_schema`. The Slack user token is
persisted per user (schema v13) so it survives restarts.
"""
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional

import psycopg
from psycopg import rows as psycopg_rows

LOCAL_USER_ID = 1

# One pool per database URL, created on first use. A request opens and closes a
# connection immediately, so without a pool every API call paid a full TCP+auth
# round trip.
_POOLS: dict = {}
_POOL_MIN, _POOL_MAX = 1, 8


def _database_url() -> str:
    from app import db_adapter as database

    url = database.database_url()
    if not url:
        raise RuntimeError(
            "QAHELPER_DATABASE_URL is not set: this build runs on PostgreSQL only"
        )
    return url


def use_database_url(url) -> None:
    """Compatibility no-op: tests must connect explicitly via `test_connection`."""
    raise NotImplementedError("pass a URL to storage.test_connection(url) instead")


def _pool(url: str):
    pool = _POOLS.get(url)
    if pool is None:
        from psycopg_pool import ConnectionPool

        pool = ConnectionPool(
            url, min_size=_POOL_MIN, max_size=_POOL_MAX, open=True,
            kwargs={"autocommit": False, "row_factory": psycopg_rows.dict_row},
        )
        _POOLS[url] = pool
    return pool


@contextmanager
def connection():
    """One PostgreSQL connection with the application's SQL contract.

    The connection is borrowed with `with pool.connection()`, so a SQL error
    that escapes the block still returns it to the pool with the transaction
    rolled back. A bare `getconn`/`putconn` pair leaks the connection whenever
    an exception skips the `putconn` call: the pool then hands out a connection
    the server already closed, and every request fails with `Failed to fetch`.
    """
    pool = _pool(_database_url())
    with pool.connection() as raw:
        with raw:  # commits on clean exit, rolls back on an exception
            yield _wrap(raw)


def _wrap(raw):
    from app import db_adapter as database

    return database.PostgresConnection(raw)


@contextmanager
def test_connection(url: str):
    """A connection to an explicit database (tests), not the pooled one."""
    from app import db_adapter as database

    with database.connection(url) as conn:
        yield conn


def initialize():
    """Create or transactionally upgrade the PostgreSQL schema.

    Existing reply IDs and read state survive the v14 thread migration.
    """
    from app import pg_schema

    with connection() as db:
        db.execute('SELECT pg_advisory_xact_lock(713042614)')
        db.execute(pg_schema.CREATE_SCHEMA)
        for statement in pg_schema.POSTGRES_UPGRADES:
            db.execute(statement)
        from app import thread_migration
        thread_migration.upgrade(db)
        # Report service, v15: evidence marks on replies. Additive columns only.
        from app.report import evidence
        evidence.upgrade(db)
        # Report service, v16: the transaction id a case is proved by.
        from app.report import transaction
        transaction.upgrade(db)
        db.execute(pg_schema.CREATE_RULES)
        has_rows = db.execute("SELECT count(*) AS n FROM users").fetchone()["n"]
        return {"users": has_rows}


def decode(row, *fields):
    result = dict(row)
    for field in fields:
        result[field] = json.loads(result[field]) if result[field] is not None else None
    return result


def save_slack_token(user_id: int, token: str, *, slack_user_id: Optional[str] = None,
                     team_id: Optional[str] = None, scopes: Optional[str] = None) -> None:
    """Persist one user's Slack token and who it belongs to on the Slack side.

    Each person who authorizes the app gets their own row and their own token,
    so every later request acts as that person rather than a shared account.
    """
    now = datetime.now(timezone.utc).isoformat()
    with connection() as db:
        db.execute(
            """UPDATE users SET slack_token=?, slack_user_id=?, slack_team_id=?,
                   slack_scopes=?, slack_token_issued_at=?, updated_at=?
               WHERE id=?""",
            (token, slack_user_id, team_id, scopes, now, now, user_id),
        )


def get_slack_token(user_id: int) -> Optional[str]:
    with connection() as db:
        row = db.execute("SELECT slack_token FROM users WHERE id=?", (user_id,)).fetchone()
    return row["slack_token"] if row and row["slack_token"] else None


def ensure_user(provider: str, subject: str, display_name: str = '') -> Optional[int]:
    """Return the id of this authenticated person, creating the row once.

    A new account starts empty: it sees no tasks until it creates its own, and
    the local QA user (id 1) is a separate identity on purpose.
    """
    provider = (provider or '').strip()
    subject = (subject or '').strip()
    if not provider or not subject:
        return None
    now = datetime.now(timezone.utc).isoformat()
    with connection() as db:
        row = db.execute(
            "SELECT id FROM users WHERE auth_provider=? AND auth_subject=?",
            (provider, subject),
        ).fetchone()
        if row is not None:
            db.execute("UPDATE users SET display_name=?, updated_at=? WHERE id=?",
                       (display_name or subject, now, row["id"]))
            return row["id"]
        cursor = db.execute(
            """INSERT INTO users(auth_provider,auth_subject,display_name,created_at,updated_at)
               VALUES(?,?,?,?,?)""",
            (provider, subject, display_name or subject, now, now),
        )
        return cursor.lastrowid


def get_slack_identity(user_id: int) -> dict:
    """Token plus Slack identifiers and scopes, for status and diagnostics."""
    with connection() as db:
        row = db.execute(
            """SELECT slack_token, slack_user_id, slack_team_id, slack_scopes,
                      slack_token_issued_at
               FROM users WHERE id=?""",
            (user_id,),
        ).fetchone()
    if row is None:
        return {}
    return {
        "connected": bool(row["slack_token"]),
        "slack_user_id": row["slack_user_id"],
        "team_id": row["slack_team_id"],
        "scopes": (row["slack_scopes"] or "").split(",") if row["slack_scopes"] else [],
        "issued_at": row["slack_token_issued_at"],
    }


def clear_slack_token(user_id: int) -> None:
    with connection() as db:
        db.execute(
            """UPDATE users SET slack_token=NULL, slack_user_id=NULL, slack_team_id=NULL,
                   slack_scopes=NULL, slack_token_issued_at=NULL, updated_at=?
               WHERE id=?""",
            (datetime.now(timezone.utc).isoformat(), user_id),
        )


def mark_slack_token_invalid(user_id: int) -> None:
    """Keep the row so the UI can say why, but stop using a refused token."""
    with connection() as db:
        db.execute(
            "UPDATE users SET slack_token=NULL, updated_at=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), user_id),
        )
