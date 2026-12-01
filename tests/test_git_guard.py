"""Git guard: block pushes that are not explicitly approved.

`scripts/hooks/pre_push.sh` runs from `.githooks/pre-push`. It must accept the
personal GitHub remote, refuse unknown destinations, and require a typed
approval for the corporate GitLab remote. It also refuses force-pushes, branch
deletions, and non-fast-forwards.

The script reads `/dev/tty` for approval, so these tests only exercise the
paths that exit before the prompt.
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / 'scripts' / 'hooks' / 'pre_push.sh'
ORIGIN = 'https://github.com/KaramazovBrothers/qa-testcase-slack-integration.git'


def run_hook(destination, name='origin', stdin_lines=None):
    """Run the hook with one ref line and capture the exit code and output."""
    refs = 'refs/heads/main {local} refs/heads/main {remote}\n'
    sha = subprocess.run(
        ['git', 'rev-parse', 'HEAD'], cwd=ROOT,
        capture_output=True, text=True,
    ).stdout.strip()
    stdin = refs.format(local=sha, remote=sha) if stdin_lines is None else stdin_lines
    return subprocess.run(
        ['sh', str(HOOK), name, destination],
        cwd=ROOT, input=stdin, capture_output=True, text=True,
        timeout=120,
    )


@unittest.skipIf(shutil.which('gitleaks') is None, 'gitleaks is not installed')
class GitGuardTests(unittest.TestCase):
    def test_unknown_destination_is_blocked(self):
        result = run_hook('https://example.invalid/other.git', name='other')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unknown push destination blocked', result.stderr)

    def test_remote_deletion_is_blocked(self):
        zeros = '0' * 40
        stdin = f'(delete) {zeros} refs/heads/main {zeros}\n'
        result = run_hook(ORIGIN, stdin_lines=stdin)
        self.assertNotEqual(result.returncode, 0)

    def test_guard_config_lists_gitlab(self):
        import json
        config = json.loads(
            (ROOT / 'config' / 'git_guard.local.json').read_text(encoding='utf-8')
        )
        urls = config['approval_required_push_urls']
        self.assertTrue(any('gitlab.com' in url for url in urls))


if __name__ == '__main__':
    unittest.main()
