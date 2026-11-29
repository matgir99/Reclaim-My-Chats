# Roadmap

Planned work for Reclaim My Chats, in the order it will be done. The phases
come from the November 2026 engineering assessment of stability,
maintainability and ease of use. Finished tasks are ticked here and
described in the document they affect.

## Principles

1. **The window is the main interface.** Everything a user needs works in
   the desktop app without a terminal: setup, logins, checking and saving
   chats, reviewing changes, settings and troubleshooting. The command line
   offers the same operations for scripts and experienced users. A feature
   is finished only when it works in the window; a feature that exists
   only on the command line is not done.
2. **Never lose data, never delete on the user's behalf.** Updates add
   chats, replace them with newer copies or move folders. Permanent
   deletion is always an explicit user action.
3. **Fail loudly and safely.** When the settings are invalid, the database
   folder is missing, another run is in progress or a provider changed,
   stop and say what happened and how to fix it, in the window and on the
   command line. Never fall back silently.
4. **Check against the real services before every release.** Synthetic
   tests cannot see provider changes. A read-only live check of every
   provider is part of each release.

Terms: the **database** is the local folder holding every saved chat.
**Archived** means only a provider's own archive feature. **Deleted** means
a chat no longer exists at the provider.

Each task below names what the window offers (**Window**) and what the
command line offers (**CLI**) where the task is visible to users.

## Phase 0. Release the provider fixes

