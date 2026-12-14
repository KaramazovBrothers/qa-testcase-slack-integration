# QAHelper

Generates QA test cases and sends them to Slack.

The application has two screens: the case generator (`/`) and the workspace
(`/app`), where saved sets are posted to the Slack channel of their region.
Replies from the thread are pulled back over SSE.

- Backend: FastAPI + uvicorn, PostgreSQL 16 (the only supported database).
- Frontend: ES modules in `static-src/`; the built bundle lives in `app/static/`.
- Database schema: created and upgraded automatically on start (version 14).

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

The default is one worker. Reply streams poll a PostgreSQL outbox and can see
committed events from other workers; correctness does not depend on process memory.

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
Case-owned threads retain their Slack team ID. Events match that team, channel
and thread, and browser subscriptions expose only the authenticated owner's discussions.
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
   `users:read`, `reactions:read`.
5. Fill `config/slack_routes.json` — `channel_id` and `user_ids` per region. The
   file is already in the repository; edit the values in place.
6. Open `/slack/oauth/start` and authorize.
7. Events API (needed for replies from threads): Request URL
   `<address>/slack/events`, subscription to `message.channels`.
8. Marking evidence in a thread: add **Event Subscriptions → Subscribe to bot
   events on behalf of users** entries `reaction_added` and `reaction_removed`.
   The same OAuth screen must allow the user scope `reactions:read`. No bot
   token, no `reactions:write`: the app only reads the mark, it never adds a
   reaction of its own.
9. After changing scopes, every tester must authorize again — Slack keeps the
   old grant until the user re-consents. `/api/slack-diagnostics` shows the
   scopes actually granted.
10. The mark itself is configured by `QA_EVIDENCE_REACTION` (default
    `dart` 🎯): one reaction identifies evidence, any other reaction is ignored.

---

## Docker

Demo/pilot (application plus a local PostgreSQL):

```sh
cp .env.example .env
docker compose --profile demo up -d          # app + db
```

Production (external managed PostgreSQL):

```sh
docker compose up -d app
```

In both cases `QAHELPER_DATABASE_URL` comes from `.env`. The port is published
only on `127.0.0.1:8000` — a reverse proxy is expected in front of it.

---

## Slack thread relations and the v14 upgrade

```mermaid
erDiagram
    users ||--o{ tasks : owns
    tasks ||--|| case_sets : contains
    case_sets ||--o{ test_cases : contains
    test_cases ||--o{ slack_threads : discussions
    users ||--o{ slack_threads : owns
    slack_threads ||--o{ slack_replies : replies
    slack_replies ||--o{ slack_reply_reads : read_marks
    users ||--o{ slack_reply_reads : acknowledges
    slack_threads ||--o{ slack_send_threads : audit_links
    slack_sends ||--o{ slack_send_threads : deliveries
```

`slack_threads.case_id` is the authoritative relation. The set follows through
`test_cases.set_id`; it is not duplicated on the thread. A case may have multiple
Slack threads. `(case_id, team_id, channel, thread_ts)` identifies its discussion.
A physical Slack thread shared with several cases has a discussion for each case,
so their acknowledgements remain independent. Owner checks are enforced in the DB.

`slack_replies.thread_id` is required. `send_id` is nullable legacy provenance,
not routing: deleting a send leaves the discussion and replies intact. The old
`slack_send_cases` links remain for send-history UI compatibility. Deleting a
case itself still deletes its discussions, as before. New events and read-state
notifications use `thread_id`, and reply deduplication uses `(thread_id, ts)`.

The transactional migration preserves original reply IDs, text, author,
attachments and server read marks. For a legacy send linked to multiple cases,
it retains the original ID on the first case and copies the reply and all its
read marks for the others. Startup applies it once. Orphan replies or ambiguous
same-case/thread/timestamp duplicates abort and roll back; repair those legacy
links explicitly rather than discarding records. The migration takes table
locks, so schedule a maintenance window and do not mix old and new app versions.

Before upgrading an existing deployment:

1. Stop old application instances and back up PostgreSQL with `pg_dump -Fc`
   using your managed connection settings. Keep the dump outside the repository
   and verify it can be restored. Do not remove the PostgreSQL data volume.
2. Build the new image: `docker compose build app`.
3. Validate against that database without committing:
   `docker compose run --rm --no-deps app python -m app.thread_migration --check`.
4. Apply explicitly:
   `docker compose run --rm --no-deps app python -m app.thread_migration`.
5. Start `docker compose up -d app`, verify readiness and existing discussions,
   then test a new Slack reply and explicit acknowledgement.

For a local virtualenv, the same commands are `.venv/bin/python -m
app.thread_migration --check` and `.venv/bin/python -m app.thread_migration`.
The module loads `.env`. Startup also applies the migration automatically if
step 4 was skipped. `--check` rolls back table changes; PostgreSQL sequences may
advance during a dry run. Rolling back application code alone is unsafe after
v14: use the matching database backup, accounting for any replies received since.

The existing Dockerfile copies `app/`, so the migration is included with no new
packages or volume. Readiness waits for initialization; the startup grace period
is 60 seconds. Proxy buffering must be off for `/api/tasks/reply-stream` and
legacy set streams. This repository has no `.gitlab-ci.yml`; the local regression
gate is shared by the personal and corporate remotes.

---

## Services

The application ships two services that share the database and the login but
not their code:

| Service | What it does | Code |
|---|---|---|
| Generator | builds cases, posts them to Slack, shows the workspace | `app/main.py`, `app/local_api.py`, `app/slack_*.py`, `static-src/generator/` |
| Report | builds the Confluence test-conclusion page | `app/report/`, `static-src/report/` |

`scripts/check.sh` runs the checks of both services. `scripts/check_service_boundary.py`
fails when one service imports the other, so a change in one cannot break the
other at runtime. Shared infrastructure only: `app/storage.py`,
`app/current_user.py`, `app/local_access.py`, `app/db_adapter.py`,
`app/pg_schema.py`.

## Checks

```sh
sh scripts/check_before_changes.sh   # the regression gate
sh scripts/check.sh                  # the same checks without the gate wrapper
```

The gate is the single definition of "green": there is no hosted CI, so run it
before every commit. It performs:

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
  report/     Confluence report service (own router, no generator imports)
  static/     built frontend (committed)
static-src/   frontend sources: generator/ and report/ are independent bundles
config/       slack_routes.json — region to channel; README with the format
scripts/      check.sh, service boundary, static build, git hooks
tests/        generator/ and report/ test suites, js/ frontend tests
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
