#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
PYTHON=${AUDIT_PYTHON:-python3}
status=0
"$PYTHON" -m pip_audit -r requirements.txt || status=1
npm audit --audit-level=high || status=1
exit "$status"
