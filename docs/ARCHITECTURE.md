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

`reclaim/core/service.py` parses provider arguments and runs selected native
providers in one browser session. Every run goes through this controller:
the GUI, `reclaim all` and single-provider commands. Before a browser opens
it validates the settings (`config.SettingsError`), checks the database
folder (`core/database.py`: the `.reclaim-database.json` marker, adopting
older databases), takes lock files on the login data folder and the
database (`core/locks.py`), and opens the run log (`core/logs.py`). A
provider whose class sets `uses_browser = False` reads files on this
computer: Google Antigravity (`providers/antigravity.py`), Claude Code
(`providers/claudecode.py`) and Codex (`providers/codex.py`; all three
build their turns with `providers/agent_transcript.py`). Claude Code's listing
keeps what it works out from each session file in `core/filecache.py`, a
cache in the user's cache folder keyed by the file's size and modification
time, so an update reads only the files that changed (Codex lists from its own
index, and Antigravity's listing is fast already). Such a provider is handed no
page, a run of only such providers takes no lock on the login data folder,
and the browser opens when the first provider that needs it starts
(`service._Browser`). A browser that cannot start fails the providers that
need it, each with the error, and not the others. Such a provider has no
responses to capture, so `capture` refuses it, and when the settings name no
providers it runs only if `Provider.present()` finds its files
(`config.selected_providers(..., present=service.present)`). Imports and the offline AI Studio parser use the same
checks through `offline_session`. An in-process lock also stops concurrent
GUI clicks.

Every provider runs on `reclaim/core/engine.py`. A provider class supplies
only what is specific to its service: `open` (log in and return a session),
`listing`, `from_url` and `fetch`; its module holds one instance, `SPEC`,
which `service.provider(name)` returns. The engine owns the command-line
options (`Provider.parse_args`), the title, `--skip` and `--limit` filters,
`--list`, `--dry-run`, skipping unchanged chats, the download loop with its
progress events (`Provider.run_session`), saving, the run manifest and the
exit code; `python -m reclaim.providers.<name>` runs `SPEC.main()`, the same
path as `reclaim <name>`. Requests made from the page go
through `reclaim/core/retry.py`, one policy for all providers: 401/403 stop
at once, 429 waits as long as `Retry-After` asks, server errors and failed
requests are retried briefly. A chat's image or file that still cannot be
downloaded (or read) is reported with `engine.missed`: the chat is saved
without it, and the engine warns and records a version that makes the next
three updates try again (`engine._missed_version`). A request that fails for good raises an error
that carries the HTTP status of the last response (`retry.RequestFailed`), and
a provider decides a chat is deleted only from that status being 404
(`retry.is_not_found`), never from the error text. DeepSeek is the one
exception: it answers HTTP 200 for a chat that does not exist, with business
code 1 and the message "invalid chat session id" in the reply, and only that
exact answer counts (`deepseek._is_missing_chat`). Antigravity has no
requests: a conversation is deleted when its file is gone from Antigravity's
folder. Those files are only on the computer where the conversation ran, so
the engine records that computer with each chat of a provider that reads
local files (`manifest.this_computer`, the `computer` field of the sync
record) and never asks the provider about a chat saved from another computer
(`engine._confirm_callback`): one database can be shared by several computers.

Antigravity keeps each conversation as a SQLite file whose `steps` table holds
one protobuf message per step. `providers/antigravity_steps.py` reads that
wire format directly (no protobuf library), using only the field numbers it
needs, taken from the schema embedded in Antigravity's `agy` program; a step
that does not parse stops that chat with a message instead of saving it
incomplete. Its turns are built like those of Claude Code and Codex: a user
message starts a user turn, and the agent's replies and one line per action
until the next one make an assistant turn (`providers/agent_transcript.py`). The databases are opened so that SQLite creates nothing in
Antigravity's folder (`sqlite_files.source_file`: `immutable` when no
write-ahead log is open, a temporary copy when only half of one is there). See [FORMATS.md](FORMATS.md#google-antigravity)
for the layout.

Provider modules acquire conversations from each service, normalize them to
the models in `reclaim/core/model.py`, and the engine saves each chat with
`manifest.save_chat`: `reclaim/core/writer.py` writes the folder (Markdown,
`chat.json`, media), then `raw.json`, then the sync record. All files are
written atomically (`core/fsutil.py`). Sync records classify chats as new,
changed, restored, or unchanged; they are saved after every chat and rebuilt from the
`chat.json` files when missing or damaged. `reclaim/core/lifecycle.py` plans
and applies moves between active folders, `_Archived/`, and `_Deleted/` with
completeness checks, absence confirmation, a mass-change brake, and
`.reclaim_events.jsonl` logging; `reclaim/core/tidy.py` retires safe duplicate
folders, by hand (`reclaim tidy`) or, with the `retire_older_copies` setting
on, after an update of every chat (`engine._replace_older_copies`). A run
reports what it filed away and replaced as `moved` and `replaced` events.
`reclaim/core/manifest.py` also records each run.

`reclaim/core/autostart.py` manages per-user login autostart entries and
desktop completion notifications. Progress is reported only as events (`core/events.py`, which lists the
kinds): the engine, the providers, the login helpers and the sync records
emit a `ProgressEvent` and never print. The controller decides where a run's
events go and sets that as the thread's route, so code deep in a provider
needs no extra parameter. `core/render.py` renders them once per front end:
`TerminalRenderer` for commands (a line per chat and tracebacks only with
`--log`), `LogRenderer` for the log file (outcomes, warnings, and errors with
their tracebacks), and the window's `_event`. The log and the window's
Details share one wording, `render.describe`. Anything else printed during a
run, such as a library warning, still reaches the log. The Flet GUI receives
events from a worker thread through an asyncio queue, then updates controls
on its own event loop. Playwright objects belong to the worker thread that
launched the browser, so the window never calls them directly: its *Bring
browser forward* button only sets a flag (`browser.bring_browser_forward`),
which the shared login waits (`wait_for_login`, `interactive_login`) act on
from the worker thread within a fraction of a second. ChatGPT, Claude and
DeepSeek can hold a saved login the service has already ended, so their check
(`browser.LoginProbe`) also sends one small request with it: a refusal means a
new login is needed. Kimi tests its token the same way, and Google's pages show
their sign-in themselves. In a run of several providers, those that need a login
are run again after the others (`service._run_providers`), so nothing waits
behind a login. Each run starts and ends with one browser tab
(`browser.launch`, `browser.close`), because Chrome reopens the tabs of its last
session. Status is read from local manifests, chat files, and `.reclaim_checks.json`
(recorded when a provider check or update succeeds without modifying the database)
on another worker thread. Startup checks for a newer GitHub release non-blockingly
(`core/releases.py`), and never guesses whether a remote chat changed; dry run or
update must contact the provider to know that.

`core/capture.py` turns a provider's real responses into a file that can be
shared and kept as a test fixture: each letter and digit of the chats is
replaced, while the structure, field names, numbers, dates and the words the
parsers look for stay. Those words come from the provider code itself (its
string constants, read from the loaded modules). Equal strings get equal
replacements, so ids and citation markers still match up. `retry.recording()`
records non-auth responses during `engine.capture` (invoked via
`ArchiveController.capture` from `reclaim capture` and *Capture a chat* in
Diagnostics).

Settings, database, and browser profile paths share one writable root. A Git
checkout keeps its original root. Installed or frozen applications use the
operating system's user data directory. `.reclaim.json` uses a versioned
schema (`SETTINGS_VERSION = 2`) with automatic migration for older keys.
`RECLAIM_HOME`, `RECLAIM_KIMI_URL`, `RECLAIM_CHROME_PATH`,
`RECLAIM_LOGIN_TIMEOUT`, and `RECLAIM_LOCAL_AGENTS_SUBDIR` act as environment
overrides over `.reclaim.json`; the `archive` and `profile` keys can choose
other paths, and `local_agents_subdir` routes local coding agents through
`database.provider_dir` / `database.iter_provider_dirs` while keeping the lock
and marker at the database root.
The profile contains browser sessions and is never part of a release asset.

The desktop package is made with `flet pack` and PyInstaller. The native
provider imports in `core/service.py` are explicit so PyInstaller can include
them. Chrome or Chromium comes from the user's system, or from Playwright's
browser folder; it is not bundled in the desktop download.
`browser.find_chrome` looks for the system browser and
`browser.find_playwright_chromium` for Playwright's cached one; `reclaim
doctor` and the setup wizard report whichever a run would use, and
`browser.launch` starts it. A packaged app's Playwright looks for Chromium
only inside the app (it sets `PLAYWRIGHT_BROWSERS_PATH=0` when frozen), so
`launch` passes the cached one's path itself. Without either,
`core/chromium.py` runs Playwright's own installer through the bundled driver
(**Download Chromium** in the window, `reclaim install-browser` on the command
line): it fetches the build matching the bundled Playwright for this system
and processor into the user's Playwright folder, and never removes other
browsers there.
Flet's `flet test` uses a different Flutter host, so a separate packaged-app
smoke test is part of release verification.

The CLI additionally supports offline Google AI Studio folder parsing,
ChatGPT and Kept imports, and HAEVN Markdown export. These modes use the
same writer and database format without launching a browser.

## Following chats at the provider

An update mirrors what happened in the chat app since the last run, and the
database stays a backup: a chat archived or deleted at the provider moves to
`_Archived/` or `_Deleted/` (with its last active path, so it can be moved
back), where the user decides whether to keep it ([output](OUTPUT.md)).
Updates follow a *check, review, merge* flow: *Check* builds a plan without
writing, *Review* shows it, and *Merge* downloads and moves only what was
approved. A provider that reads local files never files a chat saved from
another computer (above).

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
   id).
4. **Mass-change brake.** If a run would move more than 10% of a provider's
   saved chats, or more than 20 (whichever is smaller; only once it has at
   least five), it moves nothing until the user confirms in the review
   (`lifecycle.BRAKE_SHARE`, `BRAKE_MAX`). The same holds when a web service
   lists none of the two or more chats saved from it, which is what signing in
   with another account looks like.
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

All six providers are implemented with synthetic tests; verify each live with
`reclaim doctor --live` before releasing.
