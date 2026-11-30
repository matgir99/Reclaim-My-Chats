# Desktop GUI

The Flet window manages database updates for all nine providers in a
provider table with per-row status chips, a short line per provider (*17 chats ·
updated today 15:15*; hovering shows the last download, last check and last
run), and **Log in** / **Review** buttons. Google
Antigravity's conversations, Claude Code's sessions and Codex's threads are
files on this computer, so their rows have **Check** instead of **Log in**: it
counts what the program keeps (the chip then says *Checked*), and their
updates never open the browser. Without a providers list in the settings,
such a row is on only when the program's folder exists; otherwise it reads
*Not found on this computer*. On startup
without settings or an initialized database, a **First-run setup** banner
guides folder selection, Chrome detection, provider selection, and logging in.
**Setup** first lists databases found elsewhere on this computer
(`core/discover.py`: the installed app's data folder, and the home folder four
levels deep, skipping hidden and tool folders, for up to two seconds), each
with its chat count and the login data folder its settings use; **Use this**
fills in both folders. On a first start, Diagnostics and `reclaim doctor`
list them as *Found database*.
When the settings list providers and another one is available (found on this
computer, or added by an update), a banner names it with **Add** and **Not
now**; either answer is remembered, so each provider is offered once, and a
provider left unticked in **Settings** or **Setup** counts as an answer.
When any provider waits for manual sign-in, a banner shows which provider needs
a login with a **Bring browser forward** button. Startup reads local files
only and checks for newer GitHub releases non-blockingly. It shows live remote
changes only after **Check for new chats**, **Review**, or an update contacts a
provider.

Use **Update selected** for checked providers or **Update all** for every
provider enabled in settings, and **Stop** to end an active run cleanly (during
a login wait, lifecycle reconciliation, or after the current chat finishes
saving). **Check for new chats** lists current provider chats and previews
changes without writing to the database. Startup checks configured in Settings
never block on a browser login: any provider needing authentication stays marked
**Needs login** next to its **Log in** button. **Download
everything again** asks for confirmation, then fetches all selected chats
again. The header shows the installed version and a banner when a newer GitHub
release is available. The progress bar and Details panel show the operation;
provider errors appear in the summary and details. Playwright work runs in a
worker thread, keeping the window responsive while login or downloads take time.

Problems that would make a run unsafe appear in a banner under the title,
and the update buttons stay disabled until they are solved:

- **Invalid settings file:** the banner explains what is wrong, with
  *Open settings folder* and *Reset settings* (which keeps the old file as
  `.reclaim.json.invalid-<time>`).
- **Database folder missing or unusable:** *Retry* (after connecting a
  drive or synced folder), *Choose folder*, and *Create database here*,
  which asks for confirmation first.
- **Another run in progress:** a dialog names the computer and process
  holding the lock. When that run cannot be running here, *Remove lock*
  clears it.

Warnings during a run, such as a `raw.json` that could not be written, are
counted in the summary and listed in Details. Completed updates also send a
desktop notification with the run summary. The summary and the notification say
what the update filed away (`_Archived`, `_Deleted`) or restored, and which older
copies it replaced; the titles are in Details and the log. **Open log folder**
shows the run log, which keeps the full output of every run, including errors.
**Tidy duplicates**
scans for multiple folders belonging to the same chat, previews them, and retires
safe duplicates while preserving copies that contain unique branch text
(`reclaim tidy [--apply]`). With **Replace older copies of a chat automatically
after an update** turned on in Settings, an update of every chat does the same
by itself, and **Tidy duplicates** then lists only the copies it kept because
they hold something the current copy lacks. Turning on **Compress each chat's
raw.json** in Settings saves new responses as `raw.json.gz` and offers to
compress the ones saved before (`reclaim tidy --compress-raw --apply`). **Archived & deleted** opens a review dialog for
chats in `_Archived` and `_Deleted` to open their folders, restore them to
active folders, or permanently delete them after confirmation. When **Check for new chats** finds downloads or lifecycle moves (`_Archived`,
`_Deleted`, or restores), the **Review updates** dialog shows any mass-change
brake warning and lets you merge all, merge a checked subset, or skip.

**Diagnostics** lists the state of this computer: version, settings,
database (location, chat count, write access, free space), the database and
login data locks, the browser (a system Chrome or Chromium, or the Chromium
in Playwright's browser cache), the login data folder (readable by other
users, or inside a synced folder such as Dropbox or Syncthing) and the log
file, each with advice when something is wrong. *Run live check* logs in to
each enabled provider and lists its chats, writing nothing; each provider's
row then shows "Live check: logged in · N chats listed" or the error. A
provider's own **Log in** button runs the same check for that provider alone
and adds its result to the list, keeping the results already there.
*Copy diagnostics* copies the results as text for a bug report. They contain
folder paths, which can include your user name, but never chat content.
`reclaim doctor [--live]` prints the same report. **Capture a chat** lets
you choose a provider (Antigravity, Claude Code and Codex are not offered:
they have no responses to record), enter a chat URL, and click *Capture* to record that
chat's sanitized API responses (saved even if fetching fails), then shows
the saved path with *Open folder*. Open and check the file before sharing it.
`reclaim capture PROVIDER URL [-o FILE]` runs the same capture from the CLI.