- [x] Merge `develop` into `main`. This publishes the fixes for ChatGPT,
      Claude, DeepSeek, Kimi and the Google logins to users of the
      desktop download. (PR #12.)

## Phase 1. Protect the database

Goal: no interruption, crash, settings mistake or missing folder can lose
progress records or silently start a new, empty database.

- [x] Save sync records after every chat, and write every file atomically
      (a temporary file, then a rename). An interrupted run keeps the
      records of every chat it saved, which also makes a Stop button safe.
- [x] Validate the settings file at start. An invalid file stops with a
      clear message instead of falling back to defaults. **Window:** a
      banner with *Open settings folder* and *Reset settings*. **CLI:** the
      message and exit code 2.
- [x] Mark each database with `.reclaim-database.json`, which records its
      format version. A missing database folder is never created on the
      fly, except the default location on first use. Existing databases
      are recognised and marked automatically. **Window:** a banner with
      *Retry*, *Choose folder* and *Create database here*; choosing an
      empty folder in Settings creates the database. **CLI:** `reclaim
      init`.
- [x] Lock files in the database and the login data folder, naming the
      computer and process. A lock left by a process that no longer runs
      on this computer is cleared automatically. **Window:** a dialog that
      names the holder and offers *Remove lock*. **CLI:** `reclaim
      unlock`.
- [x] Run every command through the shared controller, so these checks
      apply however a run starts. (Moved forward from Phase 2.)
- [x] A rotating log file in the data folder that records every run,
      including provider output and errors. Failed `raw.json` writes are
      reported. **Window:** *Open log folder*.
- [x] Safe, unique folder and file names: no trailing dots or spaces and
      no names Windows reserves (such as CON or AUX). Two different chats
      with the same title get separate folders instead of sharing one.
- [x] `chat.json` records the provider's timestamp, the save time, the
      chat's state and a format version. Missing or damaged sync records
      are rebuilt from the chat files, keeping the damaged file as a
      backup. Chats saved earlier get their timestamps when the database
      is first marked.

## Phase 2. One provider engine

Goal: a fix made once reaches every provider, and provider changes are
caught before users see them.

- [x] A shared engine for the download loop, filters, dry runs, saving
      and the run record (`core/engine.py`), and one request policy for
      retries and rate limits that honours `Retry-After`
      (`core/retry.py`). Each provider supplies only how to log in, list
      its chats, read a chat URL and fetch one chat. The shared login
      check is part of Phase 3's login task.
- [x] Progress reported only as structured events, rendered once each for
      the window, the terminal and the log file (`core/events.py`,
      `core/render.py`). The window now shows when a provider waits for a
      login.
- [x] A capture tool that records a real provider response with every
      text value replaced, so a format change becomes a test fixture.
      **Window:** *Capture a chat* in Diagnostics. **CLI:** `reclaim capture PROVIDER URL [-o FILE]`.
- [x] Diagnostics: offline checks (browser, settings, database, locks) and
      a read-only live check that lists every provider. **Window:** a
      Diagnostics panel with *Copy diagnostics*. **CLI:** `reclaim doctor`
      and `reclaim doctor --live`.
- [x] Release checklist: the live check runs before merging into `main`
      ([releasing](RELEASING.md)).
- [x] CI on Python 3.12 and 3.14, a lock file for builds (`uv.lock`,
      installed with hash checks), ruff's bugbear and pyupgrade rules, and
      a weekly workflow that reports new commits in the reference projects
      listed in the [provider review](UPSTREAM_REVIEW.md).

## Phase 3. A clearer app

Goal: someone who never opens a terminal can set up the app, log in,
update the database and solve common problems.

- [x] First-run setup: find an existing database and login data folder or
      create new ones, choose providers, check that Chrome is installed,
      and log in to each provider.
- [x] Main window as a provider table: a status chip, chats in the
      database, last checked, and a *Log in* or *Review* button per row.
- [x] One shared login check for every provider (a real request, not
      only a cookie or token), run by the engine, and the same login wait
      everywhere. A visible banner says which provider needs a login, with
      a button that brings the browser window forward.
- [x] A *Stop* button that ends a run after the current chat.
- [x] Plain labels: *Check for updates*, *Download everything again*,
      *Login data folder*. Show "last checked" separately from "last
      download".
- [x] Every setting in the window, including the Kimi region, the Chrome
      location and the login wait. Environment variables remain only as
      overrides.
- [x] Version number and a notice when a new release is available.
- [x] A version number in the settings file, with migrations.

## Phase 4. Follow chats at the provider

### Goal

An update mirrors what happened in the chat app since the last run: new
and edited chats, renamed chats, chats moved between projects or
notebooks, archived chats and deleted chats. The database remains a
backup: chats that are archived or deleted at the provider move into
separate folders, where the user decides whether to keep them.

Updates follow a *check, review, merge* flow. *Check* contacts the
providers and builds a plan without writing anything. *Review* shows the
plan per provider; the user merges everything, merges selected items or
skips. *Merge* downloads and moves only the approved items.

### Folder layout

```
<database>/<Provider>/
├── <Project>/<Chat>/            # active chats, as today
├── <Chat>/
├── _Archived/<Project>/<Chat>/  # archived at the provider
└── _Deleted/<Project>/<Chat>/   # no longer at the provider
```

The relative path inside `_Archived` and `_Deleted` is the chat's last
active path, so a chat can be restored by moving it back. The leading
underscore keeps these folders apart from chat and project names. The
writer must rename a project or chat whose folder name would equal one of
them.

### Lifecycle events

| At the provider | Detected by | Database action |
|:--|:--|:--|
| New chat | Listed, no sync record | Download (today) |
| Edited chat | Listed, newer timestamp | Download again (today) |
| Renamed, or moved to another project | Listed title or project differs from the record | Download again and move the folder |
| Archived | In the provider's archived listing | Move to `_Archived/` |
| Unarchived or restored | Listed again with an `_Archived`/`_Deleted` record | Move back, then update normally |
| Deleted | Missing from a complete listing and confirmed missing | Move to `_Deleted/` |

When a chat is saved in a new folder, its previous folder is retired
(`retire_previous`). Sync records store `title`, `project`, and `state`, so
renames and project moves are detected in both updates and `--dry-run`
previews even when the provider timestamp stays unchanged.

### Safety rules

These rules exist because an API change can make every chat look deleted;
in November 2026 a DeepSeek and a Kimi listing change each made complete
listings look broken.

1. **Never delete.** Updates only move folders within the provider folder.
2. **Only complete listings count.** Absence is evaluated only after a
   provider listing finished every page without errors, rate limits or
   truncation. Otherwise no lifecycle move happens and the run says why.
3. **Confirm each absence.** Before moving a chat to `_Deleted`, fetch it
   directly: an HTTP 404 answer confirms deletion, an archived flag or
   archived listing means `_Archived`, and any other result leaves it in
   place as "unconfirmed". Only the status counts: a rate limit, server
   error, refused login or dropped connection never confirms a deletion,
   whatever its message says (an error message can contain "404" in a chat
   id).
4. **Mass-change brake.** If a run would move more than a small share of a
   provider's chats (proposed: 10% or 20 chats, whichever is smaller), it
   moves nothing until the user confirms in the review.
5. **Audit trail.** Each move is appended to a per-provider event log
   (time, chat id, from, to, reason), and `chat.json` records the state
   (`active`, `archived`, `deleted`).

### Provider capabilities (verify live before enabling each)

| Provider | Archive feature | Deletion signal | Grouping |
|:--|:--|:--|:--|
| ChatGPT | Yes: `is_archived` on conversations; archived listing to confirm | HTTP 404 on the conversation request (verified live) | Projects (supported) |
| Claude | None known for chats | HTTP 404 on the conversation (verified live with a missing id) | Projects: mapped when present in conversation list metadata |
| Gemini | None known | Absent from listing; read request (`hNvQHb`) to confirm | Gems/notebooks: mapped when present in listing metadata |
| AI Studio | None | Absent from `ListPrompts` (`ResolveDriveResource` to confirm) | None |
| DeepSeek | None | Absent from listing; the history request answers HTTP 200 with "invalid chat session id" (verified live with a missing id) | None (pinned only) |
| Kimi | None known | Absent from listing; `GetChat` answers HTTP 404 `not_found` (verified live with a missing id) | Projects: listing uses `project_id: ""`; mapped when present on chat metadata |

All six providers are implemented with synthetic tests; verify each live with
`reclaim doctor --live` before releasing.

### Tasks

- [x] Sync records with title, project and state.
- [x] A completeness flag returned by every provider listing.
- [x] A lifecycle planner shared by all providers: classify, confirm,
      apply the brake, report.
- [x] ChatGPT archived listing and deletion confirmation, then the other
      providers one at a time, including Claude, Kimi and Gemini grouping.
- [x] Moves into and out of `_Archived` and `_Deleted`, with the event
      log. (The writer already reserves both names.)
- [x] Check without writing, and merge of an approved subset.
- [x] Tidy: find chats saved in more than one folder and retire stale
      copies after a preview. Covers the duplicates created before
      November 2026. **Window:** a *Tidy* action with a preview.
      **CLI:** `reclaim tidy`.
- [x] Replace older copies of a chat automatically after an update of every
      chat, with Tidy's safe rules (an older copy goes only when everything it
      says is in the current copy; its media is moved over, never dropped), as
      a setting that is off by default. A run also reports what it filed away
      or replaced, in the window's summary and notification, the terminal and
      the log, and records a replacement in the audit trail. **Window:** a
      Settings option. **CLI:** `"retire_older_copies": true` in `.reclaim.json`.
