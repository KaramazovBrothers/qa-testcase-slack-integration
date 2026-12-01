"""Per-user Slack OAuth `state` stored in the database.

A `state` value is bound to the user who started the flow, is single-use and
expires, so a restart (or a second worker) neither invalidates an in-flight
authorization nor lets a replayed callback bind a second token.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

from app import storage

OAUTH_STATE_TTL_SECONDS = 600


def issue_state(user_id: int, state: str) -> None:
    """Record a fresh authorization attempt for one user."""
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=OAUTH_STATE_TTL_SECONDS)
    with storage.connection() as db:
        db.execute("DELETE FROM slack_oauth_states WHERE expires_at < ?", (now.isoformat(),))
        db.execute(
            "INSERT INTO slack_oauth_states(state,user_id,created_at,expires_at) VALUES(?,?,?,?)",
            (state, user_id, now.isoformat(), expires.isoformat()),
        )


def consume_state(state: str) -> Optional[int]:
    """Return the user the state belongs to and delete it.

    A state is single use: consuming it before the token exchange means a
    replay of the same callback URL cannot bind a second token.
    """
    now = datetime.now(timezone.utc).isoformat()
    with storage.connection() as db:
        row = db.execute(
            "SELECT user_id, expires_at FROM slack_oauth_states WHERE state=?",
            (state,),
        ).fetchone()
        db.execute("DELETE FROM slack_oauth_states WHERE state=?", (state,))
        if row is not None and row["expires_at"] >= now:
            return int(row["user_id"])
    return None
