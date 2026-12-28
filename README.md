# Reclaim My Chats

Reclaim My Chats saves your conversations from ChatGPT, Claude, Google Gemini,
Google AI Studio, DeepSeek and Kimi, and from the coding agents Google
Antigravity, Claude Code and Codex, as Markdown, JSON and media files. It has a
desktop window and a command line. Your chats go into a local **database**: a
folder on your computer, or one you choose.

## Download the desktop app

Download the file for your system from [GitHub
Releases](https://github.com/matgir99/Reclaim-My-Chats/releases). Python is
included.

| System | File | How to start |
|:--|:--|:--|
| Linux (AppImage) | `Reclaim-My-Chats-*-linux-x86_64.AppImage` | Mark it executable (`chmod +x`) and open it |
| Linux (Debian, Ubuntu, Mint) | `Reclaim-My-Chats-*-linux-x86_64.deb` | `sudo apt install ./Reclaim-My-Chats-*-linux-x86_64.deb` |
| Linux (portable) | `Reclaim-My-Chats-*-linux-x86_64.tar.gz` | Extract it and run `ReclaimMyChats/ReclaimMyChats` |
| Windows (installer) | `Reclaim-My-Chats-*-windows-x86_64-setup.exe` | Run it (no admin rights needed), then open the app from the Start menu |
| Windows (portable) | `Reclaim-My-Chats-*-windows-x86_64.zip` | Extract it and open `ReclaimMyChats/ReclaimMyChats.exe` |
| macOS (Apple Silicon and Intel) | `Reclaim-My-Chats-*-macos-{arm64,x86_64}.dmg` (or `.zip`) | Open it and drag `ReclaimMyChats.app` to Applications |

The Windows and macOS builds are unsigned, so the system may warn about an unknown
publisher.

The web services need Chrome, Edge, Brave, Vivaldi or Chromium. Without one, the
window offers **Download Chromium** (about 200 MB, kept in Playwright's browser
folder). On Linux, a browser installed as a Flatpak cannot be used, because its
sandbox cannot open the login data folder. The coding agents need no browser.

## Use the window

- **First start:** choose your sources. If there is already a database on this
  computer, the app offers to use it, with its logins.
- **Sync** lists your sources. **Sync all** saves new and changed chats, and
  **Preview changes** shows them first without saving anything.
- **Logins:** when a service needs one, the app asks after the other sources are
  done, waits up to five minutes, and goes on by itself once you are logged in.
  The login stays in a local browser profile; the app never sees your password.
- **Database** shows what is saved, the archived and deleted chats, and duplicate
  copies.
- **Help & Diagnostics** finds problems.

[The window guide](docs/GUI.md) describes every screen.

## What is saved

**Web services.** A sync saves every chat in your account, whichever computer or
phone you used. Not saved yet: Codex cloud tasks (chatgpt.com/codex) and Claude
Code on the web (claude.ai/code). [Known limits per service](docs/UPSTREAM_REVIEW.md#not-verified-or-not-saved).

**Coding agents.** Antigravity, Claude Code and Codex keep their conversations only
on the computer where they ran, so the app saves the ones on the computer it runs
on. It needs no login and never changes their folders. It saves your messages with
their images, the agent's replies, and one line for each action, such as *Edited
`main.py` (+3 −1)*. Its thinking is left out. Subagents are saved as their own chats.

| Agent | Reads from | Another folder |
|:--|:--|:--|
| Google Antigravity | `~/.gemini/antigravity` | `RECLAIM_ANTIGRAVITY_DIR` |
| Claude Code | `~/.claude/projects` | `CLAUDE_CONFIG_DIR` or `RECLAIM_CLAUDE_CODE_DIR` |
| Codex | `~/.codex` | `CODEX_HOME` or `RECLAIM_CODEX_DIR` |

Claude Code removes its own sessions after 30 days by default. Your saved copies
stay.

**Several computers** can share one database in a synced folder: see
[how to set it up](docs/OUTPUT.md#several-computers-and-synced-folders). Let only one
computer sync at a time.

## The database

Each chat gets its own folder, `<database>/<service>/<chat>/`, with readable
Markdown, `chat.json`, its images and files, and the service's compressed response.
ChatGPT projects become subfolders. [The database guide](docs/OUTPUT.md) describes
every file.

The app protects what it saved:

- **Nothing is deleted by default.** A chat archived or deleted at the service moves
  to `_Archived/` or `_Deleted/`, where you decide what to keep. If a sync would move
  unusually many chats, or the account lists none of the saved ones, it asks first.
- **A missing database is an error.** If the folder is not there, for example on a
  drive that is not connected, the app says so instead of starting an empty one.
- **One sync at a time.** A lock stops a second one. If another computer left a lock
  behind, use **Remove lock** or `reclaim unlock`.
- **An interruption loses nothing already saved.** Progress is saved after every
  chat.

## When something does not work

Open **Help & Diagnostics** (or run `reclaim doctor`). It checks the settings, the
database, the browser and the login data, and says how to fix each problem.

- **Test active connections** (`reclaim doctor --live`) also logs in to each service
  and lists its chats, saving nothing.
- **Open logs** shows what each run did. Logs hold chat titles, never their text.
- **Copy report** is for bug reports. It holds folder paths, never chats.
- **Capture sanitized chat for a bug report** (`reclaim capture`) saves a service's
  response with the chat's text replaced. Open and read the file before sharing it.

## Settings

The window's **Settings** and the command line share one file, `.reclaim.json`, in
the data folder:

| System | Data folder |
|:--|:--|
| Linux | `$XDG_DATA_HOME/ReclaimMyChats` or `~/.local/share/ReclaimMyChats` |
| macOS | `~/Library/Application Support/ReclaimMyChats` |
| Windows | `%LOCALAPPDATA%\ReclaimMyChats` |
| Source checkout | The checkout itself |

| Key | Default | Meaning |
|:--|:--|:--|
| `version` | `2` | Version of the settings format |
| `providers` | All web services, and the agents found here | Sources in **Sync all** and `reclaim all` |
| `archive` | `chats` | The database folder. `"."` puts the service folders in the data folder itself |
| `profile` | `.playwright-profile` | The login data folder. Keep it out of synced folders |
| `local_agents_subdir` | None | A subfolder for this computer's coding agents, such as `"Work computer"` |
| `archived_action`, `deleted_action` | `move` | What a sync does with a chat archived or deleted at the service: `move`, `keep` or `delete` (the saved copy) |
| `retire_older_copies` | `true` | Replace an older copy of a chat once everything in it is in the current one |
| `compress_raw` | `true` | Save responses as `raw.json.gz`, about a sixth of the size |
| `login_timeout` | `300` | Seconds to wait for each login (at least 30) |
| `chrome_path` | Found automatically | The browser to use |
| `kimi_region` | `international` | `international` (kimi.ai) or `mainland` (kimi.com) |
| `check_on_startup` | `true` | Look for new chats when the window opens |
| `start_at_login` | `false` | Open the app when you log in to the computer |
| `theme` | `system` | `system`, `light` or `dark` |

Relative paths start from the data folder. The app also keeps `offered_providers`
there: the sources it has already offered to add. An invalid file stops the app with
an explanation, and **Reset settings** moves it aside. The file holds no passwords;
the login data folder holds live logins, so protect it like a browser profile.

These environment variables override the settings:

| Variable | Overrides |
|:--|:--|
| `RECLAIM_HOME` | The data folder |
| `RECLAIM_LOCAL_AGENTS_SUBDIR`, `RECLAIM_CHROME_PATH`, `RECLAIM_LOGIN_TIMEOUT` | The setting of the same name |
| `RECLAIM_KIMI_URL` | Kimi's address |
| `RECLAIM_CACHE_DIR` | The folder for the list of Claude Code sessions |
| `RECLAIM_NO_NOTIFY=1` | Desktop notifications (Linux and macOS) |
| `RECLAIM_NO_UPDATE_CHECK=1` | The check for a newer release |

## Command line

The command line needs Python 3.12 or newer. Download
`reclaimmychats-VERSION-py3-none-any.whl` from the [latest
release](https://github.com/matgir99/Reclaim-My-Chats/releases/latest) (it is not on
PyPI), then:

```bash
pipx install ./reclaimmychats-VERSION-py3-none-any.whl
reclaim all                      # save new and changed chats from every source
reclaim all --dry-run            # show what would be saved
reclaim chatgpt                  # one source
reclaim googleaistudio "latex"   # chats with this in the title
reclaim kimi --url CHAT_URL      # one chat
reclaim status                   # what the database holds, offline
```

[The command guide](docs/CLI.md) lists every command, with the imports from official
ChatGPT exports, Kept and scrapemychats.

## Help and development

Report bugs under [Issues](https://github.com/matgir99/Reclaim-My-Chats/issues/new/choose)
and ask questions in
[Discussions](https://github.com/matgir99/Reclaim-My-Chats/discussions). Leave out
real conversations, logins and browser profiles. For security problems, use [private
reporting](SECURITY.md). This is a hobby project with no guaranteed response time.

To work on the code, start with [contributing](CONTRIBUTING.md), then
[maintaining](docs/MAINTAINING.md) (setup, checks, releases),
[architecture](docs/ARCHITECTURE.md) and the [roadmap](docs/ROADMAP.md).

## License

MIT. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).
