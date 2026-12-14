"""v15: evidence marks on Slack replies.

A reply that holds proof for the Confluence report is marked, never copied.
The mark identifies *which* attachment to download; it does not decide what the
report says.

Two sources write it, one column set reads it:

- a human through `python -m app.report.evidence` while the `reactions:read`
  scope is still pending approval;
- the Slack `reaction_added` event later, without a schema change.

`evidence_at IS NULL` means "not evidence"; there is no separate boolean, so no
row can be both marked and unmarked.
"""
from datetime import datetime, timezone

DDL = """
ALTER TABLE slack_replies ADD COLUMN IF NOT EXISTS evidence_at TEXT;
ALTER TABLE slack_replies ADD COLUMN IF NOT EXISTS evidence_marked_by TEXT NOT NULL DEFAULT '';
ALTER TABLE slack_replies ADD COLUMN IF NOT EXISTS evidence_kind TEXT NOT NULL DEFAULT '';
"""

# A mark is read by the case that owns the thread; keep that lookup cheap.
INDEX = """
CREATE INDEX IF NOT EXISTS replies_evidence ON slack_replies(thread_id)
    WHERE evidence_at IS NOT NULL;
"""

MIGRATION_NAME = 'slack-reply-evidence-v15'


def upgrade(db) -> bool:
    """Apply the v15 columns once. Returns True when this run applied them."""
    db.execute(DDL)
    db.execute(INDEX)
    if db.execute(
        "SELECT 1 FROM schema_migrations WHERE name=?", (MIGRATION_NAME,)
    ).fetchone():
        return False
    db.execute(
        "INSERT INTO schema_migrations(name) VALUES(?) ON CONFLICT DO NOTHING",
        (MIGRATION_NAME,),
    )
    return True


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def mark(db, channel: str, ts: str, *, marked_by: str = 'manual', kind: str = '') -> int:
    """Mark one reply as evidence. Returns the number of rows changed.

    The key is `(channel, ts)` — the same pair Slack sends in `reaction_added`
    and the one `slack_replies` already stores, so a reaction can later call the
    same function without a translation step.
    """
    cursor = db.execute(
        """UPDATE slack_replies
              SET evidence_at=?, evidence_marked_by=?, evidence_kind=?
            WHERE channel=? AND ts=? AND evidence_at IS NULL""",
        (now(), marked_by, kind, channel, ts),
    )
    return cursor.rowcount


def unmark(db, channel: str, ts: str) -> int:
    """Clear the mark, keeping the reply itself untouched."""
    cursor = db.execute(
        """UPDATE slack_replies
              SET evidence_at=NULL, evidence_marked_by='', evidence_kind=''
            WHERE channel=? AND ts=? AND evidence_at IS NOT NULL""",
        (channel, ts),
    )
    return cursor.rowcount


def marked(db, case_id: int) -> list[dict]:
    """Evidence replies of one case, oldest first."""
    return [dict(row) for row in db.execute(
        """SELECT r.id, r.channel, r.ts, r.author_id, r.text, r.attachments,
                  r.evidence_at, r.evidence_marked_by, r.evidence_kind
             FROM slack_replies r
             JOIN slack_threads t ON t.id=r.thread_id
            WHERE t.case_id=? AND r.evidence_at IS NOT NULL
            ORDER BY r.ts, r.id""",
        (case_id,),
    )]


def reply_by_key(db, channel: str, ts: str):
    """One reply row by the Slack `(channel, ts)` pair, or None."""
    return db.execute(
        'SELECT * FROM slack_replies WHERE channel=? AND ts=?', (channel, ts)
    ).fetchone()


def main(argv=None) -> int:
    """Manual marks until `reactions:read` is approved by the workspace admin.

    Usage:
        python -m app.report.evidence list  <case_id>
        python -m app.report.evidence mark  <channel> <ts> [--by NAME]
        python -m app.report.evidence unmark <channel> <ts>

    The channel and `ts` are exactly what Slack shows for the reply in a thread,
    so a reaction can call the same functions later without any conversion.
    """
    import argparse
    import json

    from app import storage

    parser = argparse.ArgumentParser(prog='python -m app.report.evidence')
    sub = parser.add_subparsers(dest='command', required=True)
    listing = sub.add_parser('list', help='evidence reply of a case')
    listing.add_argument('case_id', type=int)
    marking = sub.add_parser('mark', help='mark one reply as evidence')
    marking.add_argument('channel')
    marking.add_argument('ts')
    marking.add_argument('--by', default='manual')
    marking.add_argument('--kind', default='')
    unmarking = sub.add_parser('unmark', help='clear the mark')
    unmarking.add_argument('channel')
    unmarking.add_argument('ts')
    fetching = sub.add_parser('fetch', help='download the marked attachments to disk')
    fetching.add_argument('channel')
    fetching.add_argument('ts')
    args = parser.parse_args(argv)

    with storage.connection() as db:
        if args.command == 'list':
            print(json.dumps(marked(db, args.case_id), ensure_ascii=False, indent=2))
            return 0
        if args.command == 'mark':
            changed = mark(db, args.channel, args.ts,
                           marked_by=args.by, kind=args.kind)
            print('marked' if changed else 'already marked or not found')
            return 0 if changed else 1
        if args.command == 'fetch':
            return _fetch(db, args.channel, args.ts)
        changed = unmark(db, args.channel, args.ts)
        print('unmarked' if changed else 'not marked')
        return 0 if changed else 1


def _fetch(db, channel: str, ts: str) -> int:
    """Download a marked reply's files; the token is read here, never printed."""
    import asyncio
    import json

    from app import slack_client, storage
    from app.report import media

    row = reply_by_key(db, channel, ts)
    if row is None:
        print('reply not found')
        return 1
    if not row['evidence_at']:
        print('reply is not marked as evidence')
        return 1
    token = storage.get_slack_token(storage.LOCAL_USER_ID)
    if not token:
        print('Slack is not connected')
        return 1
    try:
        saved = asyncio.run(media.download(
            dict(row),
            lambda url: slack_client.download_private_file(token, url),
            channel=channel, ts=ts,
        ))
    except media.MediaError as error:
        print(str(error))
        return 1
    print(json.dumps(saved, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
