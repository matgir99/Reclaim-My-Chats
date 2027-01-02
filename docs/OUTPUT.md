# The database

The database is the folder holding every saved chat. Its default location is
`chats/` inside a checkout or the application's data folder. Set `archive` in
`.reclaim.json` (the key name is kept for compatibility) or use `-o` on a
provider command to choose another destination. Provider folders have these
names:

| Provider command | Folder |
|:--|:--|
| `googleaistudio` | `Google AI Studio` |
| `deepseek` | `Deepseek Chat` |
| `kimi` | `Kimi Chat` |
| `chatgpt` | `ChatGPT` |
| `claude` | `Claude` |
| `googlegemini` | `Google Gemini` |
| `antigravity` | `Google Antigravity` |
| `claudecode` | `Claude Code` |
| `codex` | `Codex` |

```text
chats/
├── .reclaim-database.json         marks the folder as a database
├── ChatGPT/
│   ├── .last_sync_chatgpt.json    sync records
│   ├── .reclaim_manifest.json     last run
│   ├── .reclaim_last_attempt.json last write-capable run attempt status
│   ├── .reclaim_events.jsonl      audit log of _Archived/_Deleted moves
│   ├── _Archived/                 archived at the provider (mirroring path)
│   ├── _Deleted/                  confirmed deleted at the provider
│   └── Example project/
│       ├── Example conversation/
│       │   ├── Example conversation.md
│       │   ├── chat.json
│       │   ├── raw.json
│       │   ├── image_1.png
│       │   └── notes.pdf
│       └── Example conversation (2)/   another chat with the same title
└── Claude/
    └── ...
```

## The database folder

`.reclaim-database.json` records the database format and when it was
created. The app uses it to tell a database from an empty or unrelated
folder. A missing database folder, for example on a drive that is not
connected, is reported instead of replaced by a new, empty one. Only the
default location is created automatically on first use; any other folder
is created with `reclaim init` or with *Create database here* in the window.
A database made before the marker existed is recognised by its provider
folders and marked on the first update; the provider timestamps from its
sync records are then copied into each `chat.json`.

While an update runs, the app holds an operating-system lock on
`.reclaim.lock` in the database and writes the computer and process using it
into the file; a second run is refused. The same applies to the login data
folder. The operating system releases the lock when the process ends, even
after a crash, so nothing needs cleaning up on the same computer; the file
stays, empty, between runs. A lock written by another computer through a
synced folder is removed with `reclaim unlock` or *Remove lock* in the
window, once that computer no longer runs the app.

## Chat folders

