# The window

Reclaim My Chats uses a left-sidebar desktop shell with four focused views
(**Sync**, **Database**, **Settings**, and **Help & Diagnostics**) plus a guided
**Onboarding** screen shown only on a fresh, unconfigured installation.

## Views and workflows

Two parts of the shell stay in place on every view, because a run goes on
while you look at another one:

- **Live activity footer:** Stays a compact single line when idle, expands with a
  progress bar and **Stop** while running (on Sync, **Stop** is beside the other
  buttons at the top; restoring, deleting and compressing on Database cannot be
  stopped), and toggles the run log on demand.
- **Sign-in prompt:** Shown at the top while a cloud service waits for a login,
  with **Bring browser forward**.

### Sync (Home)
- **Grouped sources:** Cloud services (ChatGPT, Claude, Google Gemini, Google AI
  Studio, DeepSeek, Kimi) and local coding agents (Google Antigravity, Claude
  Code, Codex) sit in separate aligned sections.
- **Direct activation:** Each source has an active switch right on the Sync view
  that persists immediately to `.reclaim.json` — there is no separate provider
  list inside Settings. Local agents whose folder is absent show *Not detected*
  and default off. A *Hide inactive* toggle declutters sources you do not use.
- **One-click sync:** **Sync all** syncs all active sources; each row also has a
  direct **Sync** button (usable even when the source is switched off for a
  one-off run). The browser opens for a sign-in when one is needed, also when
  the service has ended a saved login. A source marked *Needs login* has
  **Sign in** in place of **Sync**. A failed source shows the reason on its row;
  hover over it for the full message.
- **Logins come last:** When several sources run, those that need a login wait
  until the others are done. Then the app waits for each login (five minutes by
  default) and goes on by itself once you are logged in. **Stop** ends the wait.
- **Preview & safety review:** **Preview changes** scans without writing and
  opens **Changes found** (*Apply selected* / *Apply all*) when updates exist, or
  marks rows *Synced* when nothing changed. If a normal **Sync** trips the
  mass-change safety brake, the window automatically opens **Review held moves**
  so you can approve or keep folders in place.
- **Per-source overflow menu (`⋯`):** *Preview changes*, *Sign in / test
  connection* (or *Check local folder*), *Open saved folder*, *Re-download all
  chats…*, and (on Kimi) switching between International (`kimi.ai`) and Mainland
  China (`kimi.com`).

### Database
- **Overview card:** Total active, archived, and deleted chat counts, disk size,
  folder path, **Open folder**, and **Change folder**.
- **Archived & deleted:** Filter by state (*All* / *Archived* / *Deleted*) and
  source, select all or individual chats, open folders, **Restore**, or **Delete
  permanently** (after confirmation).
- **Storage & cleanup:** Unifies **Duplicate copies** (live scan, preview, and
  **Clean up duplicates** for leftover duplicate folders; updated chats are
  overwritten in place and redundant duplicates clean up automatically) with
  **Backup data compression** (compresses provider `raw.json` files to
  `raw.json.gz` by default while keeping Markdown and attachments untouched,
  plus a **Compress existing files** action).

### Settings
- **Storage:** Choose the database folder, optionally set **Local coding agents
  subfolder** (`local_agents_subdir`) to keep local coding-agent chats in a
  per-computer subfolder inside a shared database, or click **Find existing
  database on this computer** (`core/discover.py`) to reuse an existing database,
  saved logins, and local-agent subfolder with one click.
- **Archived & deleted chats:** Choose separately what **Sync** does when a
  source app archives or deletes a chat — move it to `_Archived` / `_Deleted`
  (default), keep the backup in the active folder, or delete the local copy too.
- **Browser & sign-in:** Shows detected Chrome, Microsoft Edge, Brave, Vivaldi,
  Chromium, or Playwright Chromium, offers
  **Download Chromium** when missing, custom browser path, sign-in wait timeout,
  and a collapsible **Advanced: Browser session folder** setting.
- **Behavior & appearance:** Start at system login, check quietly on startup
  (on by default; updates new-chat badges on Sync without interrupting with a
  modal, then waits for a needed login with the browser in the background, and
  names the sources it could not check), and **System / Light / Dark**
  theme switcher.

### Help & Diagnostics
- **System health** (`reclaim doctor` checks), **Test active connections**
  (`reclaim doctor --live`), **Copy report**, **Open logs**, and a collapsed
  **Advanced: Capture sanitized chat for a bug report** section (`reclaim
  capture`).

### First-run Onboarding
Shown automatically when neither `.reclaim.json` nor an initialized database
exists yet: discovers any existing database on this computer, confirms browser
availability, lets you toggle sources, and finishes directly into the main shell
(optionally starting the first sync).

## Code

The window lives in `reclaim/gui/`:

- `window.py`: sidebar shell with the sign-in prompt and activity footer around
  the views, navigation, startup/error notices, lock & database creation dialogs.
- `sync_view.py`: Sync home view and source cards.
- `database_view.py`: Database overview, Archived & deleted, Storage & cleanup.
- `settings_view.py`: Settings cards and existing-database discovery.
- `diagnostics_view.py`: Help & Diagnostics and sanitized chat capture.
- `onboarding.py`: First-run onboarding screen.
- `runs.py`: Worker-thread execution, live activity strip, login banner, review
  and re-download confirmation dialogs.
- `icons.py`: Embedded 3x Retina PNG brand icons for the app and all nine
  providers (from MIT-licensed `lobehub/lobe-icons`).
- `theme.py`: Material 3 indigo/teal/amber theme, semantic status pills, cards,
  collapsible sections, and folder opening.
- `text.py`: Plain-English copy, display order, relative times, and review
  grouping (no Flet dependency).

Every control tested or looked up carries a `key`.

## Check a layout change

Unit tests check the window's controls, not how they are drawn: a control Flutter
cannot lay out becomes a grey box that only a picture shows. Look at every layout
change before merging it, without opening a window:

```bash
uv run --no-sync --with flet-web==1.1.3 python scripts/window_screenshots.py \
    --home /tmp/reclaim-shots/home --out /tmp/reclaim-shots
```

Two known traps: a text that fills the remaining width cannot sit in a row that
wraps, and `ft.ExpansionTile` fails in the Linux device tests (use
`theme.collapsible_section`). How to run the window from source, and the other
checks, are in [MAINTAINING.md](MAINTAINING.md).

## Flet

Flet is pinned to `1.1.3` in both `pyproject.toml` and
`flet_integration/pyproject.toml` (`tests/test_flet_pins.py` verifies they match).
Minor and major versions are upgraded by hand, in one PR that moves every pin.
