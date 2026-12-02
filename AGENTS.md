<!-- codebase-memory-mcp:start -->
For structural codebase exploration, use the installed `codebase-memory` skill.
<!-- codebase-memory-mcp:end -->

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
