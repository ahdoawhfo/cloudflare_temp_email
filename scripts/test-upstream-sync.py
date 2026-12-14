#!/usr/bin/env python3
"""Offline sync regression checks; uses temporary clones and mocked gh.

Run: python3 scripts/test-upstream-sync.py
Requires Git with merge-tree --write-tree.
No remote writes or deployments. Uses the existing global Git identity.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / '.github/workflows/sync.yaml').read_text()
SCRIPT = textwrap.dedent(WORKFLOW.split('        run: |\n', 1)[1].split('        env:\n', 1)[0])
SCRIPT = '\n'.join(line for line in SCRIPT.splitlines()
                   if not line.strip().startswith(('git remote add upstream ', 'git fetch --no-tags ')))


MOCK_GH = r'''#!/usr/bin/env python3
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

args = sys.argv[1:]
with open(os.environ['MOCK_LOG'], 'a') as log:
    log.write(' '.join(args) + '\n')
remote = os.environ['MOCK_REMOTE']
def git(*command, input=None, env=None):
    return subprocess.check_output(['git', '--git-dir', remote, *command], input=input, env=env)
endpoint = args[args.index('-X') + 2]
if endpoint.endswith('/blobs'):
    if os.environ.get('FAIL_BLOB'):
        sys.exit('simulated blob upload failure')
    payload = json.load(sys.stdin)
    print(git('hash-object', '-w', '--stdin', input=base64.b64decode(payload['content'])).decode().strip())
elif endpoint.endswith('/trees'):
    payload = json.load(sys.stdin)
    if len(payload['tree']) > int(os.environ.get('MAX_TREE_ENTRIES', '1000')):
        sys.exit('gh: Server Error (HTTP 502)')
    fail_once = Path(os.environ['MOCK_LOG']).with_name('tree-failed')
    if os.environ.get('FAIL_TREE_ONCE') and not fail_once.exists():
        fail_once.touch()
        sys.exit('gh: Server Error (HTTP 502)')
    if os.environ.get('DENY_TREE'):
        sys.exit('gh: Resource not accessible by integration (HTTP 403)')
    # contents: write does not let GITHUB_TOKEN change workflow files.
    if any(entry['path'].startswith('.github/workflows/') for entry in payload['tree']):
        sys.exit('gh: Resource not accessible by integration (HTTP 403)')
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / 'index'))
        git('read-tree', payload['base_tree'], env=env)
        records = []
        for entry in payload['tree']:
            sha = entry['sha']
            if sha is not None:
                # Fail if a local-only blob was not uploaded first.
                git('cat-file', '-e', sha + '^{blob}')
            mode = entry['mode'] if sha is not None else '0'
            records.append(f'{mode} {sha or "0" * 40}\t{entry["path"]}\0')
        with open(Path(os.environ['MOCK_LOG']).with_name('trees.jsonl'), 'a') as log:
            log.write(json.dumps(payload) + '\n')
        git('update-index', '-z', '--index-info', input=''.join(records).encode(), env=env)
        tree = git('write-tree', env=env).decode().strip()
    print('0' * 40 if os.environ.get('BAD_TREE') else tree)
elif endpoint.endswith('/commits'):
    tree = next(arg.removeprefix('tree=') for arg in args if arg.startswith('tree='))
    # Model the original 422: a missing remote tree must reject the commit.
    git('cat-file', '-e', tree + '^{tree}')
    print(tree)
elif '/git/refs/' not in endpoint:
    sys.exit('unexpected API call')
'''


class SyncTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, text=True).strip()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='upstream-sync-test-')
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        subprocess.run(['git', 'clone', '--shared', '--quiet', str(ROOT), str(self.repo)], check=True)
        self.head = self.git('rev-parse', 'HEAD')
        bin_dir = Path(self.temp.name) / 'bin'
        bin_dir.mkdir()
        mock = bin_dir / 'gh'
        mock.write_text(MOCK_GH)
        mock.chmod(0o755)
        remote = Path(self.temp.name) / 'remote.git'
        subprocess.run(['git', 'init', '--bare', '--quiet', str(remote)], check=True)
        self.git('push', '--quiet', str(remote), 'HEAD:refs/heads/main')
        self.env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}',
                        MOCK_LOG=str(Path(self.temp.name) / 'gh.log'), MOCK_REMOTE=str(remote),
                        TARGET_REPO='test/fork', UPSTREAM_REPO='test/upstream')

    def run_sync(self, success=True):
        self.git('push', '--quiet', '--force', self.env['MOCK_REMOTE'], 'HEAD:refs/heads/main')
        # Model GitHub's shared fork network: upstream objects already exist.
        self.git('push', '--quiet', self.env['MOCK_REMOTE'], 'upstream/main:refs/heads/upstream')
        for name in ('upload-sync-tree.py', 'merge-sync-changelogs.py'):
            script = Path('scripts') / name
            (self.repo / script).write_bytes((ROOT / script).read_bytes())
        result = subprocess.run(['bash', '-c', SCRIPT], cwd=self.repo, env=self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def commit_tree(self, parent, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        self.git('add', '--', path)
        return self.git('commit-tree', self.git('write-tree'), '-p', parent, '-m', 'test fixture')

    def test_upstream_changelog_language_migration(self):
        zh = '## v1.14.0(main)\n\n### Bug Fixes\n\n- 上游修复\n'
        en = '## v1.14.0(main)\n\n### Bug Fixes\n\n- Upstream fix\n'
        (self.repo / 'CHANGELOG.md').write_text(zh, encoding='utf-8')
        self.git('rm', '-f', '--ignore-unmatch', '--', 'CHANGELOG.ZH-CN.md')
        base = self.commit_tree(self.head, 'CHANGELOG_EN.md', en)
        self.git('reset', '--hard', base)
        (self.repo / 'CHANGELOG.md').write_text(zh + '- Fork 中文修复\n', encoding='utf-8')
        self.git('add', '--', 'CHANGELOG.md')
        ours = self.commit_tree(base, 'CHANGELOG_EN.md', en + '- Fork English fix\n')

        self.git('reset', '--hard', base)
        self.git('rm', '--', 'CHANGELOG_EN.md')
        (self.repo / 'CHANGELOG.md').write_text(en.replace('1.14.0', '1.15.0'), encoding='utf-8')
        self.git('add', '--', 'CHANGELOG.md')
        translated = zh.replace('1.14.0', '1.15.0').replace('Bug Fixes', '问题修复')
        theirs = self.commit_tree(base, 'CHANGELOG.ZH-CN.md', translated)

        self.git('reset', '--hard', ours)
        self.git('update-ref', 'refs/remotes/upstream/main', theirs)
        self.run_sync()
        self.assertEqual(self.git('ls-files', 'CHANGELOG_EN.md'), '')
        self.assertIn('### Bug Fixes\n\n- Fork English fix', self.git('show', ':CHANGELOG.md'))
        self.assertNotIn('Fork 中文修复', self.git('show', ':CHANGELOG.md'))
        self.assertIn('### 问题修复\n\n- Fork 中文修复',
                      self.git('show', ':CHANGELOG.ZH-CN.md'))
        self.assertNotIn('Fork English fix', self.git('show', ':CHANGELOG.ZH-CN.md'))
        self.assertEqual(Path(self.env['MOCK_LOG']).read_text().count('parents[]='), 2)

    def test_unchanged_upstream_heartbeat(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        self.run_sync()
        self.assertTrue(self.git('show', ':.github/config/upstream-sync-heartbeat'))
        log = Path(self.env['MOCK_LOG']).read_text()
        self.assertIn('heartbeat', log)
        self.assertEqual(log.count('parents[]='), 1)
        self.assertIn('force=false', log)

    def test_local_only_tree_reproduces_original_422(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        legacy_script = SCRIPT.replace('python3 scripts/upload-sync-tree.py "$upstream_sha"',
                                       'git write-tree')
        result = subprocess.run(['bash', '-c', legacy_script], cwd=self.repo, env=self.env,
                                text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        log = Path(self.env['MOCK_LOG']).read_text()
        self.assertIn('/git/commits', log)
        self.assertNotIn('/git/refs/', log)

    def test_upload_failure_does_not_commit(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        self.env['FAIL_BLOB'] = '1'
        self.run_sync(success=False)
        self.assertNotIn('/git/commits', Path(self.env['MOCK_LOG']).read_text())

    def test_remote_tree_mismatch_does_not_commit(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        self.env['BAD_TREE'] = '1'
        self.run_sync(success=False)
        self.assertNotIn('/git/commits', Path(self.env['MOCK_LOG']).read_text())

    def test_tree_upload_batches_and_retries(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        self.env.update(MAX_TREE_ENTRIES='100', FAIL_TREE_ONCE='1')
        fixture = self.repo / 'batch-fixture'
        fixture.mkdir()
        for index in range(205):
            (fixture / f'{index:03}.txt').write_text('shared blob\n')
        self.git('add', 'batch-fixture')
        self.git('rm', '--cached', 'README.md')

        result = self.run_sync()
        self.assertIn('HTTP 502); retrying', result.stderr)
        log_path = Path(self.env['MOCK_LOG'])
        self.assertEqual(log_path.read_text().count('/git/trees'), 5)
        payloads = log_path.with_name('trees.jsonl').read_text().splitlines()
        self.assertEqual(len(payloads), 4)
        self.assertEqual([len(json.loads(body)['tree']) for body in payloads], [1, 100, 100, 6])
        self.assertEqual(json.loads(payloads[0])['tree'][0]['path'], 'README.md')
        self.assertIn('/git/refs/heads/main', log_path.read_text())

    def test_tree_permission_error_is_not_retried(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        self.env['DENY_TREE'] = '1'
        result = self.run_sync(success=False)
        self.assertIn('HTTP 403', result.stderr)
        log = Path(self.env['MOCK_LOG']).read_text()
        self.assertEqual(log.count('/git/trees'), 1)
        self.assertNotIn('/git/commits', log)
        self.assertNotIn('/git/refs/', log)

    def test_binary_executable_symlink_and_deletion(self):
        self.git('update-ref', 'refs/remotes/upstream/main', self.head)
        (self.repo / 'sync-binary.bin').write_bytes(bytes(range(256)))
        executable = self.repo / 'sync-executable'
        executable.write_text('#!/bin/sh\ntrue\n')
        executable.chmod(0o755)
        (self.repo / 'sync-symlink').symlink_to('sync-binary.bin')
        self.git('add', 'sync-binary.bin', 'sync-executable', 'sync-symlink')
        self.git('rm', '--cached', 'README.md')
        self.run_sync()
        tree = self.git('write-tree')
        remote_tree = subprocess.check_output(
            ['git', '--git-dir', self.env['MOCK_REMOTE'], 'ls-tree', tree], text=True)
        self.assertIn('100755', remote_tree)
        self.assertIn('120000', remote_tree)
        self.assertNotIn('\tREADME.md', remote_tree)

    def test_protected_clean_change(self):
        upstream = self.commit_tree(self.head, '.github/workflows/backend_deploy.yaml',
                                    'upstream replacement\n')
        self.git('reset', '--hard', self.head)
        self.git('update-ref', 'refs/remotes/upstream/main', upstream)
        self.run_sync()
        self.assertEqual(self.git('show', ':.github/workflows/backend_deploy.yaml'),
                         self.git('show', 'HEAD:.github/workflows/backend_deploy.yaml'))

    def test_workflow_add_modify_delete_and_business_sync(self):
        (self.repo / '.github/workflows/pr_agent.yml').write_text('upstream review workflow\n')
        (self.repo / '.github/workflows/sync-new.yml').write_text('new upstream workflow\n')
        self.git('add', '--', '.github/workflows')
        self.git('rm', '--', '.github/workflows/docs_deploy.yml')
        upstream = self.commit_tree(self.head, 'sync-fixture.txt', 'upstream business change\n')
        self.git('reset', '--hard', self.head)
        self.git('update-ref', 'refs/remotes/upstream/main', upstream)
        result = self.run_sync()
        merged_tree = self.git('write-tree')
        self.assertEqual(self.git('rev-parse', f'{merged_tree}:.github/workflows'),
                         self.git('rev-parse', 'HEAD:.github/workflows'))
        self.assertEqual(self.git('show', ':sync-fixture.txt'), 'upstream business change')
        for path in ('pr_agent.yml', 'sync-new.yml', 'docs_deploy.yml'):
            self.assertIn(f'review upstream change manually: .github/workflows/{path}',
                          result.stdout)
        self.assertEqual(Path(self.env['MOCK_LOG']).read_text().count('/git/blobs'), 1)

    def test_protected_conflict(self):
        path = '.github/workflows/backend_deploy.yaml'
        ours = self.commit_tree(self.head, path, 'fork configuration\n')
        self.git('reset', '--hard', self.head)
        theirs = self.commit_tree(self.head, path, 'upstream configuration\n')
        self.git('reset', '--hard', ours)
        self.git('update-ref', 'refs/remotes/upstream/main', theirs)
        self.run_sync()
        self.assertEqual(self.git('show', f':{path}'), 'fork configuration')

    def test_previously_unprotected_workflow_conflict(self):
        path = '.github/workflows/pr_agent.yml'
        ours = self.commit_tree(self.head, path, 'fork review configuration\n')
        self.git('reset', '--hard', self.head)
        theirs = self.commit_tree(self.head, path, 'upstream review configuration\n')
        self.git('reset', '--hard', ours)
        self.git('update-ref', 'refs/remotes/upstream/main', theirs)
        self.run_sync()
        self.assertEqual(self.git('show', f':{path}'), 'fork review configuration')

    def test_upload_rejects_workflow_changes_before_api(self):
        path = '.github/workflows/pr_agent.yml'
        (self.repo / path).write_text('unreviewed workflow change\n')
        self.git('add', '--', path)
        result = subprocess.run(['python3', ROOT / 'scripts/upload-sync-tree.py', self.head],
                                cwd=self.repo, env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Workflow changes require manual review', result.stderr)
        self.assertFalse(Path(self.env['MOCK_LOG']).exists())

    def test_unknown_conflict_stops_before_api(self):
        base = self.commit_tree(self.head, 'sync-fixture.txt', 'base\n')
        self.git('reset', '--hard', base)
        ours = self.commit_tree(base, 'sync-fixture.txt', 'ours\n')
        self.git('reset', '--hard', base)
        theirs = self.commit_tree(base, 'sync-fixture.txt', 'theirs\n')
        self.git('reset', '--hard', ours)
        self.git('update-ref', 'refs/remotes/upstream/main', theirs)
        self.run_sync(success=False)
        self.assertFalse(Path(self.env['MOCK_LOG']).exists())

    def test_unknown_modify_delete_stops(self):
        base = self.commit_tree(self.head, 'sync-fixture.txt', 'base\n')
        self.git('reset', '--hard', base)
        ours = self.commit_tree(base, 'sync-fixture.txt', 'ours\n')
        self.git('reset', '--hard', base)
        self.git('rm', 'sync-fixture.txt')
        theirs = self.git('commit-tree', self.git('write-tree'), '-p', base, '-m', 'delete fixture')
        self.git('reset', '--hard', ours)
        self.git('update-ref', 'refs/remotes/upstream/main', theirs)
        self.run_sync(success=False)
        self.assertFalse(Path(self.env['MOCK_LOG']).exists())


if __name__ == '__main__':
    unittest.main()
