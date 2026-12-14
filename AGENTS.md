<!-- codebase-memory-mcp:start -->
For structural codebase exploration, use the installed `codebase-memory` skill.
<!-- codebase-memory-mcp:end -->

## Two services, one repository

The repository hosts two independent services:

| Service | Code | Agent |
|---|---|---|
| Case generator | `app/main.py`, `app/local_api.py`, `app/slack_*.py`, `app/webview_*`, `static-src/generator/` | `.github/agents/generator-service.agent.md` |
| Confluence report | `app/report/`, `static-src/report/`, `docs/confluence-report/` | `.github/agents/report-service.agent.md` |

- Pick the agent by the task type; `.github/agents/service-router.agent.md`
  explains the mapping.
- `scripts/check.sh` checks both services; `scripts/check_service_boundary.py`
  fails when one service imports the other. Shared modules only: `app/storage.py`,
  `app/current_user.py`, `app/local_access.py`, `app/db_adapter.py`,
  `app/pg_schema.py`.
- Report work lives on `feature/new-service`; generator work stays on the
  generator branch. Before merging the branches run `sh scripts/check_before_changes.sh`.
- `docs/confluence-report/PLAN.md` is the plan of the report service (phases
  A–F) and the three checklists next to it describe the page per direction.

## Temporary regression gate

Before changing application code, run `sh scripts/check_before_changes.sh`.
Run it again after the changes. If the baseline fails, report and investigate
the failure before proceeding with unrelated changes. Do not remove or weaken
regression assertions just to obtain a passing result.

Preserve these contracts:
- Slack workspace and application user ownership isolate replies and streams.
- Duplicate deliveries do not duplicate replies; a failed first delivery can retry.
- Replies and durable notifications are written atomically.
- Saving, opening a task, switching tasks and reloading do not acknowledge replies.
- Only an explicit thread button changes read state, for the displayed reply IDs.
- Replies arriving concurrently with acknowledgement remain unread.
- Closed tasks show their own persistent unread counts.

The gate uses disposable PostgreSQL schemas and mocked Slack calls. It does not
prove that the live Slack subscription, tunnel or production deployment is healthy.
