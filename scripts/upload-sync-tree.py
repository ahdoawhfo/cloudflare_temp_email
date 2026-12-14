#!/usr/bin/env python3
"""Upload staged Git blobs/tree before referencing them in a GitHub commit.

Only immutable objects are created here; the workflow updates main separately.
"""
import base64
import json
import os
import re
import subprocess
import sys
import time


TREE_BATCH_SIZE = 100
API_ATTEMPTS = 3


def git(*args):
    return subprocess.check_output(['git', *args])


def api(resource, payload):
    command = ['gh', 'api', '-X', 'POST',
               f'repos/{os.environ["TARGET_REPO"]}/git/{resource}',
               '--input', '-', '--jq', '.sha']
    body = json.dumps(payload)
    for attempt in range(1, API_ATTEMPTS + 1):
        try:
            result = subprocess.run(command, input=body, encoding='utf-8',
                                    capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            error = 'request timed out'
            retryable = True
        else:
            if result.returncode == 0:
                sha = result.stdout.strip()
                if not re.fullmatch('[0-9a-f]{40}', sha):
                    raise RuntimeError(f'GitHub POST git/{resource} returned an invalid SHA')
                return sha
            error = result.stderr.strip() or f'gh exited with status {result.returncode}'
            retryable = bool(re.search(r'\bHTTP (?:500|502|503|504)\b', error))
        if not retryable or attempt == API_ATTEMPTS:
            raise RuntimeError(f'GitHub POST git/{resource} failed: {error}')
        delay = 2 ** (attempt - 1)
        print(f'GitHub POST git/{resource}: {error}; retrying in {delay}s', file=sys.stderr)
        time.sleep(delay)


def create_tree(base_tree, entries):
    # Remove old paths first so a file can be replaced by a directory or vice versa.
    deletes = [entry for entry in entries if entry['sha'] is None]
    writes = [entry for entry in entries if entry['sha'] is not None]
    batches = [group[start:start + TREE_BATCH_SIZE]
               for group in (deletes, writes)
               for start in range(0, len(group), TREE_BATCH_SIZE)]
    for index, batch in enumerate(batches, start=1):
        print(f'Creating GitHub tree batch {index}/{len(batches)} ({len(batch)} entries)',
              file=sys.stderr)
        base_tree = api('trees', {'base_tree': base_tree, 'tree': batch})
    return base_tree


def main():
    upstream_sha, = sys.argv[1:]
    expected_tree = git('write-tree').decode().strip()
    base_tree = git('rev-parse', 'HEAD^{tree}').decode().strip()
    changed = git('diff', '--cached', '--no-renames', '--name-only', '-z').split(b'\0')
    staged = {}
    for record in git('ls-files', '--stage', '-z').split(b'\0'):
        if not record:
            continue
        metadata, path = record.split(b'\t', 1)
        mode, sha, stage = metadata.decode().split()
        if stage != '0':
            raise RuntimeError('Unresolved index conflicts; refusing upload')
        staged[path] = (mode, sha)

    # Validate before making any API calls (e.g. do not silently corrupt gitlinks).
    entries = []
    for path in filter(None, changed):
        name = path.decode('utf-8')
        if name == '.github/workflows' or name.startswith('.github/workflows/'):
            raise RuntimeError(f'Workflow changes require manual review; refusing upload: {name}')
        if path not in staged:
            entries.append({'path': name, 'mode': '100644', 'type': 'blob', 'sha': None})
            continue
        mode, sha = staged[path]
        if mode not in ('100644', '100755', '120000'):
            raise RuntimeError(f'Unsupported staged mode {mode}: {name}')
        entries.append({'path': name, 'mode': mode, 'type': 'blob', 'sha': sha})

    # GitHub forks share objects with upstream. Verify the resulting tree SHA
    # after reusing blobs from the fetched upstream commit.
    upstream_blobs = set()
    for record in filter(None, git('ls-tree', '-r', '-z', upstream_sha).split(b'\0')):
        _, kind, sha = record.split(b'\t', 1)[0].split()
        if kind == b'blob':
            upstream_blobs.add(sha.decode())
    uploaded = set()
    for entry in entries:
        sha = entry['sha']
        if sha is None or sha in uploaded or sha in upstream_blobs:
            continue
        content = base64.b64encode(git('cat-file', 'blob', sha)).decode('ascii')
        remote_sha = api('blobs', {'content': content, 'encoding': 'base64'})
        if remote_sha != sha:
            raise RuntimeError(f'Uploaded blob SHA mismatch: {entry["path"]}')
        uploaded.add(sha)

    remote_tree = create_tree(base_tree, entries)
    if remote_tree != expected_tree:
        raise RuntimeError('Uploaded tree differs from staged merge; refusing commit')
    print(f'Uploaded {len(uploaded)} local blobs for {len(entries)} tree entries', file=sys.stderr)
    print(remote_tree)


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
