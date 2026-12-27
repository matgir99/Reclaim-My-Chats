# Roadmap

Planned work for Reclaim My Chats, in the order it will be done. Phases 0–5
came from an engineering assessment of stability, maintainability and ease
of use, and are done; Phase 6 comes from the [assessment of 29 November
2026](ASSESSMENT.md). Finished tasks are ticked here and described in the
document they affect.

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

## Done

Each phase's work is described in the document it affects; the PRs and git
history hold the details.

- **Phase 0. Release the provider fixes** (PR #12).
- **Phase 1. Protect the database:** sync records saved after every chat and
  atomic writes; settings validated at start; the database marker
  (`.reclaim-database.json`, `reclaim init`); lock files (`reclaim unlock`);
  every command through the shared controller; a rotating log file; safe,
  unique folder names; `chat.json` with timestamps, state and format.
- **Phase 2. One provider engine:** the shared engine and request policy;
  structured progress events; `reclaim capture`; Diagnostics and `reclaim
  doctor [--live]`; the live check in the release checklist; CI with a lock
  file and the weekly upstream watch.
- **Phase 3. A clearer app:** first-run setup; the provider table; one login
  check with a login banner; Stop; plain labels; every setting in the window;
  version and release notice; versioned settings.
- **Phase 4. Follow chats at the provider:** `_Archived/` and `_Deleted/`
  with the safety rules in [ARCHITECTURE.md](ARCHITECTURE.md#following-chats-at-the-provider);
  check, review and merge; Tidy and the `retire_older_copies` setting;
  startup check and start at login; run summaries and notifications.
- **Phase 5. Packaging and updates:** desktop apps from the GUI
  dependencies only; AppImage and `.deb` on glibc 2.35; a per-user Windows
  installer; macOS `.dmg` for both processors; the Python wheel on every
  release (PyPI switched off); build-provenance attestations; **Download
  Chromium** for a computer without Chrome.
- **Google Antigravity** (November 2026): read from Antigravity's folder,
  no browser ([format notes](FORMATS.md#google-antigravity)).
- **Claude Code and Codex** (November 2026): read from their folders; one
  database shared by several computers ([format notes](FORMATS.md#claude-code)).
- **Desktop GUI redesign & reliability** (December 2026, PRs #86 & #87):
  left-sidebar workspace (**Sync**, **Database**, **Settings**, **Help &
  Diagnostics**) with guided first-run onboarding; separate archived/deleted
  handling policies; default-on `raw.json` compression and startup check;
  per-text selection and custom `collapsible_section` controls; minimized
  on-screen Chromium browser launches with two-step CDP restore and
  Edge/Brave/Vivaldi auto-detection; Gemini login-wait resilience, Codex rollout
  filtering, binary download retries, and ChatGPT link/image handling.
- **Per-computer local-agent subfolder** (December 2026, PR #88): optional
  `local_agents_subdir` routing for Antigravity, Claude Code, and Codex across
  core storage, discovery, CLI lock resolution, GUI, and HAEVN export.

## Still open from earlier phases

- [ ] Code signing for Windows and macOS, if users need it (paid).
- [ ] Check Antigravity's desktop app and `agy` command line on a computer
      that has them (only the VS Code extension's conversations have been read).
- [ ] Codex cloud tasks (chatgpt.com/codex) and Claude Code on the web
      (claude.ai/code): kept in the account, not on a computer; the web
      services' requests need checking live with the owner present.

## Decided not to build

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

Antigravity, decided on 28 November 2026 not to build for now:

- Tool output in the Markdown. Commands' output and file contents can be
  megabytes per conversation; each action keeps its one-line summary, and
  `raw.json` keeps the first 20,000 characters of each output.
- Reading the encrypted `.pb` conversations of early desktop app versions.
  A run says how many there are.
- A window setting for Antigravity's folder. It is the same on every system;
  `RECLAIM_ANTIGRAVITY_DIR` covers the exception.

Claude Code and Codex, decided on 29 November 2026 not to build for now:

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
- [x] Rename `CLI_REDESIGN.md` to `CLI.md`; move the format notes out of
      `UPSTREAM_REVIEW.md` (to `FORMATS.md`); keep finished roadmap phases
      short, with their lasting rules in ARCHITECTURE (17).
- [x] Run the `code-review` skill before opening a PR (18; in AGENTS.md).
- [x] Say that logs hold chat titles (SECURITY.md) and what a database shared
      through a sync service can and cannot prevent (README) (5, 9).
- [x] Pin GitHub Actions to commit SHAs, kept current by Dependabot (8).

Performance and storage:

- [ ] Try two or three downloads at once on one web provider, measuring
      errors and speed (12; implementation plan lives in
      `docs/PARALLEL_SYNC_PLAN.md` on `feat/parallel-sync-engine`).
- [x] Cache local providers' listings by file size and time (13; Claude Code: 0.52 s to
      0.001 s on the owner's 14 sessions; Codex and Antigravity are fast already).
- [x] An option to compress `raw.json`, or keep it only for chats that failed
      to parse (14): compression, on by default (`compress_raw`; 390 MB of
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
- [ ] Automatic change detection and background auto-sync (#89): event-driven
      filesystem watching with debounced auto-sync for local coding agents
      (Google Antigravity, Claude Code, Codex), plus timer-based background
      polling with optional auto-sync for cloud services (pausing quietly on
      expired logins and keeping the mass-change safety brake active).
- [ ] Codex cloud tasks and Claude Code on the web (live, with the owner).
- [ ] Earlier versions of a chat kept when it changes at the provider.
- [ ] Perplexity, Grok, Microsoft Copilot, Le Chat.
- [ ] A browsable HTML copy or an Obsidian vault.
