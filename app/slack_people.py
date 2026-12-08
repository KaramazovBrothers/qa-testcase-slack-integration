"""Resolve Slack member IDs to display names so the UI shows a person, not `U…`.

Slack is the only source of truth for a name, so the lookup is an API call.
Results are cached in `slack_people` (schema v8): rendering a form must never
wait on the network, and an offline Slack must not break the workspace.

A failed lookup is not an error the user has to act on: the ID is stored as
before and the name simply stays unknown until a later refresh succeeds.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

import asyncio

import httpx

from app import storage

SLACK_USERS_INFO_URL = "https://slack.com/api/users.info"
CACHE_TTL = timedelta(days=1)



def _now() -> datetime:
    return datetime.now(timezone.utc)


def display_name(user: dict) -> str:
    """Prefer the name a human recognises, matching what Slack shows in a chat."""
    profile = user.get("profile") or {}
    for candidate in (
        profile.get("display_name"),
        user.get("real_name"),
        profile.get("real_name"),
        user.get("name"),
    ):
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    return ""


async def fetch_user(token: str, member_id: str) -> Optional[dict]:
    """Fetch one member from Slack; None when it cannot be read."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                SLACK_USERS_INFO_URL,
                headers={"Authorization": f"Bearer {token}"},
                params={"user": member_id},
            )
            data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not data.get("ok"):
        # missing_scope, user_not_found, invalid_auth: keep the ID, show no name.
        return None
    return data.get("user")


def cached(member_id: str) -> Optional[str]:
    with storage.connection() as db:
        row = db.execute(
            "SELECT name FROM slack_people WHERE slack_user_id=?",
            (member_id,),
        ).fetchone()
    if row is None or not row["name"]:
        return None
    return row["name"]


def is_stale(member_id: str) -> bool:
    """True when the stored name came from Slack and is older than the TTL.

    A name added by hand has no `fetched_at`, so it is never considered stale
    and never triggers a lookup.
    """
    with storage.connection() as db:
        row = db.execute(
            "SELECT fetched_at FROM slack_people WHERE slack_user_id=?",
            (member_id,),
        ).fetchone()
    if row is None or not row["fetched_at"]:
        return False
    try:
        fetched = datetime.fromisoformat(row["fetched_at"])
    except ValueError:
        return False
    return _now() - fetched > CACHE_TTL


def remember(member_id: str, name: str, *, region: str = "", from_slack: bool = True) -> None:
    """Store or update one person in the shared directory.

    `from_slack` marks the name as fetched: only those entries expire, so a
    hand-written name is never silently replaced by an empty API answer.
    A blank name never erases a known one: adding an existing person to another
    region must not depend on the name lookup having succeeded.
    """
    now = _now().isoformat()
    with storage.connection() as db:
        db.execute(
            """INSERT INTO slack_people(slack_user_id,name,region,fetched_at,updated_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(slack_user_id) DO UPDATE SET
                   name=coalesce(nullif(excluded.name,''), slack_people.name),
                   region=coalesce(nullif(excluded.region,''), slack_people.region),
                   fetched_at=CASE WHEN excluded.name='' THEN slack_people.fetched_at
                                   ELSE excluded.fetched_at END,
                   updated_at=excluded.updated_at""",
            (member_id, name, region, now if from_slack else "", now),
        )


async def resolve(token: Optional[str], member_id: str, *, refresh: bool = False) -> Optional[str]:
    """Return a display name from the directory, or ask Slack when it is missing.

    A directory hit wins immediately: the user curated that list on purpose.
    """
    stored = cached(member_id)
    if stored and not refresh:
        return stored
    if not token:
        return stored
    user = await fetch_user(token, member_id)
    if user is None:
        return stored
    name = display_name(user)
    if not name:
        return stored
    # Do not overwrite a name the user typed; only fill a blank one.
    remember(member_id, stored or name, from_slack=not stored)
    return stored or name


def name_for(member_id: str, user_id: int) -> str:
    """Name of a reply author, read without blocking the workspace.

    The directory wins. A person who never appeared in it (a tester who only
    writes in a thread) is looked up in Slack once and remembered, so the same
    id does not show up bare on every load. Any failure keeps the id alone.
    """
    stored = cached(member_id)
    if stored and not is_stale(member_id):
        return stored
    token = storage.get_slack_token(user_id)
    if not token:
        return stored or ""
    user = asyncio.run(fetch_user(token, member_id))
    name = display_name(user) if user else ""
    if not name:
        return stored or ""
    remember(member_id, stored or name, from_slack=not stored)
    return stored or name


def in_region(region: str) -> list[dict]:
    """People filed under one region, ordered by name for a stable list.

    The code is compared in upper case: `ec` and `EC` are the same region, and a
    differently spelled query must not return a silently empty panel.
    """
    with storage.connection() as db:
        rows = db.execute(
            """SELECT slack_user_id, name, region
               FROM slack_people WHERE upper(region)=upper(?)
               ORDER BY (CASE WHEN name='' THEN 1 ELSE 0 END), lower(name), slack_user_id""",
            (region.strip(),),
        ).fetchall()
    return [
        {"id": row["slack_user_id"], "name": row["name"],
         "region": row["region"]}
        for row in rows
    ]


def forget(member_id: str) -> bool:
    """Remove one person from the shared directory."""
    with storage.connection() as db:
        cursor = db.execute("DELETE FROM slack_people WHERE slack_user_id=?", (member_id,))
    return cursor.rowcount > 0


def all_cached() -> dict[str, str]:
    """Every named person, for the UI to render labels without extra calls."""
    with storage.connection() as db:
        rows = db.execute("SELECT slack_user_id, name FROM slack_people").fetchall()
    return {row["slack_user_id"]: row["name"] for row in rows if row["name"]}

