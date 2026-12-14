#!/usr/bin/env python3
"""Reapply fork-added changelog bullets when syncing upstream."""

from pathlib import Path
import re
import subprocess
import sys


DEFAULT = 'CHANGELOG.md'
LEGACY_EN = 'CHANGELOG_EN.md'
ZH = 'CHANGELOG.ZH-CN.md'
CHANGELOGS = (DEFAULT, LEGACY_EN, ZH)


def git(*args):
    return subprocess.check_output(['git', *args], encoding='utf-8')


def changelog_paths(commit):
    return set(git('ls-tree', '--name-only', commit, '--', *CHANGELOGS).splitlines())


def merge_changelog(base, ours, theirs, source, destination):
    diff = git('diff', '--no-color', '--unified=0', base, ours, '--', source)
    content = git('show', f'{theirs}:{destination}')
    existing = set(content.splitlines())
    entries = list(dict.fromkeys(
        line[1:] for line in diff.splitlines() if line.startswith('+- ') and line[1:] not in existing
    ))
    if entries:
        current = re.search(r'^## v[^\n]*\(main\)$', content, re.MULTILINE)
        if not current:
            raise SystemExit(f'::error::Missing current version in {destination}. Resolve manually.')
        section_end = content.find('\n## ', current.end())
        section = content[current.end():section_end if section_end != -1 else None]
        heading = re.search(r'^### (?:Bug Fixes|问题修复)\n', section, re.MULTILINE)
        if not heading:
            raise SystemExit(f'::error::Missing current bug fixes in {destination}. Resolve manually.')
        offset = current.end() + heading.end()
        content = content[:offset] + '\n' + '\n'.join(entries) + '\n' + content[offset:]

    Path(destination).write_text(content, encoding='utf-8')
    git('add', '--', destination)


def main():
    ours, theirs, conflicts = sys.argv[1:]
    base = git('merge-base', ours, theirs).strip()
    base_paths, ours_paths, theirs_paths = map(changelog_paths, (base, ours, theirs))
    # Upstream switched CHANGELOG.md from Chinese to English and moved Chinese
    # to CHANGELOG.ZH-CN.md. Carry the fork entries to their new language paths.
    if (base_paths == ours_paths == {DEFAULT, LEGACY_EN}
            and theirs_paths == {DEFAULT, ZH}):
        merge_changelog(base, ours, theirs, LEGACY_EN, DEFAULT)
        merge_changelog(base, ours, theirs, DEFAULT, ZH)
        git('rm', '-f', '--ignore-unmatch', '--', LEGACY_EN)
        return

    for path in conflicts.splitlines():
        if path in CHANGELOGS:
            if path not in base_paths & ours_paths & theirs_paths:
                raise SystemExit(f'::error::Unexpected changelog layout for {path}. Resolve manually.')
            merge_changelog(base, ours, theirs, path, path)


if __name__ == '__main__':
    main()
