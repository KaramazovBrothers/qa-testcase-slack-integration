import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Optional

if sys.version_info < (3, 10):  # noqa: UP036 - must run before the annotations below
    raise RuntimeError(
        "Python 3.10 or newer is required (found "
        f"{sys.version_info.major}.{sys.version_info.minor}). "
        "The code uses 'X | None' annotations, which older versions reject at import time."
    )

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator
from typing import Literal
from app.mentions import normalize_mentions, format_mentions

from app import slack_client
from app.slack_client import post_message, thread_message_ts
from app.slack_client import SlackTokenRejected
from app import webview_apk
from app.slack_oauth import build_authorize_url, exchange_code
from app.slack_routes import RouteNotConfigured, configured_regions, get_slack_route

load_dotenv()

from app import slack_events, storage, slack_history, slack_oauth_state, slack_people
from app import case_images, slack_stream
from app.current_user import CurrentUserId
from app.local_api import router as local_router
from app.workspace_api import router as workspace_router
from app.webview_api import router as webview_router
from app.case_images_api import router as images_router
from app.local_access import LocalAccessMiddleware


@asynccontextmanager
async def lifespan(app):
    storage.initialize()
    # Both logs only exist to de-duplicate and to replay recent events; without
    # this they grow with every message in every subscribed channel, forever.
    try:
        slack_stream.prune_all()
    except Exception:  # a housekeeping failure must never stop the app
        pass
    yield


def mark_token_rejected(exc: SlackTokenRejected, user_id: int):
    """Forget a token Slack itself refused, so the UI asks to reconnect."""
    storage.mark_slack_token_invalid(user_id)
    return HTTPException(status_code=401, detail=str(exc))


app = FastAPI(title="QA Testcase Slack Integration", lifespan=lifespan)
app.add_middleware(LocalAccessMiddleware)
app.include_router(workspace_router)
app.include_router(local_router)
app.include_router(webview_router)
app.include_router(images_router)


@app.get("/app", include_in_schema=False)
async def workspace():
    return FileResponse(BASE_DIR / "static" / "workspace.html", media_type="text/html")


# Built assets: `scripts/build_static.py` writes these from static-src/.
ASSETS = {
    "workspace.js": "application/javascript",
    "workspace.css": "text/css",
    "generator.js": "application/javascript",
    "generator.css": "text/css",
}


@app.get("/app/{asset}", include_in_schema=False)
async def workspace_asset(asset: str):
    media_type = ASSETS.get(asset)
    if media_type is None:
        raise HTTPException(404, "Not found")
    return FileResponse(BASE_DIR / "static" / asset, media_type=media_type)


@app.get("/api/slack-status")
async def slack_status(user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Whether the current user personally connected Slack."""
    return {"connected": storage.get_slack_token(user_id) is not None}


@app.get("/api/slack-diagnostics")
async def slack_diagnostics(user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Report the identity and scopes Slack actually granted this user."""
    token = require_slack_token(user_id)
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            "https://slack.com/api/auth.test",
            headers={"Authorization": f"Bearer {token}"},
        )
        data = response.json()
    stored = storage.get_slack_identity(user_id)
    return {
        "ok": data.get("ok"),
        "team": data.get("team"),
        "team_id": data.get("team_id"),
        "user": data.get("user"),
        "user_id": data.get("user_id"),
        "stored_slack_user_id": stored.get("slack_user_id"),
        "stored_scopes": stored.get("scopes"),
        "issued_at": stored.get("issued_at"),
        "granted_scopes": [s for s in (response.headers.get("x-oauth-scopes") or "").split(",") if s],
        "error": data.get("error"),
    }


BASE_DIR = Path(__file__).resolve().parent


class GeneratedCase(BaseModel):
    case_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(default_factory=list, max_length=500)
    title: str
    text: str
    comment: str = ""
    request_text: Optional[str] = Field(default=None, max_length=2000)
    # Set for WebView cases: the build of this licence rides along in the thread.
    licence: Optional[Literal["com", "pinco", "zazino"]] = None
    # Screenshot of the method as the tester sees it; sent right after the case
    # body so it reads as "this is what the case looks like".
    image_id: Optional[int] = Field(default=None, gt=0)

    @field_validator("licence", mode="before")
    @classmethod
    def _blank_licence_is_none(cls, value):
        # The workspace sends "" for cases that need no APK. An empty string is
        # not a licence, and rejecting it turned a normal send into a 422.
        if isinstance(value, str) and not value.strip():
            return None
        return value


