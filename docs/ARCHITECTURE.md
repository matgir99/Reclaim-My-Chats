# Architecture

Reclaim My Chats has two frontends over one set of native provider modules.
Both write the same on-disk database format.

```text
reclaim CLI ───────┐
                   ├── ArchiveController ─┬─ shared Playwright session
Flet desktop GUI ──┘                      │   ├── ChatGPT, Claude, Gemini
                                          │   └── Google AI Studio, DeepSeek, Kimi
                                          ├─ Google Antigravity, Claude Code, Codex
                                          │   (files on this computer)
                                          └─ writer, sync state, run manifests

Offline import and export commands ─────── importers/exporters ── database
```

The offline commands (`parse`, `import`, `export`) use the same writer and format
without a browser. The code map is in [AGENTS.md](../AGENTS.md#code-map).

## A run

Every run goes through `ArchiveController` (`reclaim/core/service.py`): the
window, `reclaim all` and single-provider commands. Before anything opens, it:

1. validates the settings (`config.SettingsError`);
2. checks the database folder (`core/database.py`: the `.reclaim-database.json`
   marker, adopting older databases);
3. locks the login data folder, when a browser is needed, and the database, when
   something will be written (`core/locks.py`);
4. opens the run log (`core/logs.py`).

An in-process lock also stops concurrent clicks in the window. Imports and the
offline AI Studio parser use the same checks through `offline_session`.

Local coding-agent providers (`antigravity`, `claudecode`, `codex`; up to 3 at
once) and cloud web providers (up to 4 dedicated tabs in one shared Chrome or
Chromium context) run concurrently. The browser opens lazily when the first
provider that needs it starts (`service._Browser`, backed by
`core/browser_async.py`); a browser that cannot start fails those providers and
not the others. `RunSummary.codes` stays in the user-selected provider order.

## Providers and the engine

Every provider runs on `reclaim/core/engine.py`. A provider class supplies only
what is specific to its service: `open` (log in and return a session), `listing`,
`from_url` and `fetch`. Its module holds one instance, `SPEC`, which
`service.provider(name)` returns. The engine owns everything else: the options,
the title, `--skip` and `--limit` filters, `--list`, `--dry-run`, skipping
unchanged chats, bounded concurrent fetching with start-time pacing and a single
pipelined background save queue per provider, progress events, saving, the run
manifest and the exit code.

Default download concurrency is 3 for `chatgpt`, `googleaistudio`, `deepseek`,
and `kimi`, 2 for `claude` and `googlegemini`, and 1 for local coding agents.
Attachment and image downloads inside a chat run up to 4 at once (preserving
original order), and ChatGPT fetches up to 3 Project listings at once.
`core/concurrency.py` propagates thread-local settings/routing state across
workers while isolating per-worker `engine._MISSED` lists.

**Requests** made from the page go through `core/retry.py`, one policy for all
providers: 401 and 403 stop at once, 429 waits as long as `Retry-After` asks
(setting a shared `AdaptiveLimiter` cooldown across sibling workers, collapsing
concurrency to 1, and doubling start pacing without stacking waits), and server
errors and failed requests are retried briefly. A request that fails for good
raises `retry.RequestFailed` with the HTTP status.

**Missing files.** An image or file that cannot be downloaded or read is reported
with `engine.missed`: the chat is saved without it, and the engine records a
version that makes the next three updates try again (`engine._missed_version`).

**Coding agents.** A class with `uses_browser = False` reads files on this
computer: Google Antigravity (`providers/antigravity.py`), Claude Code
(`claudecode.py`) and Codex (`codex.py`). It gets no page, a run of only such
providers does not lock the login data folder, and `capture` refuses it, as it has
no responses. When the settings name no providers, it runs only if
`Provider.present()` finds its files.

- All three build their turns with `providers/agent_transcript.py`: a user message
  starts a user turn, and the agent's replies and one line per action until the
  next one make an assistant turn.
- They never write to the agent's folder. SQLite files are opened so that nothing
  is created there (`sqlite_files.source_file`: `immutable` when no write-ahead
  log is open, a temporary copy when only half of one is there).
- Claude Code's listing keeps what it works out from each session file in
  `core/filecache.py`, keyed by size and modification time, so an update reads
  only the files that changed.
- `providers/antigravity_steps.py` reads Antigravity's protobuf steps directly,
  with only the field numbers it needs. A step that does not parse stops that chat
  instead of saving it incomplete.
- Their files exist only where the conversation ran, so each chat's record names
  that computer (`manifest.this_computer`). A provider is never asked about a chat
  from another computer (`engine._confirm_callback`), so several computers can
  share one database.

The formats are in [FORMATS.md](FORMATS.md), and the web services' in
[UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md).

## Logins and the browser

- **One browser window, dedicated tab per cloud provider.** `core/browser_async.py`
  runs Playwright's async persistent context on one background event-loop thread
  and exposes thread-safe synchronous proxies (`PageProxy`, `ContextProxy`, and
  friends) so provider worker threads drive separate tabs concurrently. A
  sentinel tab stays open until shutdown; Chrome's restored tabs are closed at
  start and end, and the window stays minimised until a login is needed.
  Event-listener callbacks dispatch off the event-loop thread so handlers that
  call back into `page.evaluate(...)` or `response.body()` cannot deadlock.
- **Is the login still valid?** A page can keep a login its service has ended.
  ChatGPT, Claude and DeepSeek are asked with one small request
  (`browser.LoginProbe`); Kimi's token is tested the same way, and Google's pages
  show their sign-in themselves. Startup readiness uses short polling
  (`browser.wait_until_ready`) instead of fixed sleeps. How each service refuses
  a login is in [UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md#what-each-service-needs).
- **Logins come last, one at a time.** In a run of several providers, those that
  need a login run again in a second pass after the other sources finish
  (`service._run_providers`). Interactive waits serialize on `browser._login_gate`:
  a queued provider reloads and re-probes once it enters the gate (so one Google
  sign-in satisfies both AI Studio and Gemini), background tab creation pauses
  while a login prompt holds focus, and the window minimizes only after the last
  queued login finishes. The check on startup waits with the browser in the
  background (`browser.quiet_login`).
- **Threads.** Playwright calls marshal onto the hub's event-loop thread, and
  *Bring browser forward* still uses a flag polled by the login waits
  (`wait_for_login`, `interactive_login`) so the window never blocks on browser
  calls.

The browser comes from the user's system (`browser.find_chrome`) or from
Playwright's browser folder (`browser.find_playwright_chromium`); it is not in the
desktop download. A packaged app's Playwright looks for Chromium only inside the
app, so `launch` passes the path itself. Without either, `core/chromium.py` runs
Playwright's own installer (**Download Chromium**, `reclaim install-browser`).

## Saving

Providers turn conversations into the models in `core/model.py`, and the engine
saves each chat with `manifest.save_chat`: `core/writer.py` writes the folder
(Markdown, `chat.json`, media), then `raw.json`, then the sync record. Every file
is written atomically (`core/fsutil.py`). Sync records classify chats as new,
changed, restored or unchanged. They are saved after every chat, and rebuilt from
the `chat.json` files when missing or damaged. [OUTPUT.md](OUTPUT.md) describes
the files.

`core/lifecycle.py` plans and applies moves to `_Archived/` and `_Deleted/`
([below](#following-chats-at-the-provider)). `core/tidy.py` retires duplicate
folders, by hand (`reclaim tidy`) or after a full update (`retire_older_copies`).

## Progress, status and logs

Progress is reported only as events (`core/events.py` lists the kinds): the code
emits a `ProgressEvent` and never prints. The controller sets where a run's events
go as the thread's route, so code deep in a provider needs no extra parameter.
`core/render.py` renders them for the terminal (`TerminalRenderer`), the log
(`LogRenderer`) and the window, which share one wording (`render.describe`). The
window receives them from the worker thread through an asyncio queue.

Status is read from local records, chat files and `.reclaim_checks.json`, on
another worker thread. It never guesses whether a chat changed at the service:
only a preview or an update can tell. `core/releases.py` looks for a newer release
without blocking, and `core/autostart.py` handles start at login and
notifications.

## Captures

`core/capture.py` turns a service's real responses into a file that can be shared
and kept as a test fixture. Each letter and digit of the chats is replaced; the
structure, field names, numbers, dates and the words the parsers look for stay
(those words are read from the provider code itself). Equal strings get equal
replacements, so ids and citation markers still match. `retry.recording()` records
the responses, never login requests.

## Settings and folders

Settings, database and login data share one writable folder: the checkout itself,
or the system's user data folder for an installed app. `.reclaim.json` has a
versioned format (`SETTINGS_VERSION = 2`) that migrates older keys. Environment
variables override it ([list](../README.md#settings)). `local_agents_subdir`
routes the coding agents through `database.provider_dir` and `iter_provider_dirs`,
while the lock and the marker stay at the database's root.

## Desktop package

The desktop app is made with `flet pack` and PyInstaller. The provider imports in
`core/service.py` are explicit so that PyInstaller includes them. Flet's device
tests run in another Flutter host, so each packaged app is also started on its own
(`desktop_smoke.py`). The Windows installer does not offer to start the app: a
program started by Setup cannot follow folder links made without admin rights, so
a database behind one could not be opened (WinError 448).

## Following chats at the provider

An update mirrors what happened in the chat app since the last run, and the
database stays a backup: a chat archived or deleted at the provider moves to
`_Archived/` or `_Deleted/` (with its last active path, so it can be moved
back), where the user decides whether to keep it ([output](OUTPUT.md)).
Updates follow a *check, review, merge* flow: *Check* builds a plan without
writing, *Review* shows it, and *Merge* downloads and moves only what was
approved.

### What an update follows

| At the provider | Detected by | Database action |
|:--|:--|:--|
| New chat | Listed, no sync record | Download |
| Edited chat | Listed, newer timestamp | Download again |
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

1. **No unrequested deletions.** By default, updates only move folders
   within the provider folder (`archived_action: "move"`, `deleted_action:
   "move"`). Permanent deletion during Sync occurs only when the user
   explicitly chooses `"delete"` for `archived_action` (active chats only;
   pre-existing `_Archived/` backups are kept) or `deleted_action`.
2. **Only complete listings count.** Absence is evaluated only after a
   provider listing finished every page without errors, rate limits or
   truncation. Otherwise no lifecycle move happens and the run says why.
3. **Confirm each absence.** Before moving a chat to `_Deleted`, fetch it
   directly: an HTTP 404 answer confirms deletion, an archived flag or
   archived listing means `_Archived`, and any other result leaves it in
   place as "unconfirmed". Only the status counts: a rate limit, server
   error, refused login or dropped connection never confirms a deletion,
   whatever its message says (an error message can contain "404" in a chat
   id). DeepSeek is the exception: it answers HTTP 200, and only its exact
   "invalid chat session id" answer counts (`deepseek._is_missing_chat`). An
   Antigravity conversation is deleted when its file is gone.
4. **Mass-change brake.** If a run would move more than 10% of a provider's
   saved chats, or more than 20 (whichever is smaller; only once it has at
   least five), it moves nothing until the user confirms in the review
   (`lifecycle.BRAKE_SHARE`, `BRAKE_MAX`). The same holds when a web service
   lists none of the two or more chats saved from it, which is what signing in
   with another account looks like; those chats stay held on later updates
   until they appear in a listing again or the user confirms them in the
   review.
5. **Audit trail.** Each move is appended to a per-provider event log
   (time, chat id, from, to, reason), and `chat.json` records the state
   (`active`, `archived`, `deleted`).

### What each web provider tells

| Provider | Archive feature | Deletion signal | Grouping |
|:--|:--|:--|:--|
| ChatGPT | Yes: `is_archived` on conversations; archived listing to confirm | HTTP 404 on the conversation request (verified live) | Projects (supported) |
| Claude | None known for chats | HTTP 404 on the conversation (verified live with a missing id) | Projects: mapped when present in conversation list metadata |
| Gemini | None known | Absent from listing; read request (`hNvQHb`) to confirm | Gems/notebooks: mapped when present in listing metadata |
| AI Studio | None | Absent from `ListPrompts` (`ResolveDriveResource` to confirm) | None |
| DeepSeek | None | Absent from listing; the history request answers HTTP 200 with "invalid chat session id" (verified live with a missing id) | None (pinned only) |
| Kimi | None known | Absent from listing; `GetChat` answers HTTP 404 `not_found` (verified live with a missing id) | Projects: listing uses `project_id: ""`; mapped when present on chat metadata |
