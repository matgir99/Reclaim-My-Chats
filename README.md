# Reclaim My Chats

Reclaim My Chats saves conversations from ChatGPT, Claude, Google Gemini,
Google AI Studio, DeepSeek, Kimi, and the coding agents Google Antigravity,
Claude Code and Codex as local Markdown, JSON, and downloaded media. It has a desktop synchronization manager and a full command line
interface (CLI). Your chats are saved in a local database: a folder on your
computer, or one you choose.

## Download the desktop application

Download the package for your operating system from [GitHub
Releases](https://github.com/matgir99/Reclaim-My-Chats/releases). Desktop
downloads begin with `v3.3.0`; the earlier `v3.2.0` release has no executable
assets. The application contains Python and Flet, so you do not need to
install either to run the download.

| System | Release asset | How to start |
|:--|:--|:--|
| Linux (AppImage) | `Reclaim-My-Chats-*-linux-x86_64.AppImage` | Mark executable (`chmod +x`) and open or run it |
| Linux (Debian/Ubuntu/Mint) | `Reclaim-My-Chats-*-linux-x86_64.deb` | Install with `sudo apt install ./Reclaim-My-Chats-*-linux-x86_64.deb` |
| Linux (portable tarball) | `Reclaim-My-Chats-*-linux-x86_64.tar.gz` | Extract it and run `ReclaimMyChats/ReclaimMyChats` |
| Windows (installer) | `Reclaim-My-Chats-*-windows-x86_64-setup.exe` | Run the per-user installer (no admin rights required), then open the app from the Start menu |
| Windows (portable zip) | `Reclaim-My-Chats-*-windows-x86_64.zip` | Extract it and open `ReclaimMyChats/ReclaimMyChats.exe` |
| macOS (Apple Silicon & Intel) | `Reclaim-My-Chats-*-macos-{arm64,x86_64}.dmg` (or `.zip`) | Open the `.dmg` and drag `ReclaimMyChats.app` to Applications |

The web providers need Chrome or Chromium. Without one, the window offers
**Download Chromium**: it downloads the Chromium build this version is made
for, for your system and processor (about 200 MB, kept in the Playwright
browser folder, `~/.cache/ms-playwright` on Linux), and uses it from then on.
You can instead install Chrome, or enter another browser's location in
**Settings**. On Linux, a Chrome or Chromium installed as a Flatpak cannot be
used, because its sandbox cannot open the login data folder. Google
Antigravity needs no browser. The first update of each provider may show a
browser window for you to log in. Reclaim My Chats keeps that session in a local Playwright
profile and uses it for subsequent updates. The desktop download does not
contain a browser or account credentials. Unsigned Windows and macOS builds
may show their usual security prompts.

The main window uses a left sidebar with four views — **Sync**, **Database**,
**Settings**, and **Help & Diagnostics** — plus a guided **First-run setup**
screen shown only before initial configuration (which offers to reuse a
database already on this computer, such as a source checkout's or one in a
synced folder, with its login data folder so a second install need not log in
again; `reclaim doctor` lists them too). On **Sync**, cloud services and local
coding agents are grouped with direct on/off toggles, honest status pills, a
per-row **Sync** button, a **⋯** menu (**Preview changes**, **Sign in / test
connection** or **Check local folder**, **Open saved folder**, **Re-download
all chats…**), and top-bar **Sync all** / **Preview changes** / **Stop**
actions. **Database** combines the overview, **Archived & deleted** manager
(restore or delete permanently), **Duplicate copies**, and **Backup data
compression**. **Settings** configures storage folders, per-state
archived/deleted sync behavior, browser setup, startup checks, login launch,
and theme. **Help & Diagnostics** runs offline health checks, live connection
tests, logs, and sanitized bug-report captures. **Re-download all chats…**
fetches every conversation again and updates its saved copy in the database.
**Preview changes** contacts the providers to list planned changes without
writing to the database.

See [GUI usage and testing](docs/GUI.md) for settings, profile migration,
and development commands.

## Install and use the CLI

The CLI requires Python 3.12 or newer and a Chrome or Chromium browser.
It is not published on PyPI. Download `reclaimmychats-VERSION-py3-none-any.whl`
from the [latest release](https://github.com/matgir99/Reclaim-My-Chats/releases/latest)
and install it with `pipx`, replacing `VERSION` with the number in the file name:

```bash
pipx install ./reclaimmychats-VERSION-py3-none-any.whl
reclaim --version
reclaim status
```

Or clone the repository and install from source:

```bash
git clone https://github.com/matgir99/Reclaim-My-Chats.git
cd Reclaim-My-Chats
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
reclaim --version
reclaim status
```

On Windows, create the environment with `py -m venv .venv` and activate it
with `.venv\Scripts\Activate.ps1`. If you want to launch the GUI from Python,
install the optional dependency: `python -m pip install -e '.[gui]'`, then run
`reclaim gui` or `reclaim-gui`.

Common commands:

```bash
reclaim chatgpt                       # update new and changed chats
reclaim claude --dry-run              # preview after contacting Claude
reclaim googlegemini --rebuild        # fetch every Gemini chat again
reclaim googleaistudio "latex"       # one title match
reclaim deepseek --list               # list titles without saving
reclaim kimi --url CHAT_URL           # one exact chat
reclaim antigravity                   # Antigravity conversations on this computer
reclaim claudecode                    # Claude Code sessions on this computer
reclaim codex                         # Codex threads on this computer
reclaim all                           # update enabled providers in one browser session
reclaim status                        # inspect the local database offline
```

The other modes remain available:

```bash
reclaim parse googleaistudio --from-folder DIRECTORY
reclaim import chatgpt EXPORT.zip       # official export: ZIP, folder or conversations.json
reclaim import kept VAULT --providers kimi,claude
reclaim import scrapemychats EXPORT_DIRECTORY
reclaim export haevn-md . chats.zip
reclaim init [FOLDER]                 # create a database (default: the configured folder)
reclaim unlock                        # remove a lock left by a run that has ended
reclaim doctor                        # check settings, database, locks, browser, login data
reclaim doctor --live                 # also log in to each provider and list its chats
reclaim install-browser               # download Chromium when no Chrome is installed
reclaim capture PROVIDER URL [-o FILE]  # record sanitized responses for one chat
reclaim tidy [--apply] [-o DIR]       # preview or retire duplicate chat folders
reclaim tidy --compress-raw [--apply] # preview or compress every raw.json (raw.json.gz)
```

Run `reclaim <provider> --help` for `--skip`, `--limit`, `--log`, `--no-raw`,
`--only-id`, and `-o/--output-dir`. Single provider commands run even if that
provider is disabled in settings; `reclaim all` uses the configured provider
list.

### Which chats are saved

The six web services are read from your account: an update saves every chat
in it, whichever computer, phone or app you used. The coding agents Google
Antigravity, Claude Code and Codex keep their conversations only on the
computer where they ran, so Reclaim My Chats saves the ones on the computer it
runs on. To save those of several computers, run it on each of them with the
same database (for example a synced folder). Each conversation records the
computer it was read from, so a run on one computer never files another
computer's conversations as deleted. You can also set `"local_agents_subdir"`
(e.g. `"Work computer"`) in `.reclaim.json` or **Settings** so each computer's
local coding-agent chats live under its own subfolder while cloud provider
folders remain shared at the root; see [docs/OUTPUT.md](docs/OUTPUT.md#multi-computer-synced-folders-mega-syncthing-cloud-drives).

Not saved yet: Codex tasks run in the cloud (chatgpt.com/codex) and Claude
Code sessions on the web (claude.ai/code), which those services keep in your
account rather than on a computer. The Claude and ChatGPT providers save your
claude.ai and chatgpt.com chats.

### Claude Code and Codex

Claude Code (in the terminal, the IDE extensions and the desktop app) keeps
each session in `~/.claude/projects`; Codex (its IDE extension, command line
and desktop app) keeps each thread in `~/.codex`. Reclaim My Chats reads them
from there, like Antigravity's: no browser and no login, and nothing in those
folders is changed. Their overflow menus (`⋯`) offer **Check local folder**
instead of **Sign in / test connection**, and when the settings name no
providers, each is included only if
its folder exists. Claude Code's own `CLAUDE_CONFIG_DIR` and Codex's
`CODEX_HOME` are followed; `RECLAIM_CLAUDE_CODE_DIR` and `RECLAIM_CODEX_DIR`
name other folders.

Each session is saved with your messages (including pasted images), the
agent's replies, and one line for each action it took (*Ran `git status`*,
*Edited `main.py` (+3 −1)*, *(failed)* when it failed); its thinking is left
out. The folder a session ran in becomes its project folder, and a session's
subagents are saved too, each opening with the task it was given. Claude Code
removes sessions older than 30 days by default, so saving them keeps them; a
session that disappears is not treated as deleted. A Codex thread archived in
Codex moves to `_Archived/`. To list Claude Code's sessions quickly, the app
keeps each session file's title, folder and last change in a cache on this
computer (`~/.cache/ReclaimMyChats` on Linux, `~/Library/Caches/ReclaimMyChats`
on macOS, `%LOCALAPPDATA%\ReclaimMyChats\Cache` on Windows; set
`RECLAIM_CACHE_DIR` for another folder), readable only by you and never
holding chat text; it reads a file again only when the file has changed, and
the folder can be deleted at any time.

### Google Antigravity

Antigravity (the desktop app, its Visual Studio Code extension, and its `agy`
command line) keeps its conversations on your computer, in
`~/.gemini/antigravity` (`%USERPROFILE%\.gemini\antigravity` on Windows).
Reclaim My Chats reads them from there: no browser and no login, and nothing
in that folder is changed. Its row in the window has **Check** instead of
**Log in**; the check counts the conversations it finds. When the settings
name no providers, Antigravity is included only if that folder exists, so
computers without it are not affected. Set `RECLAIM_ANTIGRAVITY_DIR` if
Antigravity keeps them somewhere else.

Each conversation is saved with your messages and the agent's replies, one
line for each action the agent took as Antigravity shows it (for example
*Ran check git status* or *Edited `main.py` (+3 −1)*), the plans it put up
for approval, its questions with your answers, and the files it wrote as
artifacts (plans, reports). The agent's thinking is left out, as for the other
providers. Antigravity projects become project folders, and the source line
says which client the conversation came from. A conversation started by
another one (a subagent) is saved too, titled as Antigravity shows it, with
the instructions it received and the report it sent back. When a conversation
disappears from Antigravity's folder (deleted in Antigravity, or by
`agy conversations clean`), its saved copy moves to `_Deleted/`; only a run on
the computer it was read from does that. Conversations
that early versions of the desktop app saved as encrypted `.pb` files cannot
be read; a run reports how many there are.

See the [provider compatibility review](docs/UPSTREAM_REVIEW.md) for current
format support, upstream sources, and limits on older or very long histories, and
the [roadmap](docs/ROADMAP.md) for completed phases and remaining optional work.

## Database and settings

The **database** is the folder where Reclaim My Chats saves every chat it
downloads. **Archived** and **deleted** refer only to states at the provider:
when a provider archives or confirms deletion of a chat, Reclaim My Chats moves
its saved folder into `_Archived/` or `_Deleted/` inside that provider's folder
rather than deleting user files (recording moves in `.reclaim_events.jsonl` and
halting large batches behind a confirmation brake). Use **Archived & deleted** in
the window to inspect, restore, or explicitly remove them.

Each provider writes to `<database>/<Provider>/<chat>/`. A chat folder contains
readable Markdown, `chat.json`, optional `raw.json` (or `raw.json.gz`), and downloaded media.
ChatGPT Projects become subfolders. A run manifest and sync record in each
provider folder support incremental updates and the offline status view.
See [the output contract](docs/OUTPUT.md) for details.

The app protects the database:

- A file named `.reclaim-database.json` marks the database folder. If the
  folder is missing, for example on a drive that is not connected, the app
  stops and says so instead of starting a new, empty database. Only the
  default location is created on first use. Create a database elsewhere
  with **Create database here** in the window or `reclaim init FOLDER`.
  Databases made by earlier versions are recognised and marked
  automatically.
- One run at a time: a lock file in the database and in the login data
  folder names the computer and process using them. A lock left by a crash
  on the same computer is cleared automatically; remove one left by another
  computer with **Remove lock** in the window or `reclaim unlock`. A database
  shared through a sync service (Syncthing, Dropbox, OneDrive and the like)
  sees another computer's lock only once the service has copied it, so two
  computers that start an update within that delay can both run; each chat's
  own folder, the mass-change brake and the rule that only the computer a
  local chat was read on files it as deleted keep the damage small, but let
  one computer update at a time.
- Progress is saved after every chat and every file is written atomically,
  so closing the window or a crash mid-run loses nothing already saved.
- An invalid settings file stops the app with an explanation instead of
  silently using the defaults. **Reset settings** in the window moves the
  file aside.
- Each run is logged to `logs/reclaim.log` in the data folder. In the window,
  **Open log folder** shows it.

When something does not work, **Diagnostics** in the window (or
`reclaim doctor`) checks the settings, the database, locks, the browser and
the login data folder, and says what to do about each problem. *Run live
check* (`reclaim doctor --live`) also logs in to each enabled provider and
lists its chats without saving anything. *Copy diagnostics* copies the
results for a bug report: they contain folder paths, never chat content.
When a provider fails on a conversation, *Capture a chat* in Diagnostics (or
`reclaim capture PROVIDER URL [-o FILE]`) records that chat's API
responses with the chat's text replaced while keeping the structure, field
names, numbers, dates and parser words; it saves the capture even if the
fetch fails. Only direct API/RPC responses are recorded (not Google AI
Studio's page-interception or DOM fallbacks), and login/token requests stay
outside the recorder. Open and read the saved file before sharing it.

The GUI and CLI use the same `.reclaim.json` settings. For a source checkout,
the default database is `<checkout>/chats` and the default browser profile is
`<checkout>/.playwright-profile`. Installed Python packages and standalone
desktop downloads use an operating system data folder instead:

| System | Default data folder |
|:--|:--|
| Linux | `$XDG_DATA_HOME/ReclaimMyChats` or `~/.local/share/ReclaimMyChats` |
| macOS | `~/Library/Application Support/ReclaimMyChats` |
| Windows | `%LOCALAPPDATA%\ReclaimMyChats` |

The database is `chats/` and the browser profile is `.playwright-profile/`
inside that data folder by default. Set `RECLAIM_HOME` to use an existing
checkout or another data folder. In the GUI, **Settings** configures enabled providers, the database folder, an
optional login data folder (for reusing login sessions from a checkout without
copying cookies), an optional per-computer subfolder for local coding agents
(`local_agents_subdir`), the Kimi region (`international` or `mainland`), an
optional Chromium-based browser path (Chrome, Microsoft Edge, Brave, Vivaldi,
Chromium, or Playwright Chromium are auto-detected), the manual login wait (five
minutes by default),
what Sync does when a chat is archived or deleted in a source app
(`archived_action` and `deleted_action`: `move` by default, `keep`, or `delete`),
whether to check for new chats quietly on startup (on by default), whether to start
the app at system login, and the theme (`system`, `light`, or `dark`).
In **Database → Storage & cleanup**, Reclaim compresses each chat's `raw.json`
as `raw.json.gz` by default (`compress_raw`, on by default; the same content in
about a sixth of the space, with a button to compress existing files as
`reclaim tidy --compress-raw --apply` does) and replaces older duplicate folders
automatically during full updates (`retire_older_copies`, on by default; an
older copy is removed only when everything it says is in the current copy). When
the settings list providers and another one becomes available (found on the
computer, or added by an update), the window offers to add it once: the answer
is kept in `offered_providers`. Desktop notifications are sent when merges
complete unless `RECLAIM_NO_NOTIFY=1` is set. Environment variables
(`RECLAIM_KIMI_URL`, `RECLAIM_CHROME_PATH`, `RECLAIM_LOGIN_TIMEOUT`,
`RECLAIM_LOCAL_AGENTS_SUBDIR`)
remain available as overrides, and `RECLAIM_ANTIGRAVITY_DIR` names
Antigravity's folder. Do not open two Reclaim processes with the same
profile simultaneously.

For manual configuration (settings version 2; the `archive` key names the
database folder for compatibility):

```json
{
  "version": 2,
  "providers": ["chatgpt", "claude"],
  "archive": "/path/to/chats",
  "local_agents_subdir": "Work computer",
  "profile": "/path/to/existing/.playwright-profile",
  "kimi_region": "international",
  "chrome_path": "/usr/bin/google-chrome",
  "login_timeout": 300,
  "archived_action": "move",
  "deleted_action": "move",
  "theme": "system",
  "check_on_startup": true,
  "start_at_login": false,
  "retire_older_copies": true,
  "compress_raw": true
}
```

Relative paths are resolved from the data folder. `"archive": "."` puts
provider directories directly in that folder. `.reclaim.json`, the database,
and the profile are ignored by Git when they live in a checkout. The profile
holds live login sessions; treat it like a browser profile. No account
passwords are stored in the settings file.

## Develop Reclaim My Chats

`develop` is the integration branch. `main` contains released code and remains
the default branch. All changes reach `main` through a tested pull request from this repository's
`develop` branch. Contributor and Dependabot PRs must target `develop` first;
retarget any Dependabot security PRs opened against `main` to `develop`. Merging triggers the release workflow: it builds and verifies
the Python and desktop packages, then creates the version tag and publishes
the GitHub Release. The first GUI release is `v3.3.0`; ordinary later merges
increment the patch number. No version edit or special commit message is
needed. See [releasing](docs/RELEASING.md) and the short
[maintainer guide](docs/MAINTAINING.md).

Report reproducible bugs through [Issues](https://github.com/matgir99/Reclaim-My-Chats/issues/new/choose)
and ask usage questions in [Discussions](https://github.com/matgir99/Reclaim-My-Chats/discussions).
Exclude real conversations, credentials, and browser profiles from reports.
Use [private reporting](SECURITY.md) for security problems. This is a hobby
project with no guaranteed response time.

```bash
uv sync --extra gui-test      # the versions pinned in uv.lock, plus build, ruff, pyright
# or: python -m pip install -e '.[gui-test]' build ruff pyright   (newest versions)
python -m unittest discover -s tests -q
python -m playwright install --only-shell chromium
python -m unittest discover -s tests -p browser_protocols.py
ruff check reclaim tests scripts flet_integration
pyright reclaim tests scripts flet_integration
python -m build
flet test linux flet_integration --tests-dir tests --yes
python scripts/pack_desktop.py --version 0.0.0
```

`uv.lock` pins every dependency that CI and the release builds install.
After changing dependencies in `pyproject.toml`, run `uv lock` and commit
both files; Dependabot keeps the lock up to date monthly.

The Flet device tests require the Flutter Linux build prerequisites listed in
[Flet's Linux guide](https://flet.dev/docs/publish/linux/). `flet pack` uses
PyInstaller and does not need that Flutter toolchain. A packaged executable
must also be launched outside the development environment as a separate
smoke test.

The nine provider modules (six web services read through the browser, and
Antigravity, Claude Code and Codex read from files on this computer) share manifest and writer code in
`reclaim/core`. The CLI and Flet GUI use the same `ArchiveController`; the GUI
runs its blocking provider work in a worker thread. See [architecture](docs/ARCHITECTURE.md).

## License

MIT. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).
