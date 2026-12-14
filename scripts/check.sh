#!/bin/sh
# Run every check of the project, locally.
#
# There is no hosted CI: this script is the single definition of "green".
set -eu

cd "$(dirname "$0")/.."

echo "==> module graph"
python3 scripts/build_static.py --validate

echo "==> committed bundle is up to date"
python3 scripts/build_static.py --check

echo "==> service boundary (report ⇄ generator)"
.venv/bin/python scripts/check_service_boundary.py

echo "==> python tests (PostgreSQL)"
QAHELPER_TEST_DATABASE_URL="${QAHELPER_TEST_DATABASE_URL:-postgresql:///qahelper_test}" \
  .venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py'

echo "==> frontend unit tests"
npm test

# Every input combination, not only the locked examples: a change to one
# scenario must not break another one or produce a broken case.
echo "==> generator matrix (all input combinations)"
node scripts/check_generator_matrix.mjs

echo "==> every source module loads"
for file in $(find static-src -name '*.js' | sort); do
  spec="./${file#static-src/}"
  if [ "$spec" = "./generator/main.js" ]; then
    echo "skip (browser entry, needs document): $spec"
    continue
  fi
  (cd static-src && node --input-type=module -e "import('$spec')")
done

if [ -n "${LEGACY_GENERATOR:-}" ]; then
  echo "==> parity with the legacy generator"
  node tests/js/parity-with-legacy.mjs "$LEGACY_GENERATOR"
  node tests/js/feature-parity.mjs "$LEGACY_GENERATOR"
else
  echo "==> parity skipped (set LEGACY_GENERATOR to compare against a pre-refactor build)"
fi

echo "\nAll checks passed."