class SendCasesRequest(BaseModel):
    region: str
    cases: list[GeneratedCase]
    mention_users: Optional[list[str]] = Field(default=None, max_length=100)
    operation: Literal["deposit", "payout"] = "deposit"
    request_text: Optional[str] = Field(default=None, max_length=2000)


class ResolvePeopleRequest(BaseModel):
    entries: list[str] = Field(default_factory=list, max_length=100)
    refresh: bool = False


class AddPersonRequest(BaseModel):
    entry: str = Field(min_length=1, max_length=300)
    region: str = Field(min_length=1, max_length=8)
    name: Optional[str] = Field(default=None, max_length=200)


class ForgetPersonRequest(BaseModel):
    member_id: str = Field(min_length=1, max_length=80)


@app.get("/api/slack/people")
async def slack_people_directory(region: str = "", user_id: CurrentUserId = storage.LOCAL_USER_ID) -> dict:
    """The shared people directory, optionally limited to one region.

    The region is matched against the configured Slack routes, not against the
    generator's dropdown: a region that exists in `config/slack_routes.json` is
    a real region even when the generator does not offer it.
    """
    if region:
        code = region.strip().upper()
        if code not in configured_regions():
            raise HTTPException(status_code=400, detail=f"Unknown region: {region}")
        people = slack_people.in_region(code)
        return {"people": people, "names": {p["id"]: p["name"] or p["id"] for p in people}}
    return {"names": slack_people.all_cached()}


@app.post("/api/slack/people")
async def slack_people_lookup(
    payload: ResolvePeopleRequest, user_id: CurrentUserId = storage.LOCAL_USER_ID
) -> dict:
    """Turn pasted profile links/IDs into member IDs plus readable names.

    Accepts exactly what a person copies out of Slack, so nobody has to know
    that a member ID exists. A missing token or a Slack error leaves the ID
    stored and simply omits the name.
    """
    try:
        member_ids = normalize_mentions(payload.entries)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    token = storage.get_slack_token(user_id)
    people = []
    for member_id in member_ids:
        name = await slack_people.resolve(token, member_id, refresh=payload.refresh)
        people.append({"id": member_id, "name": name or "", "label": name or member_id})
    return {"people": people, "names": {p["id"]: p["label"] for p in people}}


@app.post("/api/slack/people/directory")
async def slack_people_add(
    payload: AddPersonRequest, user_id: CurrentUserId = storage.LOCAL_USER_ID
) -> dict:
    """Save one person to the shared directory under a region.

    The name comes from Slack when `users:read` is granted, otherwise from the
    caller. An entry that cannot be resolved is still saved by ID: the mention
    works, only the label is missing.
    """
    try:
        member_ids = normalize_mentions([payload.entry])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not member_ids:
        raise HTTPException(status_code=400, detail="No person to add")

    member_id = member_ids[0]
    name = (payload.name or "").strip()
    if not name:
        token = storage.get_slack_token(user_id)
        name = (await slack_people.resolve(token, member_id) or "").strip()
    slack_people.remember(member_id, name, region=payload.region, from_slack=not payload.name)
    return {"ok": True, "id": member_id, "name": name, "region": payload.region}


@app.delete("/api/slack/people/directory")
async def slack_people_forget(
    payload: ForgetPersonRequest, user_id: CurrentUserId = storage.LOCAL_USER_ID
) -> dict:
    """Remove one person from the shared directory."""
    removed = slack_people.forget(payload.member_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Person not found in the directory")
    return {"ok": True, "removed": payload.member_id}


@app.get("/", response_class=HTMLResponse)
async def home(user_id: CurrentUserId = storage.LOCAL_USER_ID) -> str:
    connected = storage.get_slack_token(user_id) is not None
    return f"""
    <html>
      <body style="font-family: sans-serif; max-width: 760px; margin: 40px auto;">
        <h1>QA Testcase Slack Integration</h1>
        <p>Slack connected: <strong>{connected}</strong></p>
        <p><a href="/slack/oauth/start">Connect Slack</a></p>
        <p><a href="/app">Open QA workspace</a></p>
        <p><a href="/generator">Open testcase generator</a></p>
      </body>
    </html>
    """


@app.get("/generator")
async def generator() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "generator.html", media_type="text/html")


