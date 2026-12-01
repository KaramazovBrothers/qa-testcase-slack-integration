#!/bin/sh
set -eu
cd "$(git rev-parse --show-toplevel)"
name=$1; destination=$2
case "$destination" in
 https://github.com/KaramazovBrothers/qa-testcase-slack-integration|https://github.com/KaramazovBrothers/qa-testcase-slack-integration.git|git@github.com:KaramazovBrothers/qa-testcase-slack-integration.git|ssh://git@github.com/KaramazovBrothers/qa-testcase-slack-integration.git) ;;
 *)
  [ "$name" = gitlab ] && [ "$destination" = "$(git remote get-url --push gitlab)" ] || { echo 'Unknown push destination blocked' >&2; exit 1; }
  python3 - "$destination" <<'PYCONF'
import json, sys
from pathlib import Path
try:
    urls = json.loads(Path('config/git_guard.local.json').read_text())['approval_required_push_urls']
    if not isinstance(urls, list) or not all(isinstance(x, str) for x in urls) or sys.argv[1] not in urls:
        raise ValueError()
except (OSError, ValueError, KeyError, TypeError):
    sys.exit('Protected destination not configured')
PYCONF
  # No persistent approval or environment flag. Interactive owner approval for each push.
  printf 'Corporate GitLab push: type approve (or апрув) to authorize once: ' >/dev/tty
  IFS= read -r approval </dev/tty
  case "$(printf '%s' "$approval" | tr '[:upper:]' '[:lower:]')" in
   approve|апрув) ;;
   *) exit 1;;
  esac
  ;;
esac
command -v gitleaks >/dev/null || { echo 'Gitleaks missing' >&2; exit 1; }
while read -r local_ref local_sha remote_ref remote_sha; do
 [ -n "$local_sha" ] || continue
 case "$local_sha" in *[!0]*) ;; *) echo 'Remote deletion blocked' >&2; exit 1;; esac
 case "$remote_sha" in *[!0]*)
   git cat-file -e "$remote_sha^{commit}" 2>/dev/null || { echo 'Remote commit not available locally; fetch with approval first' >&2; exit 1; }
   git merge-base --is-ancestor "$remote_sha" "$local_sha" || { echo 'Non-fast-forward push blocked' >&2; exit 1; }
   range="$remote_sha..$local_sha";;
 *) range="$local_sha";; esac
 gitleaks git --redact --no-banner --log-opts="$range" . </dev/null
done