- [x] **Window:** the review dialog (per-provider lists with checkboxes,
      merge all, merge selected, skip); a review screen for `_Archived`
      and `_Deleted` to open, restore or permanently delete chats with
      confirmation; counts per state in the provider table.
      **CLI:** the same plan in `--dry-run`, and `reclaim status` counts
      per state.
- [x] **Window:** setting to check for updates when the app starts (off
      by default). Opening the app then runs *Check* and shows *Review*
      when something was found. The automatic check never waits for a
      login; a provider that needs one shows *Log in*.
- [x] **Window:** setting to start the app at login (off by default),
      creating a per-user autostart entry: an XDG autostart `.desktop`
      file on Linux, a `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
      value on Windows, and a login item on macOS. Turning it off removes
      the entry.
- [x] A run summary after each merge, also as a desktop notification.

## Phase 5. Packaging and updates

Goal: installing, updating and removing the app works the way people
expect on each system, and fixes reach users quickly.

- [x] Build the desktop apps from the GUI dependencies only, removing
      about 20 MB of unused libraries.
- [x] Linux: an AppImage with an unpacked folder inside (faster start) and
      a `.deb` for Debian, Ubuntu and Mint, both with a menu entry and
      icon. Build on an older base (glibc 2.35 or lower) so Ubuntu 22.04,
      Debian 12 and Mint 21 can run it; v3.3.3 needs glibc 2.38.
- [x] Windows: a per-user installer that needs no administrator rights,
      with a Start menu entry, an uninstaller and the start-at-login
      option.
- [x] macOS: a `.dmg` with drag-to-Applications, plus an Intel build.
- [x] The Python wheel and source distribution on every GitHub Release, so
      the command line installs with `pipx install` of the wheel. A PyPI
      upload step exists but is switched off (decided on 20 November 2026): it
      runs only when the repository variable `PYPI_PUBLISH` is `true` and
      Trusted Publishing is registered on `pypi.org` ([releasing](RELEASING.md)).
- [x] Build-provenance attestations on release files.
- [x] A computer without Chrome or Chromium (29 November 2026): the window
      offers **Download Chromium**, which fetches the build the bundled
      Playwright drives, for the system and processor, into Playwright's
      browser folder (`reclaim install-browser` on the command line). The
      packaged app also starts a Chromium already in that folder, and names a
      Flatpak Chrome as unusable. Not bundled in the downloads: that would add
      about 200 MB to each of them, also for everyone who has Chrome.
- [ ] Later, if users need it: code signing for Windows and macOS (paid).

Not planned: a Flatpak or Snap, whose sandbox blocks starting the
installed Chrome and writing to any folder the user chooses, and a
container, which cannot show a browser for logins on the user's desktop.

Decided on 20 November 2026 not to build for now:

- Window screens for the offline commands `parse`, `import` and `export`.
  They stay command-line only; the first to build, when someone needs it, is
  an import screen for an official ChatGPT export.
- Desktop notifications on Windows. They cannot be tested without a Windows
  computer, and the window already shows each run's summary.
- A different folder layout for a project that shares a name with a chat
  (the project's chats are saved inside that chat's folder). Moves and
  permanent deletes already leave the other chats alone ([output](OUTPUT.md)),
  and changing the layout would change where existing databases keep files.

## Google Antigravity (November 2026)

Goal: Antigravity's agent conversations (the desktop app and its VS Code
extension) are saved like the other providers' chats, in the window and on
the command line.

- [x] A provider that reads Antigravity's folder on this computer, with no
      browser and no login: titles as Antigravity shows them, projects as
      folders, the client in the Source line, replies with one line per agent
      action, plans, questions and answers, artifacts as files, subagents as
      their own chats, and `_Deleted/` for a conversation Antigravity no
      longer has ([format notes](UPSTREAM_REVIEW.md#google-antigravity)).
- [x] Runs open the browser only for providers that need it; a run of only
      Antigravity takes no lock on the login data folder.
- [ ] Check the desktop app and the `agy` command line on a computer that has
      them (only the VS Code extension's conversations have been read).

Decided on 28 November 2026 not to build for now:

- Tool output in the Markdown. Commands' output and file contents can be
  megabytes per conversation; each action keeps its one-line summary, and
  `raw.json` keeps the first 20,000 characters of each output.
- Reading the encrypted `.pb` conversations of early desktop app versions.
  A run says how many there are.
- A window setting for Antigravity's folder. It is the same on every system;
  `RECLAIM_ANTIGRAVITY_DIR` covers the exception.

## Claude Code and Codex (November 2026)

Goal: the sessions of the coding agents Claude Code and Codex are saved like
Antigravity's, from every computer that runs Reclaim My Chats into one
database.

- [x] A database shared by several computers: a chat read from local files
      records the computer, and only a run on that computer files it as
      deleted (29 November 2026).
- [x] Claude Code: sessions and subagents from `~/.claude/projects`, the
      conversation as Claude Code shows it after rewinds and compactions,
      titles as Claude Code shows them, the session's folder as project,
      pasted images, one line per action ([format notes](UPSTREAM_REVIEW.md#claude-code)).
- [x] Codex: threads and subagents from `~/.codex` (zstd-compressed, a long
      thread in several files), names, folders and archived state from
      Codex's index, one line per action ([format notes](UPSTREAM_REVIEW.md#codex)).
- [x] A local folder with nothing in it is nothing to save, not a failed run.
- [ ] Codex cloud tasks (chatgpt.com/codex) and Claude Code on the web
      (claude.ai/code): they are kept in the account, not on a computer, and
      need the web services' requests checked live with the owner present.

Decided on 29 November 2026 not to build for now:

- `_Deleted/` for Claude Code and Codex. Claude Code removes sessions older
  than 30 days by default, so a missing file says nothing about the user.
- Tool output in the Markdown, as for Antigravity; `raw.json` keeps the
  first 2,000 characters of each output (these agents run thousands of
  commands per thread).
- The text of Codex's messages between agents: Codex keeps it encrypted, in
  the subagent's file and in the parent's; the chat says so.

## Phase 6. Improvements from the November 2026 assessment

Goal: act on the [assessment of 29 November 2026](ASSESSMENT.md); the
numbers in brackets are its findings. Roughly in order of value for effort.

Reliability and efficacy:

- [x] A failed image or file download warns and is retried by the next
      updates (three at most), for every provider, through the engine (1).
- [x] Offer providers newly found on the computer when the settings list
      providers explicitly, once per provider (3, 32; window PR #70).
- [ ] Turn `reclaim capture` recordings into regression tests for the web
      providers with the lowest coverage: Google AI Studio, Kimi, Claude,
      Gemini, ChatGPT (2).
- [x] First-run setup finds an existing database and login data folder and
      offers to use them (4; `core/discover.py`; `reclaim doctor` lists them on a
      first start).
- [x] Run the unit tests on Python 3.13, and on Windows and macOS, weekly
      and in the release (6; 3.12 and 3.14 already ran on every PR).

Waste and cost (CI is about 2,000 job-minutes a month; GitLab Free has 400) (10):

- [x] Flet GUI tests only when the window, Flet pins or device tests change,
      and in the release.
- [x] Desktop packaging on PRs: Linux only; all four systems in the release.
- [x] CodeQL weekly and on `main` only.
- [x] No second CI run on the push to `develop` after a PR's run.
- [x] A release only when the package changed (not for documentation), or
      on demand.
- [x] CI for PRs into any branch, so stacked PRs are checked (18).

Organisation:

- [x] Split `gui.py` into the main view, the provider table, the dialogs and
      the run controller; tests find controls by key, not position (15, 33).
- [x] Let the engine supply each provider module's `build_parser`,
      `parse_args`, `run_session` and `main`; build Antigravity's turns with
      `agent_transcript.py` (16).
- [ ] Rename `CLI_REDESIGN.md` to `CLI.md`; move the format notes out of
      `UPSTREAM_REVIEW.md`; keep finished roadmap phases short (17).
- [ ] Run the `code-review` skill before opening a PR (18).
- [x] Pin GitHub Actions to commit SHAs, kept current by Dependabot (8).

Performance and storage:

- [ ] Try two or three downloads at once on one web provider, measuring
      errors and speed (12).
- [x] Cache local providers' listings by file size and time (13; Claude Code: 0.52 s to
      0.001 s on the owner's 14 sessions; Codex and Antigravity are fast already).
- [x] An option to compress `raw.json`, or keep it only for chats that failed
      to parse (14): compression, off by default (`compress_raw`; 390 MB of
      `raw.json` in the owner's 691 MB database compress to about a sixth).
      Keeping it only for failed chats was not built: compressed, every
      chat's response stays available for a later parser fix.

The window (26–31), done in the window PR (#70) on top of the stack:

- [x] Title, version and buttons on one line, tagline under the title.
- [x] Short provider status lines with the details in a tooltip.
- [x] Settings and Setup list the providers in a wrapping grid.
- [x] Diagnostics counts the chats the way the window does.
- [x] "Check for new chats" instead of "Check for updates".

New features (19–25), each its own decision:

- [ ] GitHub Copilot Chat in VS Code (26 sessions on the owner's computer).
- [ ] Search across the database in the window.
- [ ] Scheduled updates while the app runs.
- [ ] Codex cloud tasks and Claude Code on the web (live, with the owner).
- [ ] Earlier versions of a chat kept when it changes at the provider.
- [ ] Perplexity, Grok, Microsoft Copilot, Le Chat.
- [ ] A browsable HTML copy or an Obsidian vault.
