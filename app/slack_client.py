import asyncio
import time

import httpx

SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"

# A file shared into a thread appears in `conversations.replies` only after a
# short indexing delay, so the message that carries it is read a few times.
THREAD_READ_ATTEMPTS = 6
THREAD_READ_DELAY_SECONDS = 1.0

# Slack answers these when the person must authorize the app again. They are
# kept distinct from ordinary failures so the caller can forget the token
# instead of showing the same error on every request.
TOKEN_REVOKED_ERRORS = {
    "token_revoked", "token_expired", "invalid_auth", "not_authed",
    "account_inactive", "user_is_bot", "missing_scope",
}


class SlackTokenRejected(RuntimeError):
    """The stored user token is no longer usable; reconnect Slack."""

    def __init__(self, error: str):
        super().__init__(
            "Slack token rejected (" + (error or "unknown_error") +
            "). Reconnect Slack to authorize this app again."
        )
        self.error = error


def token_rejected(error) -> SlackTokenRejected | None:
    return SlackTokenRejected(str(error)) if str(error) in TOKEN_REVOKED_ERRORS else None


async def post_message(
    user_token: str,
    channel_id: str,
    text: str,
    thread_ts: str | None = None,
) -> dict:
    headers = {
        "Authorization": f"Bearer {user_token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    payload = {"channel": channel_id, "text": text}
    if thread_ts:
        payload["thread_ts"] = thread_ts

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(SLACK_POST_MESSAGE_URL, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

    if not data.get("ok"):
        error = data.get("error", "unknown_error")
        raise token_rejected(error) or RuntimeError(f"Slack API failed: {error}")
    return data


async def get_permalink(user_token: str, channel_id: str, message_ts: str) -> str:
    """Resolve an existing message; never post or retry a message here."""
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            'https://slack.com/api/chat.getPermalink',
            headers={'Authorization': f'Bearer {user_token}'},
            params={'channel': channel_id, 'message_ts': message_ts},
        )
        response.raise_for_status()
        data = response.json()
    if not data.get('ok'):
        raise RuntimeError('Slack permalink lookup failed')
    permalink = data.get('permalink')
    return _validated_permalink(permalink)


async def download_private_file(user_token: str, url_private: str) -> bytes:
    """Fetch a Slack-hosted file with the token, following Slack's redirect.

    `url_private` is only readable with the user token; the HTML error page
    Slack returns for an unauthorised request must never be saved as evidence,
    so a page that is not the file raises instead of returning bytes.
    """
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        response = await client.get(
            url_private,
            headers={'Authorization': f'Bearer {user_token}'},
        )
        response.raise_for_status()
    ctype = (response.headers.get('content-type') or '').lower()
    if ctype.startswith('text/html'):
        raise RuntimeError('Slack returned a page instead of the file')
    return response.content


async def channel_messages_with_replies(user_token: str, channel_id: str) -> list[dict]:
    """Channel messages of the last week that carry a thread.

    Used only when a recorded thread no longer resolves in Slack: the case body
    may still sit in the channel as a root message, and this lets the delete
    find it instead of leaving it behind.
    """
    oldest = str(int(time.time()) - 7 * 24 * 3600)
    found: list[dict] = []
    async with httpx.AsyncClient(timeout=20) as client:
        cursor = None
        for _ in range(5):  # five pages of 200 messages is far beyond a QA day
            params = {'channel': channel_id, 'limit': 200, 'oldest': oldest}
            if cursor:
                params['cursor'] = cursor
            response = await client.get(
                'https://slack.com/api/conversations.history',
                headers={'Authorization': f'Bearer {user_token}'},
                params=params,
            )
            response.raise_for_status()
            data = response.json()
            if not data.get('ok'):
                raise RuntimeError(f"Slack history failed: {data.get('error', 'unknown_error')}")
            found.extend(m for m in data.get('messages') or [] if m.get('thread_ts'))
            cursor = (data.get('response_metadata') or {}).get('next_cursor')
            if not cursor:
                break
    return found


def _validated_permalink(permalink) -> str:
    from urllib.parse import urlsplit
    if not isinstance(permalink, str):
        raise ValueError('Slack did not return a permalink')
    url = urlsplit(permalink)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or not any(url.hostname == domain or url.hostname.endswith('.' + domain)
                       for domain in ('slack.com', 'slack-gov.com'))):
        raise ValueError('Slack returned an invalid permalink')
    return permalink


async def list_thread_replies(user_token: str, channel_id: str, thread_ts: str) -> list[dict]:
    """Every message in a thread except the parent, oldest first.

    Slack pages replies 1 MB at a time; a case thread is short, but the cursor
    loop keeps a long hand-written discussion from being half-read.
    """
    messages: list[dict] = []
    cursor = None
    async with httpx.AsyncClient(timeout=20) as client:
        while True:
            params = {'channel': channel_id, 'ts': thread_ts, 'limit': 200}
            if cursor:
                params['cursor'] = cursor
            response = await client.get(
                'https://slack.com/api/conversations.replies',
                headers={'Authorization': f'Bearer {user_token}'},
                params=params,
            )
            response.raise_for_status()
            data = response.json()
            if not data.get('ok'):
                raise RuntimeError(f"Slack replies failed: {data.get('error', 'unknown_error')}")
            messages.extend(m for m in data.get('messages') or [] if m.get('ts') != thread_ts)
            cursor = (data.get('response_metadata') or {}).get('next_cursor')
            if not cursor:
                break
    return messages


