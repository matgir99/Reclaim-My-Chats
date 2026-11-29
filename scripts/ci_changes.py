#!/usr/bin/env python3
"""Tell CI which parts of the project changed, so it runs only what matters.

    ci_changes.py window BASE HEAD   window=true when the window, the Flet pin
                                     or the device tests changed (BASE...HEAD)
    ci_changes.py package HEAD       release=true when anything that goes into
                                     the released packages changed since the
                                     last release tag before HEAD

Each prints one `name=value` line for `$GITHUB_OUTPUT`, and a note to stderr.
Needs the full history (`fetch-depth: 0`). Standard library only, so it runs
before any dependency is installed.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

TAG = re.compile(r'^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')

# A path counts when it starts with one of these. The window, and the core
# modules its controls drive directly: the controller and its events, and the
# settings its dialogs save.
WINDOW = ('reclaim/gui', 'reclaim/core/service.py', 'reclaim/core/events.py',
          'reclaim/core/render.py', 'reclaim/core/config.py', 'flet_integration/',
          'pyproject.toml', 'uv.lock', 'scripts/apt_install.sh', 'scripts/ci_changes.py',
          '.github/actions/', '.github/workflows/gui-test.yml')
PACKAGE = ('reclaim/', 'desktop/', 'pyproject.toml', 'uv.lock',
           'scripts/pack_desktop.py', 'LICENSE')


def git(*args: str) -> str:
    return subprocess.check_output(['git', *args], text=True).strip()


def touches(paths: list[str], prefixes: tuple[str, ...]) -> list[str]:
    """The paths that start with one of the prefixes."""
    return [p for p in paths if p.startswith(prefixes)]


def changed(base: str, head: str, three_dot: bool = True) -> list[str]:
    """Files changed on `head` since `base` (since their merge base with
    three dots, as a pull request shows them)."""
    span = f'{base}...{head}' if three_dot else f'{base}..{head}'
    return [line for line in git('diff', '--name-only', span).splitlines() if line]


def last_release_tag(head: str) -> str | None:
    """The highest vX.Y.Z tag that is an ancestor of `head` but not `head`
    itself, so a rerun of a tagged release still compares with the release
    before it."""
    commit = git('rev-parse', f'{head}^{{commit}}')
    found = []
    for tag in git('tag', '--list').splitlines():
        match = TAG.fullmatch(tag)
        if not match:
            continue
        target = git('rev-list', '-n', '1', tag)
        if target == commit:
            continue
        if subprocess.run(['git', 'merge-base', '--is-ancestor', target, commit],
                          check=False).returncode == 0:
            found.append((tuple(map(int, match.groups())), tag))
    return max(found)[1] if found else None


def _report(name: str, value: bool, why: str) -> str:
    print(why, file=sys.stderr)
    return f'{name}={"true" if value else "false"}'


def window(base: str, head: str) -> str:
    hits = touches(changed(base, head), WINDOW)
    return _report('window', bool(hits),
                   f'Window files changed: {", ".join(hits)}' if hits
                   else 'No window files changed; the device test is skipped.')


def package(head: str) -> str:
    tag = last_release_tag(head)
    if tag is None:
        return _report('release', True, 'No earlier release tag; releasing.')
    hits = touches(changed(tag, head, three_dot=False), PACKAGE)
    return _report('release', bool(hits),
                   f'Changed since {tag}: {", ".join(hits)}' if hits
                   else f'Nothing in the packages changed since {tag}; no release. '
                        'Run the workflow by hand to release anyway.')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='what', required=True)
    w = sub.add_parser('window')
    w.add_argument('base')
    w.add_argument('head')
    p = sub.add_parser('package')
    p.add_argument('head')
    args = parser.parse_args(argv)
    print(window(args.base, args.head) if args.what == 'window' else package(args.head))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
