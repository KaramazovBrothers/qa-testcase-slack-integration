# Config

This directory holds the environment-specific Slack configuration:

- `slack_routes.json` — region → channel map. It is committed on purpose so a
  clone works without extra setup. Treat it as internal configuration: it
  contains workspace channel IDs, not secrets.
- `slack_manifest.evidence.json` — fragment of the Slack app manifest that
  enables reading the evidence mark (scope `reactions:read`, events
  `reaction_added` / `reaction_removed`). Merge it into the existing manifest at
  <https://api.slack.com/apps>; do not replace the whole manifest.

## Evidence mark (реакция в треде)

The tester marks the reply that holds the proof (video or picture) with one
reaction. The app reads the reaction through the Events API; it never adds a
reaction of its own, so no `reactions:write` scope and no bot token are needed.

- Reaction: `QA_EVIDENCE_REACTION`, default `dart` (🎯).
- Event `reaction_added` → the message becomes evidence.
- Event `reaction_removed` → the mark is cleared.
- The message is found by `(channel, ts)`, the same key `slack_replies` already
  uses, so no extra lookup is required.
- Any other reaction is ignored. A reaction on a message without a picture or a
  video is recorded with the reason and does not become evidence.

After adding the scope, every tester has to authorize the app again; the old
grant keeps the previous scope list. `/api/slack-diagnostics` shows what Slack
actually granted.


## Mentions (who gets pinged)

There is no default mention list and no `region_mentions.json` file. Mentions are
explicit per send: the workspace "People to tag in Slack" panel sends
`mention_users` with every case, and the generator does not send tags at all.
An explicitly empty list posts the case without notifying anybody. Slack member
IDs (`U0123456789`) become `<@…>` notifications; usernames and display names are
rendered as plain text.

User lists inside `slack_routes.json` (`user_ids`) are a required key for
routing validation, but the case sender does **not** read them for mentions —
only the explicit `mention_users` payload is pinged. The key may be `[]`.

The shared people directory behind that panel is not kept in this directory: it
lives in the `slack_people` table of the database and is filled from the UI.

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
- `user_ids` — **required**, may be empty. Documentation of who owns the
  region; it is **not** used for pinging. Omitting the key is a configuration
  error, but its content never changes who gets notified.

Both keys are mandatory and there is **no fallback**: no `default` entry, no
`SLACK_CHANNEL_ID` / `SLACK_MENTION_USER_IDS` from the environment. A region that
is missing, has no channel, has no `user_ids`, or has a `user_ids` that is not a
list makes `POST /slack/send-cases` answer `409` with
`Region <CODE> has no Slack route in config/slack_routes.json`.

The rule exists because sending a QA request to a guessed channel — or pinging a
guessed person — is worse than refusing to send.

The file is read on every send, so edits take effect without a restart.

The app must be invited to each channel (`/invite @YourAppName`) before Slack
delivers `message.channels` / `message.groups` for it; otherwise replies in that
channel's threads never reach `/slack/events`.