@app.get("/slack/oauth/start")
async def slack_oauth_start(user_id: CurrentUserId = storage.LOCAL_USER_ID) -> RedirectResponse:
    """Begin authorization for the signed-in user.

    The state is stored against that user, so the callback can only bind a
    token to whoever started this specific flow.
    """
    try:
        url, state = build_authorize_url()
    except KeyError as exc:
        raise HTTPException(status_code=500, detail=f"Missing env var: {exc.args[0]}") from exc
    slack_oauth_state.issue_state(user_id, state)
    return RedirectResponse(url)

@app.get("/slack/oauth/callback", response_class=HTMLResponse)
async def slack_oauth_callback(code: str, state: str) -> str:
    user_id = slack_oauth_state.consume_state(state)
    if user_id is None:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")

    data = await exchange_code(code)
    authed_user = data.get("authed_user") or {}
    token = authed_user.get("access_token")
    if not token:
        raise HTTPException(status_code=500, detail="Slack did not return a user access token")

    # One token per user row: two people authorizing never share a token.
    storage.save_slack_token(
        user_id,
        token,
        slack_user_id=authed_user.get("id"),
        team_id=(data.get("team") or {}).get("id"),
        scopes=data.get("scope") or authed_user.get("scope"),
    )
    return '<p>Slack connected. <a href="/">Back</a></p>'


def require_slack_token(user_id: int = storage.LOCAL_USER_ID) -> str:
    token = storage.get_slack_token(user_id)
    if not token:
        raise HTTPException(status_code=401, detail="Connect Slack first")
    return token


async def slack_call(coro, user_id: int):
    """Run one Slack call; a refused token is dropped before the error surfaces."""
    try:
        return await coro
    except SlackTokenRejected:
        storage.mark_slack_token_invalid(user_id)
        raise


@app.post("/slack/events", include_in_schema=False)
async def slack_events_endpoint(request: Request) -> JSONResponse:
    """Slack Events API receiver.

    Public by design (Slack posts from its own servers), so the request is
    authenticated by the signing secret instead of the local-access middleware.
    The database transaction runs off the event loop. Return success only
    after durable storage; failed attempts can safely be retried by Slack.
    """
    body = await request.body()
    try:
        slack_events.verify_signature(
            os.getenv("SLACK_SIGNING_SECRET"),
            request.headers.get("x-slack-request-timestamp"),
            request.headers.get("x-slack-signature"),
            body,
        )
    except slack_events.SignatureError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=401)

    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        return JSONResponse({"detail": "Invalid JSON"}, status_code=400)

    if payload.get("type") == "url_verification":
        # Slack checks the URL before enabling subscriptions.
        return JSONResponse({"challenge": payload.get("challenge", "")})

    from starlette.concurrency import run_in_threadpool
    result = await run_in_threadpool(
        slack_events.handle_event, payload,
        retry_num=request.headers.get("x-slack-retry-num"),
    )
    return JSONResponse({"ok": True, **result})


@app.exception_handler(SlackTokenRejected)
async def slack_token_rejected_handler(request: Request, exc: SlackTokenRejected):
    """A refused token is a reconnect prompt, not a server error.

    Whoever held the token (the current user) sees `reconnect: true`; the token
    is also dropped by `require_slack_token`, so the next status call already
    answers `connected: false` and the UI offers the OAuth link again.
    """
    return JSONResponse(
        {"detail": str(exc), "error": exc.error, "reconnect": True},
        status_code=401,
    )


