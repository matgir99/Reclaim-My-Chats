# Maintaining

How to work on the project, check it, release it and keep it up to date.

## Day to day

1. Branch off `develop`, push, and open a small PR into `develop`. Contributor
   and Dependabot PRs go there too.
2. Wait for the checks. Green means they passed, not that every service still
   works live.
3. Merge, then delete the branch locally and on GitHub (or turn on
   **Automatically delete head branches** in the repository settings).
4. To publish, follow [Release](#release).

`develop` is where work comes together; `main` holds released code and is the
default branch. Everything reaches `main` through a PR from this repository's
`develop`, and CI refuses any other source. GitHub may open Dependabot security
PRs against `main`: retarget them to `develop`.

## Set up a development computer

```bash
git clone https://github.com/matgir99/Reclaim-My-Chats.git
cd Reclaim-My-Chats
git checkout develop
uv sync --extra gui-test          # the exact versions in uv.lock
.venv/bin/python -m playwright install --only-shell chromium
.venv/bin/reclaim gui
```

On Windows the programs are in `.venv\Scripts\`.

These stay on each computer and are ignored by Git: `.reclaim.json`,
`.playwright-profile/`, `chats/`, `logs/` and `docs/status_and_plan/`. To use an
existing database, set `archive` in `.reclaim.json` or link `chats` to it (see
[several computers](OUTPUT.md#several-computers-and-synced-folders)). Log in to
each service again rather than copying the login data folder. For any test that
writes, point `RECLAIM_HOME` at a temporary folder.

## Checks

The first four are what CI runs on every PR:

```bash
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m unittest discover -s tests -p browser_protocols.py
.venv/bin/ruff check reclaim tests scripts flet_integration
pyright --pythonpath .venv/bin/python reclaim tests scripts flet_integration
```

- The browser tests answer every page request with made-up responses, in a
  temporary browser profile.
- Use `unittest`, not `pytest`: pytest collects `flet_integration/`, which needs
  Flutter and a display.
- `flet test linux flet_integration --tests-dir tests --yes` runs the window's
  device tests. It needs [Flet's Linux build tools](https://flet.dev/docs/publish/linux/).
- `python scripts/pack_desktop.py --version 0.0.0` builds the desktop app for
  this system, and `python scripts/smoke_desktop.py --version 0.0.0 dist/release/*`
  starts it in isolation. A Windows installer needs Inno Setup.
- After changing dependencies in `pyproject.toml`, run `uv lock` and commit both.

Occasional checks, not part of CI:

```bash
uvx radon cc -s -n D reclaim                       # the most complex functions
uvx vulture reclaim scripts --min-confidence 60    # unused code (framework hooks are false alarms)
uvx pip-audit --path .venv/lib/python3.*/site-packages   # known vulnerabilities
uv run --no-sync --with coverage coverage run --source=reclaim -m unittest discover -s tests
```

**Complexity.** ruff refuses a function whose complexity passes 12. Split it into
named steps rather than raising the limit. When changing a parser that has no
fixture for every shape it accepts, compare the old and new versions on many
generated inputs first.

**Fixtures from real responses.** `reclaim capture` saves a response with the
chat's text replaced. Put it in `tests/fixtures/` and read it with
`capture.load(path)`. Open the file before committing: numbers, dates and field
names are kept, so check that nothing private is left.

## Release

1. Check that the PRs in `develop` passed, and that the latest weekly **Platform
   tests** run on `develop` passed (or start one by hand under **Actions**).
2. Check every service live from `develop`: `reclaim doctor --live`, or **Help &
   Diagnostics → Test active connections**. Each must log in and list its chats.
   CI cannot do this, because it has no accounts.
3. Open a PR from `develop` to `main`, tick the live check in its checklist, and
   merge it once the checks pass.
4. Wait for the **Release** workflow. It picks the next patch version, so there
   is no version to edit and no tag to make.
5. Merge `main` back into `develop`.

One release at a time: wait for one to finish before merging the next.

**When it releases.** Only when something in the packages changed since the last
release (`scripts/ci_changes.py` has the list), so merging documentation alone
releases nothing. To release anyway, run the workflow by hand on `main`.

**What it does.** It builds and tests the Python wheel; builds the desktop apps
on Linux (Ubuntu 22.04, glibc 2.35), Windows and macOS (both processors) and
starts each one; runs the device tests and the unit tests on all three systems.
Only then does it create checksums, build attestations, the tag and the GitHub
Release.

**When it fails.** Rerun it at the same commit: it reuses the tag and continues
an unfinished draft. Published downloads are never replaced. Temporary files last
three days; after that, rerun all jobs. If `main` has moved on, start the workflow
by hand on the current commit.

**PyPI is switched off.** To turn it on, register a Trusted Publisher on pypi.org
for `reclaimmychats` (workflow `release.yml`, no environment) and set the
repository variable `PYPI_PUBLISH` to `true`.

## Rules on `main`

The ruleset requires a PR (no approvals, as this is a one-person project), settled
review comments, and the checks **Quality and Python package**, **Window changed**
and **Device integration (Linux)**; a skipped job counts as passed. It blocks force
pushes and deletion. Do not require a workflow that runs only for some paths, such
as Desktop packaging: other PRs would wait for it forever. `develop` cannot be
deleted or force-pushed either.

## Dependency updates

Every build installs the exact versions in `uv.lock`, so a dependency only
changes through a reviewed PR. Dependabot proposes updates monthly (Python
packages in one group, GitHub Actions in another) and security fixes when they
appear. Sort each one by how well the checks can judge it:

| Lane | Updates | Handling |
|:--|:--|:--|
| Automatic | Check and build tools: ruff, pyright, build, PyInstaller | Merge into `develop` when every check passes. |
| Checked at release | Playwright, Flet patch releases, GitHub Actions, and the packages `uv.lock` pulls in for them | Merge into `develop` when every check passes. The live check before the next release covers logins, and the release run covers actions used only there. |
| Deliberate | Flet minor or major versions, and any update whose release notes list breaking changes that affect this project, or that needs code changes | An upgrade PR that moves every pin together and checks the window. It takes the normal way into `develop` ([rule 5](../AGENTS.md#rules)); the owner tries the app before the next release. |

Security updates come first, whatever their lane. Before merging, read the
release notes and make sure the checks ran on the update merged with the current
`develop` (`gh pr update-branch`, or the four checks in a throwaway environment).
Close a PR that should not be merged, with a comment saying why.

Flet is pinned in two projects, and `tests/test_flet_pins.py` fails until both
match. Dependabot does not watch `flet_integration/` or reliably offer Flet's
minor and major releases; the [weekly check](UPSTREAM_REVIEW.md#weekly-check)
reports those.

## Workflows

| Workflow | Runs |
|:--|:--|
| CI | Every PR, whatever its base; not again after the merge into `develop` |
| Flet GUI tests | PRs that change the window, the Flet pin or the device tests (otherwise the job is skipped); every release |
| Desktop packaging | PRs that change packaging: Linux only. Every release: all systems |
| Platform tests | Windows, macOS, and Linux with Python 3.13: weekly on `develop`, every release |
| CodeQL | Weekly, and on `main` |
| Release | Merges into `main` that change the packages |
| Upstream watch | Weekly |

All of them can also be started by hand. Every action is pinned to a commit SHA
with its version in a comment. A new file under `.github/` needs its own line in
`.gitignore`, which ignores everything there that is not listed.

The runners are free for public repositories. To rule out paid use, set a $0
Actions budget with **Stop usage when budget limit is reached**, and leave **AI
Scan for pull requests** off: it is billed separately.

## Issues

Bugs and ideas go under **Issues**, questions under **Discussions**. Ask for a
small reproducible example and redacted logs, never for real chats or browser
profiles. Security reports follow the [security policy](../SECURITY.md). There is
no guaranteed response time.
