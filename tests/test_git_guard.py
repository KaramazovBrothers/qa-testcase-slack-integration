"""Git push hook: refuse history-losing pushes.

`.githooks/pre-push` blocks branch deletion and any non-fast-forward update, so
a force-push cannot silently rewrite a shared `main`. Secrets are handled
earlier, by `.githooks/pre-commit`, which runs gitleaks on the staged tree.

The hook does not restrict destinations: both remotes are legitimate and the
owner chooses where to push.
"""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / '.githooks' / 'pre-push'


def run_hook(stdin_lines):
    return subprocess.run(
        ['sh', str(HOOK)],
        cwd=ROOT, input=stdin_lines, capture_output=True, text=True, timeout=120,
    )


def git(*args):
    return subprocess.run(
        ['git', *args], cwd=ROOT, capture_output=True, text=True,
    ).stdout.strip()


class GitPushHookTests(unittest.TestCase):
    def test_remote_deletion_is_blocked(self):
        zeros = '0' * 40
        result = run_hook(f'(delete) {zeros} refs/heads/main {zeros}\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Remote deletion blocked', result.stderr)

    def test_non_fast_forward_is_blocked(self):
        head = git('rev-parse', 'HEAD')
        # The second commit is never an ancestor of the first one.
        second = git('rev-list', '--reverse', 'HEAD').split()
        if len(second) < 2:
            self.skipTest('history is too short for this check')
        result = run_hook(f'refs/heads/main {second[0]} refs/heads/main {second[1]}\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Non-fast-forward push blocked', result.stderr)

    def test_fast_forward_is_allowed(self):
        head = git('rev-parse', 'HEAD')
        result = run_hook(f'refs/heads/main {head} refs/heads/main {head}\n')
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
