#!/bin/sh
# Temporary regression gate. Run before editing and again before committing.
# No live Slack calls or application restart; DB tests use disposable schemas.
set -eu

cd "$(dirname "$0")/.."

fail() {
  printf '\nRegression gate FAILED: %s\n' "$1" >&2
  exit 1
}

command -v node >/dev/null 2>&1 || fail 'Node.js is required.'
command -v npm >/dev/null 2>&1 || fail 'npm is required.'
command -v python3 >/dev/null 2>&1 || fail 'python3 is required.'
[ -x .venv/bin/python ] || fail 'Create the project .venv and install requirements first.'
[ -d node_modules/jsdom ] || fail 'Install frontend dependencies with npm ci first.'

export QAHELPER_TEST_DATABASE_URL="${QAHELPER_TEST_DATABASE_URL:-postgresql:///qahelper_test}"

# Do not let a missing regression file silently reduce unittest discovery.
for test_file in \
  tests/generator/test_thread_migration.py \
  tests/generator/test_reply_ownership.py \
  tests/generator/test_slack_events.py \
  tests/generator/test_slack_stream.py \
  tests/generator/test_slack_stream_replay.py \
  tests/generator/test_per_user_slack.py \
  tests/generator/test_set_replies.py \
  tests/js/reply-state.test.js \
  scripts/check_service_boundary.py \
  app/report/__init__.py \
  tests/report/__init__.py
do
  [ -e "$test_file" ] || fail "Required regression file is missing: $test_file"
done

printf 'Temporary regression gate at commit '
git rev-parse --short HEAD
printf '%s\n' 'Checking the current working tree, including uncommitted changes.'
printf '%s\n' 'Contracts: owner isolation, retries, atomic delivery, persistent unread state, explicit acknowledgement.'

if sh scripts/check.sh; then
  printf '\nRegression gate PASSED. The automated baseline is green.\n'
else
  fail 'Fix the failing check before making further changes.'
fi
