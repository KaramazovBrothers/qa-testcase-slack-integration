"""Signed Slack events, workspace-scoped routing and atomic reply/outbox storage.

Retries are processed idempotently. Only recorded outgoing timestamps are
self messages; delayed human answers remain unread until explicitly acknowledged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

from app import storage
from app import slack_stream

VERSION = "v0"
MAX_CLOCK_SKEW_SECONDS = 5 * 60
SUPPORTED_EVENTS = {"message"}
# Slack retries a delivery only a few times, so an event id never has to be
# remembered for long. Keeping a week is generous and keeps the table small.
EVENT_LOG_TTL_SECONDS = 7 * 24 * 3600

# File types a reply can carry. Slack reports pictures and clips through both a
# mimetype and a short filetype; either one is enough to label the attachment.
IMAGE_FILETYPES = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "heif", "tiff", "svg"}
VIDEO_FILETYPES = {"mp4", "mov", "m4v", "webm", "avi", "mkv", "3gp", "mpeg", "mpg"}


class SignatureError(ValueError):
    """Raised when a request is not provably from Slack."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def attachment_kinds(files) -> list[dict]:
    """Classify the files shared with a reply as pictures or video.

    Slack reports a mimetype and a `filetype`, but pictures and clips are both
    sometimes sent without one, so the mimetype is consulted first and the
    Slack filetype is the fallback. Alongside the label the file id and its
    `url_private` are kept: the UI shows only the label, and the report service
    downloads the file later with the bot token, long after the event is gone.
    """
    kinds = []
    for item in files or []:
        if not isinstance(item, dict):
            continue
        mimetype = (item.get("mimetype") or "").lower()
        filetype = (item.get("filetype") or "").lower()
        if mimetype.startswith("image/") or filetype in IMAGE_FILETYPES:
            kind = "image"
        elif mimetype.startswith("video/") or filetype in VIDEO_FILETYPES:
            kind = "video"
        else:
            continue
        kinds.append({
            "kind": kind,
            "name": item.get("name") or item.get("title") or "",
            "mimetype": item.get("mimetype") or "",
            "file_id": item.get("id") or "",
            "url_private": item.get("url_private") or item.get("url_private_download") or "",
        })
    return kinds


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """Slack's `v0=` HMAC-SHA256 signature over `v0:{ts}:{body}`."""
    basestring = b":".join([VERSION.encode(), timestamp.encode(), body])
    digest = hmac.new(secret.encode(), basestring, hashlib.sha256).hexdigest()
    return f"{VERSION}={digest}"


def verify_signature(
    secret: str | None,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    *,
    clock=time.time,
    max_skew: int = MAX_CLOCK_SKEW_SECONDS,
) -> None:
    """Validate a Slack request, raising SignatureError on any problem.

    Uses a constant-time comparison and rejects timestamps outside the replay
    window Slack documents.
    """
    if not secret:
        raise SignatureError("SLACK_SIGNING_SECRET is not configured")
    if not timestamp or not signature:
        raise SignatureError("Missing signature headers")
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise SignatureError("Malformed timestamp") from exc
    if abs(clock() - sent_at) > max_skew:
        raise SignatureError("Timestamp outside the allowed window")
    expected = sign(secret, timestamp, body)
    if not hmac.compare_digest(expected, signature):
        raise SignatureError("Signature mismatch")


def prune_events(ttl_seconds: int = EVENT_LOG_TTL_SECONDS) -> int:
    """Drop deliveries older than the retry window; returns rows deleted.

    The table exists to de-duplicate Slack retries and to explain why an event
    was ignored. Once Slack can no longer retry a delivery, the row is noise.
    """
    floor = (datetime.now(timezone.utc) - timedelta(seconds=ttl_seconds)).isoformat()
    with storage.connection() as db:
        return db.execute("DELETE FROM slack_events WHERE received_at<?", (floor,)).rowcount


def is_own_message(row, ts: str) -> bool:
    """True when the message was posted by the app itself."""
    # The same list also holds uploaded file ids (`F0CGLLK5517`); they are not
    # timestamps, so a numeric comparison would be meaningless.
    own = []
    for value in json.loads(row["own_ts"] or "[]"):
        try:
            float(value)
        except (TypeError, ValueError):
            continue
        own.append(value)
    return ts in own or ts == row['thread_ts']