**Settings** writes the shared `.reclaim.json` (version 2, migrating older
settings automatically). It can choose enabled providers, a database folder, an
optional login data folder, the Kimi region (`international` vs `mainland`),
an optional Chrome or Chromium executable path, the login wait (120 seconds by default),
whether to check for updates at startup without waiting for logins, whether
to start the app when logging in to the computer, and whether an update replaces
older copies of a chat automatically (off by default; see **Tidy duplicates**).
Choosing an empty or new database folder creates the database there after a
confirmation; a folder with unrelated files is refused. The login data folder
field is useful when a standalone download should reuse a checkout's
`.playwright-profile`; point it at that folder. The field stores a path, not
account passwords. Only one run uses a profile at a time: a second run, from
the window or the command line, is refused and told which process holds it.
A newly installed desktop download otherwise creates its own profile in the
operating system data folder described in the README.

## Run from source

```bash
python -m pip install -e '.[gui]'
reclaim gui
# equivalent direct entry point:
reclaim-gui
```

`reclaim gui` reports how to install the extra if Flet is absent. On Linux,
the directory chooser uses `zenity`; the path can always be typed directly.
Chrome or Chromium must be available on the machine or in Playwright's
browser cache. The desktop package does not include Chromium: when an enabled
provider needs a browser and none is found, a banner under the title offers
**Download Chromium** (about 200 MB, the build this version's Playwright
drives) or **Choose a browser** (Settings). The download shows its progress
under **Progress**, can be stopped with **Stop**, and is written to the log.
A Chrome or Chromium installed as a Flatpak is named in the banner, since its
sandbox cannot open the login data folder.

## Code

The window is the package `reclaim/gui/`: `window.py` holds the layout, the
banners, the problems that stop runs and the button handlers, and hands the
rest to one module each: the provider table (`parts.py`), a run's progress,
result and review (`runs.py`), the Settings and Setup dialogs (`settings.py`),
Diagnostics (`diagnostics.py`), Tidy duplicates and Archived & deleted
(`database_dialogs.py`), and what the window says (`text.py`, no Flet). Every
control that code or a test looks up has a `key`, and tests find controls by
key (`by_key` in `tests/test_gui.py`), never by position, so adding a field
or a provider does not shift them.

## Test and package

To see a window change without opening the window on your desktop,
`scripts/window_screenshots.py` serves the real window as a local web page
(no browser tab opens) and photographs it with headless Chromium at 1200×900
and 800×720; use a throwaway home:

```bash
uv run --no-sync --with flet-web==1.1.3 python scripts/window_screenshots.py \
    --home /tmp/reclaim-shots/home --out /tmp/reclaim-shots
```

Unit tests check the window's controls, not its layout; a control Flutter
cannot lay out is drawn as a grey box, which only a picture shows (it hid
the *Download Chromium* banner until #70). Look at the pictures before
merging a window change.

```bash
python -m pip install -e '.[gui-test]' build ruff pyright
python -m unittest discover -s tests -q
ruff check reclaim tests scripts flet_integration
pyright reclaim tests scripts flet_integration
flet test linux flet_integration --tests-dir tests --yes
python scripts/pack_desktop.py --version 0.0.0
```

The Flet device tests run the real controls with a deterministic fake
controller. Linux device tests require Flutter, a display, and the packages
listed in [Flet's Linux build
requirements](https://flet.dev/docs/publish/linux/). Packaging CI installs the
slimmer `gui-pack` extra (excluding test libraries) and builds Linux `.tar.gz`,
`.AppImage`, and `.deb` packages on Ubuntu 22.04 (`glibc 2.35`), Windows
portable `.zip` and per-user `-setup.exe` installers, and macOS `.dmg` and
`.zip` bundles for Apple Silicon (`arm64`) and Intel (`x86_64`).
`scripts/smoke_desktop.py PACKAGE` extracts or installs and launches each
packaged application in an isolated directory, checks its GUI and Playwright
driver, and closes it. CI runs this on Linux, Windows, and macOS.
These startup checks need no provider accounts. A real authenticated dry run
and update still need manual testing with your own account.

Flet is pinned to 1.1.3 (do not go below 1.0.4, which fixed a Flutter JNI
dependency conflict that broke fresh integration-test builds). The device
tests' own project, `flet_integration/pyproject.toml`, pins the same version
(`tests/test_flet_pins.py` checks this), so upgrade Flet in both places in one
PR. Dependabot does not offer these upgrades reliably; the weekly upstream
watch reports each new minor or major Flet release instead (see
[UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md#weekly-check)). Check the window
after each minor upgrade: Flet 1.1 made the default theme's surfaces neutral
(white in light mode, near-black in dark mode) instead of tinted by the seed
colour. Screenshots of the main window, Settings, Diagnostics and Setup in both
modes showed no other change, so the window keeps Flet's new default.

On Linux, the `.deb` package installs a menu entry and icon automatically, and
the `.tar.gz` bundle ships a `.desktop` template alongside the icon (set `Exec=`
to the extracted `ReclaimMyChats` path if installing it manually).