async def delete_message(user_token: str, channel_id: str, message_ts: str) -> dict:
    """Delete one message; return Slack's answer instead of raising.

    `cant_delete_message` (a reply written by another person) is a normal
    outcome here, so the caller can report what stayed instead of failing.
    """
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            'https://slack.com/api/chat.delete',
            headers={'Authorization': f'Bearer {user_token}',
                     'Content-Type': 'application/json; charset=utf-8'},
            json={'channel': channel_id, 'ts': message_ts},
        )
        response.raise_for_status()
        return response.json()

def _match_message_ts(messages, text: str) -> str | None:
    """The newest message whose text belongs to the case body we posted.

    Slack rewrites a bare URL as `<https://…>` when it renders a message, so the
    whole text never matches verbatim. The first line (the case title) is stable
    and the body is the newest message that starts with it.
    """
    title = text.split("\n", 1)[0]
    for message in reversed(messages):
        candidate = message.get("text") or ""
        if not message.get("ts") or not candidate:
            continue
        if candidate == text or (len(title) >= 12 and candidate.startswith(title)):
            return message["ts"]
    return None


async def upload_files(user_token: str, channel_id: str, files, *,
                       thread_ts: str | None = None,
                       initial_comment: str = "") -> dict:
    """Upload several binaries and share them as ONE message.

    A message can carry more than one file: the `files` list of
    `files.completeUploadExternal` takes every id and posts them together with
    `initial_comment`. One call means one thread message, so the reader sees the
    case body, its picture and the build at once instead of three entries.
    """
    headers = {"Authorization": f"Bearer {user_token}"}
    uploaded = []
    async with httpx.AsyncClient(timeout=120) as client:
        for filename, content in files:
            opened = (await client.get(
                "https://slack.com/api/files.getUploadURLExternal", headers=headers,
                params={"filename": filename, "length": len(content)},
            )).json()
            if not opened.get("ok"):
                raise RuntimeError(f"Slack upload URL failed: {opened.get('error', 'unknown_error')}")
            sent = await client.post(
                opened["upload_url"], files={"file": (filename, content)},
            )
            sent.raise_for_status()
            uploaded.append({"id": opened["file_id"], "title": filename})
        response = await client.post(
            "https://slack.com/api/files.completeUploadExternal",
            headers={**headers, "Content-Type": "application/json; charset=utf-8"},
            json={"files": uploaded, "channel_id": channel_id,
                  "thread_ts": thread_ts, "initial_comment": initial_comment},
        )
        response.raise_for_status()
        completed = response.json()
    if not completed.get("ok"):
        raise RuntimeError(f"Slack upload failed: {completed.get('error', 'unknown_error')}")
    return completed


async def thread_message_ts(user_token: str, channel_id: str, thread_ts: str,
                            text: str) -> str | None:
    """Find the most recent message of a thread whose text is exactly `text`.

    `files.completeUploadExternal` reports which file it shared but never the
    `ts` of the message it created, so the case body it posted has to be found
    in the thread. Matching the whole text keeps a later, similar message from
    being acknowledged by mistake.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        # Slack indexes a freshly shared file with a short delay, so the first
        # read may legitimately miss the message. A few short retries keep the
        # send from failing on that delay alone; a match always wins.
        for attempt in range(THREAD_READ_ATTEMPTS):
            response = await client.get(
                "https://slack.com/api/conversations.replies",
                headers={"Authorization": f"Bearer {user_token}"},
                params={"channel": channel_id, "ts": thread_ts, "limit": 200},
            )
            response.raise_for_status()
            answer = response.json()
            if answer.get("ok"):
                found = _match_message_ts(answer.get("messages") or [], text)
                if found:
                    return found
            if attempt + 1 < THREAD_READ_ATTEMPTS:
                await asyncio.sleep(THREAD_READ_DELAY_SECONDS)
    if not answer.get("ok"):
        raise RuntimeError(f"Slack thread read failed: {answer.get('error', 'unknown_error')}")
    return None


async def upload_file(user_token: str, channel_id: str, filename: str,
                      content: bytes, *, thread_ts: str | None = None,
                      initial_comment: str = "",
                      file_id: str | None = None) -> dict:
    """Upload a binary and share it in a channel or thread.

    Slack retired files.upload; the current flow asks for an upload URL, sends
    the bytes there, then completes the upload. Each step can fail on its own,
    so the caller gets the message that names it.

    `file_id` reuses a file that was already uploaded: completing it again
    shares the same bytes in another place without sending them twice.
    """
    headers = {"Authorization": f"Bearer {user_token}"}
    async with httpx.AsyncClient(timeout=60) as client:
        if file_id:
            opened = {"ok": True, "file_id": file_id}
        else:
            opened = (await client.get(
                "https://slack.com/api/files.getUploadURLExternal", headers=headers,
                params={"filename": filename, "length": len(content)},
            )).json()
            if not opened.get("ok"):
                raise RuntimeError(f"Slack upload URL failed: {opened.get('error', 'unknown_error')}")

            sent = await client.post(
                opened["upload_url"], files={"file": (filename, content)},
            )
            sent.raise_for_status()

        payload = {"files": [{"id": opened["file_id"], "title": filename}]}
        if channel_id:
            payload["channel_id"] = channel_id
        if thread_ts:
            payload["thread_ts"] = thread_ts
        if initial_comment:
            # A file shared in a thread needs text to land in that thread:
            # without it Slack posts the upload without a message body.
            payload["initial_comment"] = initial_comment
        completed = (await client.post(
            "https://slack.com/api/files.completeUploadExternal",
            headers={**headers, "Content-Type": "application/json; charset=utf-8"},
            json=payload,
        )).json()
    if not completed.get("ok"):
        raise RuntimeError(f"Slack upload failed: {completed.get('error', 'unknown_error')}")
    return completed