def handle_event(payload: dict, *, retry_num: str | None = None) -> dict:
    """Process one Events API payload.

    Returns a small status dict; the HTTP layer answers 200 even for payloads
    it ignores, so Slack does not retry something we will never accept.
    """
    if payload.get("type") == "url_verification":
        return {"status": "challenge"}

    event_id = payload.get("event_id")
    event = payload.get("event") or {}
    event_type = event.get("type", "")

    # Retries are legitimate deliveries. The unique (thread_id, ts) constraint
    # deduplicates them, including after a crash before the first transaction committed.
    if event_type not in SUPPORTED_EVENTS:
        return {"status": "ignored", "reason": "unsupported-event"}
    if event.get("subtype") not in (None, "thread_broadcast", "file_share"):
        return {"status": "ignored", "reason": "subtype"}
    if event.get("bot_id") or event.get("app_id"):
        return {"status": "ignored", "reason": "bot"}
    channel, thread_ts, ts = (event.get(k) for k in ("channel", "thread_ts", "ts"))
    if not channel or not thread_ts or not ts:
        return {"status": "ignored", "reason": "not-a-thread-reply"}
    team = payload.get("team_id") or event.get("team")
    # Missing workspace identity is accepted only for the legacy local account.
    # A signed event must never be matched to another Slack workspace.
    from app.local_access import access_mode
    local_legacy = access_mode() != 'proxy' and not team
    created = []
    with storage.connection() as db:
        threads = db.execute(
            """SELECT * FROM slack_threads WHERE channel=? AND thread_ts=?
               AND (team_id=? OR (? AND team_id='' AND owner_user_id=?))
               ORDER BY owner_user_id,id""",
            (channel, thread_ts, team, local_legacy, storage.LOCAL_USER_ID),
        ).fetchall()
        if not threads:
            return {"status": "ignored", "reason": "unknown-thread"}
        if any(is_own_message(row, ts) for row in threads):
            return {"status": "ignored", "reason": "own-message"}
        # Serialise each owner's outbox writes: SSE cursors cannot skip a late
        # commit with a smaller sequence number. Lock owners in stable order.
        for owner in sorted({row['owner_user_id'] for row in threads}):
            db.execute('SELECT id FROM users WHERE id=? FOR UPDATE', (owner,)).fetchone()
        threads = [db.execute('SELECT * FROM slack_threads WHERE id=?', (r['id'],)).fetchone()
                 for r in threads]
        threads = [r for r in threads if r is not None]
        if any(is_own_message(row, ts) for row in threads):
            return {'status': 'ignored', 'reason': 'own-message'}
        for row in threads:
            text = event.get('text') or ''
            if text:
                attachments = []
            else:
                # A file-only reply carries no text. The shared picture or clip
                # becomes the label shown in the workspace, so it is not stored
                # as a blank answer.
                attachments = attachment_kinds(event.get('files'))
            reply = db.execute(
                """INSERT INTO slack_replies
                   (thread_id,event_id,channel,thread_ts,ts,author_id,author_name,text,attachments,received_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(thread_id,ts) DO NOTHING RETURNING id""",
                (row['id'], event_id, channel, thread_ts, ts, event.get('user'),
                 event.get('author_name') or '', text, json.dumps(attachments), now()),
            ).fetchone()
            if reply is None:
                continue
            cases = [row['case_id']]
            frame = {'type': 'reply', 'event_id': f"reply-{reply['id']}",
                     'thread_id': row['id'], 'case_ids': cases, 'reply_id': reply['id']}
            # The reply and durable notification commit together, or neither does.
            slack_stream.file_event(frame, db=db)
            created.append(row['id'])
        db.execute(
            """INSERT INTO slack_events(event_id,event_type,received_at,outcome)
               VALUES(?,?,?,?) ON CONFLICT(event_id) DO NOTHING""",
            (event_id or f'{team}:{channel}:{ts}', event_type, now(), 'stored'),
        )
    return ({'status': 'stored', 'thread_id': created[0]} if created else
            {'status': 'ignored', 'reason': 'duplicate-reply'})


def replies_for_case(db, case_id: int) -> list[dict]:
    """Replies attached to a case, oldest first, for the UI."""
    rows = db.execute(
        """SELECT r.*, (rr.reply_id IS NULL) AS unread FROM slack_replies r
           JOIN slack_threads thread ON thread.id=r.thread_id
           LEFT JOIN slack_reply_reads rr ON rr.reply_id=r.id AND rr.user_id=thread.owner_user_id
           WHERE thread.case_id=? ORDER BY r.ts,r.id""",
        (case_id,),
    )
    return [dict(row) for row in rows]
