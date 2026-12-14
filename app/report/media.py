"""Download the attachment that a marked reply points at.

A mark chooses a reply; this module turns the reply's stored `url_private` into
a file on disk. Nothing is invented: the URL comes from the Slack event, the
bytes come from Slack, and the failure of either is reported, never swallowed.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
from pathlib import Path

MEDIA_DIR = Path(os.environ.get('QA_REPORT_MEDIA_DIR', 'data/media'))
SAFE_NAME = re.compile(r'[^A-Za-z0-9._-]+')


class MediaError(RuntimeError):
    """The attachment could not be fetched or stored."""


def safe_name(name: str, fallback: str) -> str:
    cleaned = SAFE_NAME.sub('_', (name or '').strip()).strip('._')
    return cleaned or fallback


def attachments_of(reply) -> list[dict]:
    """Attachment metadata of a reply row, ignoring anything unparsable."""
    raw = reply['attachments'] if not isinstance(reply, dict) else reply.get('attachments')
    try:
        items = json.loads(raw or '[]')
    except (TypeError, ValueError):
        return []
    return [item for item in items if isinstance(item, dict)]


def target_dir(channel: str, ts: str) -> Path:
    return MEDIA_DIR / safe_name(channel, 'channel') / safe_name(ts, 'reply')


async def download(reply, fetch, *, channel: str, ts: str) -> list[dict]:
    """Save every attachment of `reply` under `data/media/<channel>/<ts>/`.

    `fetch` performs the authenticated GET and returns the raw bytes; keeping it
    as an argument lets tests exercise the file layout without a network call.
    An attachment without `url_private` cannot be fetched and is skipped, and a
    reply whose files all failed is an error rather than an empty success.
    """
    saved, skipped = [], []
    target = target_dir(channel, ts)
    for index, item in enumerate(attachments_of(reply), start=1):
        url = item.get('url_private') or ''
        if not url:
            skipped.append({**item, 'reason': 'no url_private'})
            continue
        name = safe_name(item.get('name') or '', f'{item.get("kind") or "file"}-{index}')
        if '.' not in name:
            name += mimetypes.guess_extension(item.get('mimetype') or '') or ''
        target.mkdir(parents=True, exist_ok=True)
        path = target / name
        data = await fetch(url)
        if not data:
            skipped.append({**item, 'reason': 'empty response'})
            continue
        path.write_bytes(data)
        saved.append({
            'kind': item.get('kind') or '',
            'name': name,
            'mimetype': item.get('mimetype') or '',
            'path': str(path),
            'bytes': len(data),
        })
    if not saved:
        reason = skipped[0]['reason'] if skipped else 'no attachments'
        raise MediaError(f'Nothing downloaded for {channel}/{ts}: {reason}')
    return saved