@app.post("/slack/send-cases")
async def slack_send_cases(payload: SendCasesRequest, user_id: CurrentUserId = storage.LOCAL_USER_ID) -> dict:
    user_token = require_slack_token(user_id)

    if not payload.cases:
        raise HTTPException(status_code=400, detail="No generated cases")

    try:
        channel_id, configured_users = get_slack_route(payload.region)
    except RouteNotConfigured as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # Who gets pinged is decided per send and never defaulted: an empty list
    # posts the case without notifying anybody, which is a valid choice.
    try:
        user_ids = normalize_mentions(payload.mention_users or [])
        mentions = format_mentions(user_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    operation = "выплаты" if payload.operation == "payout" else "депозита"
    request_text = payload.request_text.strip() if payload.request_text is not None else f"Просьба провести тест {operation}."

    slack_history.validate_case_ids((case_id for case in payload.cases for case_id in case.case_ids), user_id)
    # Resolve every picture before posting anything: a missing image must stop
    # the send instead of leaving a half-delivered case in the thread.
    pictures = {}
    for case in payload.cases:
        if case.image_id:
            picture = case_images.read_image(case.image_id, user_id)
            if picture is None:
                raise HTTPException(status_code=404, detail="Case image not found")
            pictures[case.image_id] = picture
    deliveries = []
    sent = 0
    thread_ts_values: list[str] = []

    for case in payload.cases:
        # A case without its own request still pings the tester with the same
        # wording: the notice is a fixed two lines, never just the bare title.
        case_request = case.request_text.strip() if case.request_text is not None else ""
        if not case_request:
            case_request = "\n".join(part for part in [request_text, case.title] if part)
        parent_text = " ".join(part for part in [mentions, case_request] if part)
        parent = await slack_call(post_message(user_token, channel_id, parent_text or case.title), user_id)
        thread_ts = parent.get("ts")
        if not thread_ts:
            raise HTTPException(status_code=500, detail="Slack did not return parent message ts")

        message = f"{case.title}\n\n{case.text}"
        # Body, picture and the WebView build are one thread message: one
        # `completeUploadExternal` call with every file and the case body as its
        # comment. Separate uploads opened extra thread entries that read as new
        # answers, and Slack cannot attach a file to an already posted message.
        picture = pictures.get(case.image_id) if case.image_id else None
        files = []
        if picture is not None:
            # A full-page screenshot would take over the thread; the picture is
            # only a hint of what the method looks like, so it goes out small.
            thumb = case_images.for_slack(picture)
            files.append((thumb["filename"], thumb["content"]))
        build = webview_apk.read_apk(case.licence) if case.licence else None
        if build:
            files.append((build["filename"], build["content"]))
        if files:
            posted = await slack_call(slack_client.upload_files(
                user_token, channel_id, files,
                thread_ts=thread_ts, initial_comment=message,
            ), user_id)
            # files.completeUploadExternal answers with the files it shared and
            # never with the message `ts`, so the body it just posted is found
            # in the thread by its own first line.
            case_ts = await slack_call(
                thread_message_ts(user_token, channel_id, thread_ts, message), user_id)
            preview = {"channel": channel_id, "ts": case_ts}
        else:
            posted = await slack_call(post_message(user_token, channel_id, message, thread_ts=thread_ts), user_id)
            preview = posted
        case_ts = preview.get("ts")
        if case.case_ids:
            # Commit channel/ts before lookup (or the optional instructions reply).
            # `thread_ts` is what Slack sends back on every reply in this thread.
            send_id = slack_history.record_send(
                case.case_ids, preview, user_id, thread_ts=thread_ts,
                own_ts=[thread_ts] + ([case_ts] if case_ts else []),
            )
            delivery = await slack_history.resolve_permalink(user_token, send_id, user_id)
            deliveries.append({**delivery, "case_ids": list(dict.fromkeys(case.case_ids))})

        if files and case.case_ids:
            # The shared files belong to our own message; their ids keep the
            # upload from coming back as a tester's reply.
            for file in posted.get("files") or []:
                slack_history.append_own_message(send_id, file.get("id"), user_id)

        if case.comment.strip():
            posted_note = await slack_call(post_message(
                user_token, channel_id,
                f"Дополнительная информация:\n{case.comment.strip()}",
                thread_ts=thread_ts,
            ), user_id)
            if case.case_ids:
                # Our own note must not come back as a "reply".
                slack_history.append_own_message(send_id, posted_note.get("ts"), user_id)

        thread_ts_values.append(thread_ts)
        sent += 1

    return {
        "ok": True,
        "sent": sent,
        "channel_id": channel_id,
        "mentioned_users": user_ids,
        "thread_ts": thread_ts_values,
        "deliveries": deliveries,
    }