A chat folder contains its Markdown, `chat.json`, an optional
media-stripped `raw.json`, and the chat's images and attachments. By default
(`compress_raw: true`), the response is saved as `raw.json.gz` instead: the
same JSON, gzip-compressed (about a sixth of the size; any gzip tool opens
it). A folder holds one or the other; saving the chat again with the setting
changed replaces one by the other, and `reclaim tidy --compress-raw --apply`
(or **Compress existing files** in **Database → Storage & cleanup**)
compresses the ones saved before, checking each compressed copy before the
original is removed. An attachment
uploaded as `raw.json.gz` is saved as `raw.json_1.gz`; one that an earlier
version saved as `raw.json.gz` keeps that name, and its chat's response stays
an uncompressed `raw.json`. ChatGPT
Projects add a project folder. A folder belongs to exactly one chat (the id
in its `chat.json`): another chat with the same title gets `Title (2)`,
`Title (3)` and so on. A folder without a readable `chat.json` is used only
when it holds no files, or clearly holds an interrupted save or move of the
same chat (its Markdown carries that chat's Source line, or it holds only files
the chat's `chat.json` names); otherwise the chat gets the next free name and
the folder is left as it is. Subfolders do not count, since they are other
chats or your own folders and are never touched. A move that finds a chat
partly moved already, with nothing in the target showing it is that chat's,
stops with a message instead of splitting the chat over two folders. Names
are valid on Windows, macOS and Linux: no trailing dots or spaces, and names Windows reserves, such as `CON`, get an
underscore. Files with the same name within one chat get `_1`, `_2`
suffixes, compared without case; an attachment can never replace the chat's
own Markdown, `chat.json` or `raw.json`.

A project can have the same name as a chat. The project's chats are then
saved in a folder inside that chat's folder. Moving a chat to `_Archived/` or
`_Deleted/`, restoring it, and deleting it permanently from **Archived &
deleted** only ever touch the files directly inside its own folder (its
Markdown, `chat.json`, `raw.json` and media). Chats and folders you added
inside it stay where they are. A move never overwrites a file: it stops and
names the files in the way.

The Markdown contains turns in order, preserving LaTeX text and local links
to saved media. Link targets for local images and attachments are
percent-encoded so filenames with spaces or characters such as `#`, `%`, `(`,
or `)` open in CommonMark viewers; the displayed names, saved files on disk,
and `chat.json` keep the original filenames. Chats saved by earlier versions
keep their old Markdown (with all files intact) until saved again, for
example by running **Re-download all chats…** (`--rebuild`) or syncing an
individual chat again. Provider thought content is omitted where the provider
identifies it; a structural marker can indicate that omission. `raw.json`
(or `raw.json.gz`) retains a scrubbed provider response to help recover from
parser errors.

Claude Code sessions and Codex threads are saved the same way as Antigravity
conversations (below): the Source line names the session or thread
(`Claude Code, session <id>`, `Codex, thread <id>`, and for a subagent the one
that started it), and assistant turns list the agent's actions as italic
bullet lines, *(failed)* when one failed. A subagent's chat opens with the
task it was given, labelled with the session or thread it came from; Codex
keeps those tasks encrypted, which the chat then says. Images pasted into a
message are saved with it. `raw.json` holds the records the chat was made of,
with long tool output and image data shortened.

Google Antigravity chats are read from Antigravity's own files, so they differ
in three ways. The Source line names the client and the conversation instead of
a web address, for example `Antigravity for VS Code, conversation <id>`
(`Antigravity CLI` for the `agy` command line; `Antigravity` for the desktop
app). An assistant turn lists the agent's actions as italic bullet lines
between its replies, and the agent's artifacts (the files at the top of the
conversation's `brain/<id>/` folder in Antigravity, such as plans and reports)
are saved in the chat's folder under a final **Artifacts** heading. An image
that a message names only as a file is read from that file. A file that cannot
be read (no permission, or locked), whether an artifact or such an image, is
saved as a link to the file instead, with a warning, and the next updates try
the chat again ([files that could not be saved](#files-that-could-not-be-saved)).
An image file that is not there is saved as a link too, with a
warning, and is saved once the file is there. `raw.json` holds every step
decoded: its type, status and time, the text of messages and replies, where
each image of a message is, the agent's thinking, tool names and arguments,
and the first 20,000 characters of each tool's output. Its
`provider_updated_at` is the time of the last step, the number of steps and a
fingerprint of the content of every step, of the artifacts and of the image
files messages name (for example
`2026-11-21T21:58:13Z · 909 steps · 3f9a0c1b2d4e`), so a conversation is saved
again only when one of them changed.

`chat.json` contains:

| Field | Meaning |
|:--|:--|
| `format` | Format version of this file (1) |
| `id`, `title`, `source_url`, `provider`, `project` | The chat and where it came from |
| `provider_updated_at` | The provider's own timestamp for this version of the chat |
| `saved_at` | When this copy was written (UTC) |
| `state` | `active`, `archived`, or `deleted` |
| `markdown` | The file name of the chat's Markdown |
| `had_thoughts`, `errors` | Whether reasoning was omitted; provider-side errors |
| `computer` | For a chat read from local files: the computer it was read from |
| `turns` | Normalized turns with their saved images and attachments |

Files written before November 2026 lack `format`, `provider_updated_at`,
`saved_at`, `state` and `markdown` until the database is marked or the chat
is saved again.

## Files that could not be saved

When a provider cannot download one of a chat's images or files (ChatGPT,
Claude, DeepSeek, Kimi, Google AI Studio) or read it (Google Antigravity),
the chat is saved without it, as a link to it (ChatGPT writes *[attachment
could not be downloaded]* instead), and a warning names the file and why, for
example *could not save image chart.png (HTTP 503) this time*. The chat's
version in the sync record and its `provider_updated_at` then end in, for
example, ` · 1 file not saved (1 of 3)`, which the next update sees as a
change, so it fetches the chat again. When three updates in a row still could
not save the file, the chat is recorded as saved with what it has and the
warning says so; **Re-download all chats…** (`--rebuild`) tries again, as
does any change to the chat at the provider.

## Records

Each provider's `.last_sync_<provider>.json` maps chat IDs to provider
timestamps, Markdown paths (relative to the provider folder), titles, project
names, and states (`active`, `archived`, or `deleted`). For a provider that
reads files on this computer (Google Antigravity, Claude Code, Codex), a record also names the
computer the chat was read from (`computer`, its network name). A run on
another computer keeps such a chat where it is when it is missing there, so
several computers can save into one database; only a run on the same
computer files it as deleted. The computer is also in the chat's `chat.json`,
so a rebuilt record keeps it. Records saved before that (v3.3.9) name no
computer and are checked like this computer's. A computer that is renamed
no longer files its earlier chats as deleted.
Default update mode skips entries classified as unchanged. A chat whose title
or project changed at the provider is downloaded again even when its
timestamp did not change, so a chat moved into or out of a project moves to
its new folder. A record without a project means the chat is in none. Records
from v3.3.4 and earlier hold no title and no project; for those, the project
named in the chat's own `chat.json` is used. The record is
saved after every chat, so an interrupted run keeps the records of the
chats it saved. If the file is missing or damaged, it is rebuilt from the
`chat.json` files; a damaged file is kept beside it as
`.last_sync_<provider>.json.damaged-<time>`.

A chat goes to `_Deleted/` only when it is missing from a complete listing
and the provider says the chat does not exist: HTTP 404, or, from DeepSeek,
which answers such a request with HTTP 200, the error "invalid chat session
id". For Google Antigravity it is when the conversation's file is no longer in
Antigravity's `conversations/` folder. Claude Code and Codex chats never go
to `_Deleted/`: Claude Code removes old sessions itself, so a missing file
says nothing about the user; a Codex thread archived in Codex goes to
`_Archived/`. That includes a chat already in `_Archived/`, when the provider lists its
archived chats (ChatGPT does) and the chat is missing from both lists: it moves
from `_Archived/` to `_Deleted/`.

Lifecycle moves into `_Archived/`, `_Deleted/`, or back to active folders are
appended to `.reclaim_events.jsonl` in each provider folder (time, chat ID,
previous path, target path, state, and reason). When an older copy of a chat is
replaced by the current one (`reclaim tidy --apply`, or an update with the
`retire_older_copies` setting on), that is logged too: the state is `replaced`,
the previous path is the older folder, and the target path is the folder kept.

`.reclaim_manifest.json` records when the last run started, its duration,
per-chat results, and totals such as chats, successes, failures, images,
and documents. The window and `reclaim status` read these local records
and files; they do not infer live provider state without contacting it.

Runs also write `.reclaim_last_attempt.json` with the operation's start
time, exit code, and error. An operation failure is displayed separately
from chat failures, preserving the previous run manifest and its actual
chat counts. A later successful run clears or supersedes that failure.
Dry runs write neither sync records nor attempt records.

Every file in the database is written to a temporary file and then renamed,
so an interruption leaves either the old file or the new one.

## Outside the database

Each run copies what it prints, including warnings and error details, to
`logs/reclaim.log` in the data folder. The log rotates at 1 MB and keeps five
older files. It contains chat titles and error details, never chat text or
login data. Successful check and update timestamps are also stored per provider
in `.reclaim_checks.json` in the data folder for the GUI and `reclaim status`.

Claude Code's listing keeps each session file's title, folder and last change in a
cache, readable only by you and never holding chat text: `~/.cache/ReclaimMyChats`
on Linux, `~/Library/Caches/ReclaimMyChats` on macOS, and
`%LOCALAPPDATA%\ReclaimMyChats\Cache` on Windows. It can be deleted at any time.

## Several computers and synced folders

Cloud providers (`chatgpt`, `claude`, `googlegemini`, `googleaistudio`,
`deepseek`, `kimi`) read directly from your account, so they stay shared at
the database root (`ChatGPT/`, `Claude/`, `Google Gemini/`, and so on).

To keep local coding-agent conversations (`antigravity`, `claudecode`, `codex`)
separated by computer inside a shared synced folder, set `"local_agents_subdir"`
in `.reclaim.json` (or **Settings → Local coding agents subfolder**, or
`RECLAIM_LOCAL_AGENTS_SUBDIR` for one command):

```json
{
  "version": 2,
  "local_agents_subdir": "Work computer"
}
```

```text
Chats/
├── .reclaim-database.json
├── ChatGPT/
├── Claude/
├── Google AI Studio/
├── Google Gemini/
├── Work computer/
│   ├── Google Antigravity/
│   ├── Claude Code/
│   └── Codex/
└── Laptop/
    ├── Google Antigravity/
    ├── Claude Code/
    └── Codex/
```

- Keep `.playwright-profile` **outside** any synced folder (MEGA, Syncthing,
  Dropbox, OneDrive, Google Drive, iCloud Drive, Nextcloud, pCloud Drive).
  `reclaim doctor` warns if it detects a synced login data folder.
- `local_agents_subdir` must be a relative folder name without empty, `.`, or
  `..` segments, and its first segment cannot start with `.` or `__` or overlap
  any provider folder or `_Archived`/`_Deleted` (case-insensitive).
  `reclaim export haevn-md` excludes nested `_Archived`/`_Deleted` folders
  under local-agent subfolders while preserving Markdown-only fallback for
  custom provider folder names.
- **Let one computer sync at a time.** The lock reaches another computer only once
  the service has copied it, or never if the service skips hidden files. Before
  switching, let the sync and the copying finish.
- **Files that start with a dot may not be copied** (MEGA can be set to skip them).
  Those are the database's marker, its sync records and the lock. The chats are
  complete without them: the other computer rebuilds its records from the chat
  folders and says that the sync record is missing, once. *Find existing database*
  does not recognise such a folder, so choose or link it yourself.
- **Use the same account for a service on every computer.** A second account's chats
  would go into the same folder.
- To link a source checkout's `chats/` folder to a cloud-synced directory:
  - **Linux / macOS:** `ln -s /path/to/MEGA/Chats chats`
  - **Windows (no admin required):** `mklink /J chats "C:\path\to\MEGA\Chats"`
    (or `New-Item -ItemType Junction -Path chats -Target "C:\path\to\MEGA\Chats"`).
    A junction works like a link for both the app and Git, except for a program
    started by an installer: open the app from the Start menu.
