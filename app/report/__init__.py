"""Confluence test-conclusion report service.

Second service of this repository. It is developed on its own branch
(`feature/new-service`) and must stay independent from the case generator:

- it never imports `app.slack_events`, `app.slack_history`, `app.slack_stream`,
  `app.slack_client`, `app.local_api` or `app.webview_*`;
- the other side never imports `app.report`.

Shared, read-only infrastructure (`app.storage`, `app.current_user`,
`app.local_access`) may be imported. `app.main` mounts this package's router in
one line; removing that line removes the whole service.
"""
