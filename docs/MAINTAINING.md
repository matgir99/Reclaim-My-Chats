# Maintaining this hobby project

## Normal work

1. Work on `develop`, or merge a small feature branch into it.
2. Push and read the checks under **Actions**. Green means the configured
   checks passed; it does not prove every provider still works live.
3. Open a `develop` → `main` PR when ready to release. Wait for the checks,
   inspect the changes, and merge it. You can merge your own PR.
4. Wait for **Release** to finish. It chooses the next patch version and
   publishes the downloads. You do not need to edit a version or create a tag.
5. Bring the release merge commit from `main` back into `develop` before the next release, so histories stay synchronized. Use a normal merge or a verified fast-forward as appropriate.
6. Delete merged feature branches locally and on GitHub (or enable **Automatically delete head branches** in the repository's GitHub Settings under **General**).

All changes, including contributor and Dependabot updates, must reach `main` through a PR from this repository's `develop` branch. Target `develop` for ordinary contributor and Dependabot version-update PRs. GitHub may open Dependabot security updates against the default branch (`main`) even when version updates target `develop`; retarget those security PRs to `develop` before merging them. Never bypass this policy for routine changes.
Every merge to `main`, including a documentation change, currently triggers
a release. A manual release button is an optional future preference.

## Setting up another development computer

1. Clone the repository and check out `develop`:
   ```bash
   git clone https://github.com/matgir99/Reclaim-My-Chats.git
   cd Reclaim-My-Chats
   git checkout develop
   ```
2. Install the pinned environment and the isolated Chromium test shell:
   ```bash
   uv sync --extra gui-test
   .venv/bin/python -m playwright install --only-shell chromium
   ```
3. Connect untracked local state without committing it: `.reclaim.json`, `.playwright-profile/`, `chats/`, `logs/`, and `docs/status_and_plan/` are gitignored. Point the `archive` setting in `.reclaim.json` or a local `chats` symlink at your synced database folder. `RECLAIM_HOME` points to the application-data folder, whose default database is its `chats` subfolder. Either sign in to providers again or privately copy `.playwright-profile/` from your previous machine.
4. Run the checks matching CI before branching or editing:
   ```bash
   .venv/bin/python -W error::ResourceWarning -m unittest discover -s tests -q
   .venv/bin/python -m unittest discover -s tests -p browser_protocols.py
   .venv/bin/ruff check reclaim tests scripts flet_integration
   pyright --pythonpath .venv/bin/python reclaim tests scripts flet_integration
   ```

## Branch rules

In the existing `main` ruleset, disable **Require code quality results** if the separate GitHub Code Quality service is unavailable; keep CodeQL scanning and the project's own CI checks. Require **Quality and Python package** and
**Device integration (Linux)**. Keep the required approving-review count at
zero. Keep force pushes and branch deletion blocked. Desktop checks only run
for packaging changes, so requiring them for every PR would block other PRs.

Administrator bypass is an emergency escape hatch. The recommended compromise
is to change the administrator entry from **Always allow** to **For pull
requests only**. This preserves intentional emergency merges while requiring
a PR record and preventing direct pushes through that bypass. Normally wait
for checks even when bypass is available.

This is a personal repository: you are its owner and invited collaborators
have write access. Separate administrator and maintain roles become relevant
if you later transfer it to an organization. An administrator-role bypass
would then cover every administrator. Give contributors write or maintain
access unless they need to manage settings, and reconsider the broad bypass
before granting administrator access. Administrators can change the rules.

## Dependency updates

Every build installs the exact versions in `uv.lock`, so a dependency only
changes through a reviewed PR. Dependabot proposes updates monthly (Python
packages in one group, GitHub Actions in another), and security fixes when
they appear. Take updates little and often: `develop` is not what users
download, and nothing reaches them until a release, which needs the live
check. Sort each update by how well the checks can judge it:

| Lane | Updates | Handling |
|:--|:--|:--|
| Automatic | Check and build tools: ruff, pyright, build, PyInstaller | Merge into `develop` when every check passes. |
| Checked at release | Playwright, Flet patch releases, GitHub Actions, and the packages `uv.lock` pulls in for them | Merge into `develop` when every check passes. The live check before the next release covers provider logins, and the release run covers actions used only there. |
| Deliberate | Flet minor or major versions, and any update whose release notes list breaking changes that affect this project, or that needs code changes | An upgrade PR that moves every pin together and checks the window, for the owner to approve. |

Security updates come first, whatever their lane. Before merging, read the
release notes, and make sure the checks ran on the update merged with the
current `develop` (`gh pr update-branch`, or the four checks locally in a
throwaway environment). Close a PR that should not be merged, with a comment
saying why. Flet is pinned in two projects: a Dependabot PR that moves only
one fails `tests/test_flet_pins.py` until the other is updated in the same
PR. Dependabot does not reliably offer Flet's minor or major releases; the
weekly upstream watch reports them (see [UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md#weekly-check)).

## Code health

CI runs `ruff` and `pyright` (see the commands in the README). Besides
errors and likely bugs, the ruff rules in `pyproject.toml` flag code that
has a simpler form, and a function whose complexity passes 12 (each branch,
loop and condition adds one). Split such a function into named steps rather
than raising the limit; a provider parser usually splits into "what one row
or turn looks like" and the loop over them.

When changing a parser without a test fixture for every shape it accepts,
compare the old and the new version on many generated inputs before
committing; offline fixtures only cover the shapes already seen.

A capture file (`core/capture.py`) is a real response with the chat's text
replaced. To turn one into a test, put it in `tests/fixtures/` and read it
with `capture.load(path)`: each `responses[i].text` is the body as the
provider code reads it. Open the file before committing it: numbers, dates
and field names are kept, so check that nothing private is left.

Occasional checks, not part of CI:

```bash
uvx radon cc -s -n D reclaim                  # the most complex functions
uvx vulture reclaim scripts --min-confidence 60   # unused code (framework hooks are false alarms)
uvx pip-audit --path .venv/lib/python3.*/site-packages   # known vulnerabilities
```

## Free automation and reports

The workflows use standard GitHub-hosted runners, which are free for public
repositories. Temporary release artifacts expire after three days. Packaging
PR checks keep no uploaded binaries. Actual release downloads remain available.

Review **Billing → Budgets and alerts** in your own account. For no paid
Actions usage, use a $0 Actions budget with **Stop usage when budget limit is
reached** enabled. An alert-only budget does not stop spending. Optional AI
features have their own usage rules; these workflows require no AI subscription.
In particular, **AI Scan for pull requests** is a separate metered feature,
including on public repositories. Leave it disabled for a setup with no AI
spending. CodeQL does not require AI Scan.

What runs when (meant to use about a third of the 2,000 job-minutes a month
the workflows used in November 2026):

| Workflow | Runs |
|:--|:--|
| CI | Every PR, whatever its base, so a PR stacked on another PR's branch is checked too; not again on the merge into `develop` |
| Flet GUI tests | PRs that change the window, the Flet pin or the device tests (otherwise the job is skipped); manual runs; every release |
| Desktop packaging | PRs that change packaging: Linux only. Manual runs and every release: all four builds |
| Platform tests | Unit tests on Windows, macOS, and Linux with Python 3.13: weekly on `develop`, manual runs, every release |
| CodeQL | Weekly, on `main`, and manual runs |
| Release | Merges into `main` that change the packages, and manual runs |
| Upstream watch | Weekly |

Every action is pinned to a commit SHA with its version in a comment;
Dependabot's monthly Actions update changes both.

Dependabot checks Python and Actions dependencies monthly and groups updates.
It does not watch `flet_integration/`: that project's Flet pin follows the
app's (see [GUI.md](GUI.md)).
Security updates are separate and may arrive earlier, sometimes as PRs against `main` that must be retargeted to `develop`. CodeQL scans Python and
workflow code. Read alerts in **Security and quality**; a completed scan does
not mean there are no findings. Review bot PRs before merging them.

Bug and feature forms live under **Issues → New issue**. Use **Discussions**
for questions. Ask for a small reproducible example and redacted logs; never
request real conversation archives or browser profiles. Private vulnerability
reporting and the [security policy](../SECURITY.md) cover security reports.

There is no guaranteed response time or obligation to implement every request.
You do not need an automatic issue-closing or AI triage bot for a small project.
