# QAHelper

Generates QA test cases and sends them to Slack.

The application has two screens: the case generator (`/`) and the workspace
(`/app`), where saved sets are posted to the Slack channel of their region.
Replies from the thread are pulled back over SSE.

- Backend: FastAPI + uvicorn, PostgreSQL 16 (the only supported database).
- Frontend: ES modules in `static-src/`; the built bundle lives in `app/static/`.
- Database schema: created and upgraded automatically on start (version 13).

---

## Requirements

| Component | Version | Purpose |
|---|---|---|
| Python | 3.11+ (developed on 3.11) | backend |
| PostgreSQL | 16 | the only supported database |
| Node.js | 22 (frontend development only) | builds `app/static/generator.js`, runs tests |
| Docker | optional | running through `docker compose` |

`QAHELPER_DATABASE_URL` is **required**: the application refuses to start without it.

---

## Quick start (local)

```sh
git clone https://github.com/KaramazovBrothers/qa-testcase-slack-integration.git
cd qa-testcase-slack-integration

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Database
createdb qahelper
export QAHELPER_DATABASE_URL=postgresql:///qahelper

# Slack configuration (optional when Slack is not used)
cp .env.example .env
$EDITOR .env

# Run
uvicorn app.main:app --workers 1 --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

> **`--workers 1` is required.** The Slack reply stream (SSE) keeps its
> subscribers in process memory; a second worker silently loses live replies for
> half the tabs. The same constraint is recorded in `docker-compose.yml`.

The schema is created on the first start, nothing has to be applied by hand.

Readiness check: `GET /` answers `200` only once the schema is ready.

---

## Environment variables

All values live in `.env` (the file is in `.gitignore`). Template: `.env.example`.

Only `QAHELPER_DATABASE_URL` is mandatory — the PostgreSQL connection string,
without it the application does not start. Tests use
`QAHELPER_TEST_DATABASE_URL`: a separate database in which every test gets its
own schema.

Slack needs `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET` and `SLACK_REDIRECT_URI`
(the address `<host>/slack/oauth/callback`); `POST /slack/events` additionally
needs `SLACK_SIGNING_SECRET`, without it every event is rejected with 401.

Optional: `QAHELPER_ACCESS_MODE=proxy` when the application runs behind the
corporate SSO proxy, and `QAHELPER_IDENTITY_HEADER` — the header carrying the
user e-mail that the proxy sets.

For a shared deployment, `proxy` mode is required: local mode deliberately uses
one local account. Only the authenticating proxy may reach the backend, and it
must overwrite the identity header. Each account's Slack OAuth token and team
are stored separately; a token alone does not establish a browser identity.

Slack replies use HTTP Event Subscriptions (`/slack/events`), not Socket Mode.
Recorded sends retain their Slack team ID. Events match that team, channel and
thread, and browser subscriptions expose only the authenticated owner's sends.
Replies and their durable SSE notifications commit in one transaction.
The browser reconciles server state on connection and periodically, including
when a different server worker received the Slack event.

Unread state is stored in PostgreSQL per user and reply. Saving, opening a task,
or reloading never acknowledges replies. Each thread's button acknowledges only
the displayed reply IDs, so a concurrent answer stays unread. Schema upgrades
run on application startup. Existing browser-only read marks are not imported:
old replies without a server acknowledgement initially appear unread.

Temporary regression checkpoint: before editing and after finishing changes, run
`sh scripts/check_before_changes.sh`. It runs the complete existing check suite,
including reply ownership, retry/transaction handling, persistent read state and
DOM behaviour. It requires the project `.venv`, npm dependencies and a reachable
test PostgreSQL database (`QAHELPER_TEST_DATABASE_URL`, default
`postgresql:///qahelper_test`). Missing dependencies or failed tests stop the gate;
it never restarts the application or sends messages to Slack. Live Slack delivery
still needs a separate manual check. The legacy comparison remains optional via
`LEGACY_GENERATOR`, as in `scripts/check.sh`.

Slack channels are defined in `config/slack_routes.json`, which is tracked in
the repository and already filled in; the format is described in
`config/README.md`.

---

## Slack

1. Create an application at <https://api.slack.com/apps>.
2. Basic Information → App Credentials → copy `Client ID`, `Client Secret` and
   `Signing Secret` into `.env`.
3. OAuth & Permissions → Redirect URL: `<public address>/slack/oauth/callback`.
4. User token scopes: sending messages, uploading files, reading thread history,
   `users:read`.
5. Fill `config/slack_routes.json` — `channel_id` and `user_ids` per region. The
   file is already in the repository; edit the values in place.
6. Open `/slack/oauth/start` and authorize.
7. Events API (needed for replies from threads): Request URL
   `<address>/slack/events`, subscription to `message.channels`.

---

## Docker

Demo/pilot (application plus a local PostgreSQL):

```sh
cp .env.example .env
docker compose up -d          # app + db
```

Production (external managed PostgreSQL):

```sh
docker compose --profile app up -d app
```

In both cases `QAHELPER_DATABASE_URL` comes from `.env`. The port is published
only on `127.0.0.1:8000` — a reverse proxy is expected in front of it.

---

## Checks

```sh
sh scripts/check.sh
```

The script is the single definition of "green": there is no hosted CI, so run
it before every commit. It performs:

1. validation of the frontend module graph;
2. the committed bundle matches its sources;
3. Python tests against PostgreSQL;
4. frontend unit tests (`node --test`);
5. every source module loads.

Individually:

```sh
npm test                                         # frontend only
QAHELPER_TEST_DATABASE_URL=postgresql:///qahelper_test \
  .venv/bin/python -m unittest discover -s tests  # Python only
```

### Tests and the database

The tests require PostgreSQL. Every test creates its own schema and drops it
afterwards, so the `qahelper_test` database is created once:

```sh
createdb qahelper_test
```

---

## Layout

```
app/          backend: FastAPI, storage (psycopg), Slack, generation
  static/     built frontend (committed)
static-src/   frontend sources (ES modules)
config/       slack_routes.json — region to channel; README with the format
scripts/      check.sh, static build, git hooks
tests/        unittest + node --test
```

The frontend is rebuilt after changes in `static-src/`:

```sh
python3 scripts/build_static.py          # build
python3 scripts/build_static.py --check  # verify the bundle is current
```

`app/static/workspace.js` is maintained **by hand**; `build_static.py` does not
overwrite it.

---

## Git hooks

The repository ships local hooks (`.githooks/`):

- `pre-commit` — `gitleaks` over the staged changes;
- `pre-push` — blocks branch deletion and force-push (non-fast-forward).

Enable them once after cloning:

```sh
git config --local core.hooksPath .githooks
```

`gitleaks` is required (`brew install gitleaks`).

---

## License

Internal project.
