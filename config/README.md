# Config

This directory holds the environment-specific Slack configuration:

- `slack_routes.json` — region → channel map. It is committed on purpose so a
  clone works without extra setup. Treat it as internal configuration: it
  contains workspace channel IDs, not secrets.

## Mentions (who gets pinged)

There is no default mention list and no `region_mentions.json` file. Mentions are
explicit per send: the workspace "Люди для тегов в Slack" panel sends
`mention_users` with every case, and the generator does not send tags at all.
An explicitly empty list posts the case without notifying anybody. Slack member
IDs (`U0123456789`) become `<@…>` notifications; usernames and display names are
rendered as plain text.

User lists inside `slack_routes.json` (`user_ids`) are a required key for
routing validation, but the case sender does **not** read them for mentions —
only the explicit `mention_users` payload is pinged. The key may be `[]`.

The people shown for a region come from the `slack_people` table, not from this
file. That directory is a convenience list in the workspace panel: clicking a
name adds it to the current task, «Взять всех из региона» copies the whole
region at once, and nothing is pinged automatically. An entry may also be a
Slack user group (`<!subteam^S…>`), which renders as `@group-name`.

## Channel routing (`slack_routes.json`)

`slack_routes.json` is **in Git**: it carries the real channel IDs so that a
plain clone can send cases without a manual copy step. Each key is a region code
from the generator (`TR`, `KZ`, `RU`, …):

```json
{
  "TR": {"channel_id": "C0123456789", "user_ids": ["U0123456789"]},
  "KZ": {"channel_id": "C0987654321", "user_ids": []}
}
```

- `channel_id` — **required**. Target channel. In Slack: right-click the
  channel → **Copy link**; the ID is the trailing `C…` segment.
- `user_ids` — **required**, may be empty. Who to ping for that region. `[]`
  means the case is posted without notifying anybody, which is a valid choice;
  omitting the key is a configuration error.

Both keys are mandatory and there is **no fallback**: no `default` entry, no
`SLACK_CHANNEL_ID` / `SLACK_MENTION_USER_IDS` from the environment. A region that
is missing, has no channel, or has no `user_ids` makes `POST /slack/send-cases`
answer `409` with `Region <CODE> has no Slack route in config/slack_routes.json`.

The rule exists because sending a QA request to a guessed channel — or pinging a
guessed person — is worse than refusing to send.

The file is read on every send, so edits take effect without a restart.

The app must be invited to each channel (`/invite @YourAppName`) before Slack
delivers `message.channels` / `message.groups` for it; otherwise replies in that
channel's threads never reach `/slack/events`.
