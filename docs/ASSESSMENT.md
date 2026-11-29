# Engineering assessment (29 November 2026)

A review of the whole project after the Antigravity, Claude Code and Codex
providers (stack #65–#68): quality, reliability, safety, efficiency, waste
and organisation, each finding with the evidence it rests on. The proposals
are tracked as tasks in the [roadmap](ROADMAP.md#phase-6-improvements-from-the-november-2026-assessment);
this file keeps the reasons. Measurements are from the owner's Linux
computer and GitHub Actions; repeat them before acting on a number.

## Measurements

| What | Result |
|:--|:--|
| Code | 4,963 lines in `reclaim/core`, 4,877 in `reclaim/providers`, 1,711 more in `reclaim/` (mostly `gui.py`, 1,535 lines); 7,858 lines of tests |
| Tests | 458 unit tests in 8 s; statement coverage 85% (`uv run --no-sync --with coverage coverage run --source=reclaim -m unittest discover -s tests`) |
| Lowest coverage | `googleaistudio.py` 37%, `kept_vault.py` 59%, `haevn_md.py` 64%, `kimi.py` 65%, `chatgpt_import.py` 69%, `claude.py` 70%, `googlegemini.py` and `chatgpt.py` 72%, `desktop_smoke.py` 0% (it runs only in the packaged app) |
| Static checks | ruff and pyright clean; average function complexity A (radon 4.6); 12 functions graded C (16–20, radon counts boolean operators that ruff's limit of 12 does not); maintainability index lowest for `gui.py` (C) |
| Security scan | bandit: no high findings; one medium (`urlopen` of a fixed HTTPS GitHub URL, a false alarm); low ones are `subprocess` with fixed arguments and 11 `try/except: pass` or `continue` blocks |
| Dependencies | `pip-audit`: no known vulnerabilities; `uv.lock` in sync; Flet 1.1.4 and ruff 0.17.6 available |
| Speed (real data) | `reclaim status` on the 691 MB database (607 chats): 0.28 s; listing: Antigravity 0.36 s, Claude Code 0.63 s, Codex 0.10 s; an update with nothing to do: 0.13 s; CLI start 0.07 s, window module import 0.12 s |
| Codex save of 57 threads | 2.4 GB peak memory and 12 s before #68's last commit; 382 MB and 4.8 s after (identical Markdown) |
| Web provider speed | the last ChatGPT update: 14 chats in 111 s (one chat at a time, with a pause between) |
| CI (30 days to 29 Nov) | 419 runs, 2,002 job-minutes (Linux 1,560, macOS 287, Windows 155): Flet GUI tests 608 (96 runs), Desktop packaging 600 (49), CI 366 (144), CodeQL 243 (107), Release 165 (7 releases) |
| Storage | the database is 691 MB; 14 `raw.json` files are over 5 MB |

## Findings

### Reliability and efficacy

1. **Failed media downloads are silent and never retried.** When an image or
   file cannot be downloaded, ChatGPT writes *[attachment could not be
   downloaded]* into the chat, Claude keeps only a link and Kimi drops the
   image (`chatgpt._download_asset`, `claude.py` image loop, `kimi._materialize_images`).
   No warning is shown and the chat counts as saved at that version, so no
   later update retries. Antigravity already does it right: a warning, and a
   version of its own (`… · N file(s) not read`) that makes the next update
   try again. Doing the same through the engine fixes every provider.
2. **Web providers rest on private interfaces.** Unavoidable; the live check
   before a release, `reclaim capture` and the upstream watch are the
   defences. Offline tests reach only part of their network code (coverage
   above). Recorded responses from `reclaim capture` would turn more of it
   into regression tests.
3. **New providers stay hidden.** A settings file that lists providers
   explicitly (the owner's) never offers one added later or newly found on
   the computer (Antigravity, Claude Code, Codex): the user must know to
   tick it in Settings.
4. **Two homes on one computer.** The installed app keeps its settings,
   login data and default database in `~/.local/share/ReclaimMyChats`, the
   source checkout in itself. The first test of the installed app started
   from scratch and needed the browser path, login folder and database set
   by hand. First-run setup could find an existing database and login data
   and offer to use them.
5. **Shared database through a sync service.** Lock files cannot stop two
   computers that start within the sync delay. Per-chat folders, the
   mass-change brake and #67's computer rule limit the damage; worth a
   sentence in the docs.
6. **Untested platforms.** CI runs the unit tests only on Linux with
   Python 3.14. Python 3.12 and 3.13 are supported but never tested (#68's
   zstd backport was checked by hand), nor are Windows and macOS beyond the
   packaged app starting. Windows paths in the local providers and Windows
   start-at-login are untested.

### Safety

7. **Good:** nothing is deleted without the owner (moves to `_Archived` and
   `_Deleted`, the brake, `retire_older_copies` off by default), atomic
   writes, lock files, read-only access to other programs' files (verified
   by before/after fingerprints), release checksums and build-provenance
   attestations, login data folder created `0700` and checked by Diagnostics.
8. **Supply chain:** GitHub Actions are pinned to version tags, not commit
   SHAs; Dependabot can keep SHA pins current. Windows and macOS builds are
   unsigned (paid; a decided deferral).
9. **Logs** hold chat titles (never content); fine locally, worth saying in
   SECURITY.md before anyone shares a log.

### Efficiency and waste

10. **CI uses five times GitLab Free's 400 minutes** (owner's planned move).
    By workflow:
    - *Flet GUI tests* run on every PR (96 runs, 608 min) whatever changed.
      Run them when the window, Flet pins or the device tests change, and in
      the release.
    - *Desktop packaging* builds and starts the app on four systems for every
      PR that touches `pyproject.toml` or `uv.lock` (49 runs, 600 min),
      mostly dependency updates. On PRs, Linux alone is enough; all four run
      in the release anyway.
    - *CodeQL* on every PR (243 min): weekly and on `main` is enough for a
      one-person project.
    - *CI* runs again on every push to `develop` after the PR already ran it
      (48 pushes).
    - *Release* builds everything for every merge to `main`, including
      documentation-only merges (165 min for 7 releases). Release only when
      the package changed, or on demand.
    Together these would cut roughly two thirds. GitLab Free has no macOS
    runners at all, so the release builds need another home either way.
11. **Codex memory** (fixed in #68): rollouts were read whole and each subagent
    re-read its parent.
12. **Web downloads are sequential with a pause** (ChatGPT: 14 chats in
    111 s). Two or three at once would be faster, but services may limit or
    block it; worth a measured trial on one provider.
13. **Local providers re-read every file on each listing** (Claude Code reads
    whole session files: 0.63 s and 120 MB now). Caching by size and time
    would keep this flat as histories grow.
14. **`raw.json` takes much of the database**; an option to compress it, or
    to keep it only for chats that failed to parse, would save space on a
    synced folder.

### Organisation

15. **`gui.py` is one 1,535-line class** mixing layout, run handling, dialogs
    and settings; its tests reach into controls by position. Splitting it
    into the main view, the provider table, the dialogs (settings, setup,
    diagnostics, review, tidy) and the run controller would make window
    changes safer.
16. **Repeated code.** Every provider module repeats the same four functions
    (`build_parser`, `parse_args`, `run_session`, `main`); the engine could
    supply them. Antigravity's turn builder (`antigravity_steps._Segment` and
    `Transcript`) duplicates `agent_transcript.py`.
17. **Documentation.** About 1,900 lines across ten files, mostly current.
    `CLI_REDESIGN.md` is now the command-line reference but still named for
    the 2026 redesign; `UPSTREAM_REVIEW.md` mixes dated review logs with the
    format notes the providers depend on; the roadmap keeps every finished
    phase in full. The local handover file had grown to 42 KB of history that
    git and the PRs already hold.
18. **Process.** Stacked PRs whose base is another PR's branch get no CI (the
    workflows run only for PRs into `develop` and `main`), so #68's last push
    needed its base switched to `develop` and back. Codex found five real
    issues after the PRs were opened; running the `code-review` skill before
    opening a PR would catch most of them earlier.

### Unused potential

19. **GitHub Copilot Chat in VS Code:** 26 sessions on the owner's computer
    (VS Code Insiders, `workspaceStorage/*/chatSessions`), local like Claude
    Code's; a natural next provider.
20. **Search in the window** across the 607 saved chats (a full-text index
    beside the database).
21. **Scheduled updates** (every few hours while the app runs); today only a
    check at startup and start at login.
22. **Codex cloud tasks and Claude Code on the web**, kept in the account;
    need the web requests checked live with the owner.
23. **Chat history:** a chat changed at the provider is overwritten; keeping
    earlier versions (or a diff) would keep edits and regenerated answers.
24. **More services:** Perplexity, Grok, Microsoft Copilot, Le Chat (Grok
    already appears in the Kept import).
25. **Exports:** a browsable HTML copy or an Obsidian vault with links.

## Window assessment

Looked at on 29 November 2026 by serving the real window as a local web page
(`flet-web`, `view=WEB_BROWSER`, `BROWSER=/bin/true` so no browser opens) and
taking screenshots with headless Chromium at 1200×900, 1200×1300 and 800×720,
with a throwaway home holding the owner's Antigravity, Claude Code and Codex
chats (87). The same way works for checking any later window change without
opening it on the desktop.

26. **Header.** Setup, Diagnostics and Settings wrap onto their own line
    under the title although there is room beside it (the title's inner row
    takes the full width inside a wrapping row), and the tagline comes after
    them instead of under the title.
27. **Provider status lines are long and repetitive.** *17 chats in database ·
    last download 2026-11-29 15:15:23 · last checked 2026-11-29 15:15:23 ·
    last run 17 ok, 0 failed*: two full timestamps, "0 failed", and at 800
    pixels three lines per row. A short line (*17 chats · updated today
    15:15*) with the details in a tooltip reads at a glance.
28. **Every row's chip says *Ready***, also for a service never logged in to;
    it says nothing the row's text does not.
29. **Settings and Setup open on nine provider checkboxes**, one per line, so
    the settings themselves (folders, Kimi region, browser, login wait,
    startup and replacement options) are below the fold and Codex is cut off.
    A wrapping grid of checkboxes fits them in three rows. The two dialogs
    also repeat the same fields.
30. **Counts disagree.** The window says *87 chats in the database*;
    Diagnostics says *78 chats* (it leaves out the 9 archived).
31. **"Check for updates"** previews which chats an update would fetch, but
    reads like checking for a new version of the app (which the window also
    does); the startup setting uses the same words.
32. **New providers are not offered** (finding 3): the window could say
    *Found on this computer: Claude Code, Codex* and enable them with one
    click, asking once per provider.
33. **Code:** the window is one class of 1,535 lines (finding 15), and its
    tests find settings fields by position, so adding a provider shifts them
    (it happened with #68).
34. **A banner that could not be drawn.** The *Download Chromium* banner
    (#66) put a text that fills the remaining width inside a row that wraps;
    Flutter cannot lay that out, and the window drew a grey error box instead
    of the banner, on exactly the computers that need it. Unit tests check
    controls, not layout, so only the screenshots found it (fixed in #70).
    Every window change should be looked at this way before it is merged.
