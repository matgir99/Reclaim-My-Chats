# Provider compatibility review

Reviewed on 26 October 2026 and updated on 8 November 2026. This records
source-backed compatibility work, not a claim that every feature of the live
websites has been tested.

## What these projects provide

Reclaim My Chats has its own provider implementations. These exporters are
references for endpoints and formats, not packages automatically installed
or updated inside our app. Updating Playwright alone does not fix changes
to a chat service's data format.

**chatgpt-exporter is a separate browser extension**, not an export button
provided by ChatGPT. Its recent interactive-reply fix uses a Markdown field
in message metadata. Our native provider now reads that field directly.
Copying replies, transferring chats to Codex, and waiting for an account
export ZIP are unnecessary for this path.

## Sources inspected

Links pin the inspected revision. All projects in this table have an MIT
license. Some findings are existing upstream capabilities we had missed,
rather than newly released changes.

| Project and inspected revision | Findings and decision |
|---|---|
| [chatgpt-exporter, 8404ad9](https://github.com/pionxzh/chatgpt-exporter/tree/8404ad9c6fbee732b2c37759550fd3f02d1543f7) | Recent interactive Markdown fallback; nullable list totals; workspace headers and upload metadata. Adopted these formats. Our newer download endpoint was already aligned. |
| [Kept, c81d59f](https://github.com/egroup-labs/kept/tree/c81d59f956fad8579f9b937ea01fb7cef2b2f2a1) | Claude offset/cursor envelopes; Gemini list cursors, response records and newest-first turns; larger Gemini/Kimi read windows. Adopted. Kimi token storage was already aligned. |
| [HAEVN, ca8b2c0](https://github.com/aiamblichus/haevn/tree/ca8b2c050d0b309f88d096e99ef87706c1583b47) | DeepSeek history API, fragment/direct-content formats and parent IDs. Adopted API reads and branch parsing; its unpinned-only listing was insufficient by itself. |
| [deepseek-mindtrace, 1a475a8](https://github.com/Lumjiel/deepseek-mindtrace/blob/1a475a8ac1cf8b2e429159426f34df49a6c6d594/export_api.py) | October reference for separate pinned/unpinned listings and timestamp cursors. Adopted both listings; retained cache discovery because this source reports older-history limits. |
| [better-deepseek, 62f40d1](https://github.com/EdgeTypE/better-deepseek/tree/62f40d14c4a78a2ee93ccf81b973c1c59e3a9cd3) | October source still intercepts the same history endpoints. Confirms API/cache shapes; its prompt and network-modification features are outside our archiving scope. |
| [DeepSeek Chat Exporter, 7468962](https://github.com/blueberrycongee/DeepSeek-Chat-Exporter/tree/7468962f448f29f8a291cfac959f411ece69c5b4) | Raw Markdown extraction remains useful; DOM/theme-specific fixes do not apply to our API reader. No selector changes needed here. |
| [scrapemychats, 628e334](https://github.com/conradqh/scrapemychats/tree/628e3341a01751935ca259e5b7bba1490c779576) | Confirmed tree and attachment-export formats. Existing import remains compatible. Full sandbox/tool-output recovery is separate work. |
| [ctk, dcf2c70](https://github.com/queelius/ctk/tree/dcf2c70bdfee94a3cfbaab27f87be73994e768d4) | Recent importer work reinforces separate reasoning/content handling and safe traversal. Fixed answer loss and guarded cyclic trees here. |
| [claude-exporter, 2f9e443](https://github.com/glebmish/claude-exporter/tree/2f9e443a2995cf2f52a63c11f6f8c38d401487e4) | Confirms active lineage and separate thinking blocks. Also documents sandbox/research artifacts, which our exporter does not yet recover fully. |
| [gemini-usage, ed68b31](https://github.com/EricAndrechek/gemini-usage/tree/ed68b31576fd4511b41b9413a079b38867ed61f1) | Confirms RPC IDs, embedded tokens, nested result records, and separate answer/thinking fields. Retained authentication and corrected decoding. |

No AGPL AI Studio or Gemini exporter source was studied or incorporated in
this review. See [notices and attribution](../NOTICE.md).

## Changes made here

- **Visible answers:** Claude, Gemini and Kimi could mark a whole answer as
  reasoning when both appeared in one message. Final answers now remain in
  Markdown and `chat.json`; removed reasoning has a separate metadata flag.
- **ChatGPT:** interactive Markdown and code-content replies work in native
  capture and offline imports. Pagination no longer trusts nullable or
  underestimated totals. Metadata-only uploads are downloaded, PDF extensions
  are repaired, and selected workspaces apply to API and file metadata calls.
- **Claude:** support offset lists, cursor envelopes and legacy direct text.
  A cyclic parent chain cannot hang the parser.
- **Gemini:** decode the matching `wrb.fr` result rather than assuming the
  third transport frame. Follow list cursors, recognize current turn metadata
  and restore chronological order. Raise the read window from 100 to 10,000
  turns, matching Kept's reference.
- **DeepSeek:** list pinned and unpinned server chats and supplement their
  IDs with cached discoveries. Fetch messages only after selection and
  unchanged checks. Handle direct content and active branches as well as
  cached fragments. Missing IndexedDB stores no longer hang the reader or
  create an empty database. The direct CLI command can show the login window.
- **Kimi:** retain answers beside thinking blocks, accept string text blocks
  and exclude tool/system messages. Raise the read window from 200 to 1,000
  messages, matching Kept's reference.
- **Failures:** repeated pagination cursors and exhausted read windows fail
  visibly. Unrecognized/empty conversation responses do not create successful
  empty archives or advance their sync records.

Previously saved chats may need **one rebuild** to recover answers omitted
by the old parser: normal updates skip chats whose provider timestamp has
not changed. Use Rebuild for Claude, Gemini and Kimi in the GUI, or run
`reclaim claude --rebuild`, `reclaim googlegemini --rebuild`, and
`reclaim kimi --rebuild`. Archives remain local.

## Verification and privacy

Synthetic regressions check actual saved Markdown/JSON. A separate disposable
Chromium suite executes page-side requests, intercepting every page request
with synthetic responses. It checks personal/workspace headers, file metadata
headers, DeepSeek token lookup and missing/existing IndexedDB stores.

```bash
python -m unittest discover -s tests -q
python -m playwright install --only-shell chromium
python -m unittest discover -s tests -p browser_protocols.py -v
ruff check reclaim tests scripts flet_integration
pyright reclaim tests scripts flet_integration
```

CI and release preparation run both suites. Browser tests use a fresh
temporary context, never the user's saved profile. No upstream extension
was installed or executed. Fixtures contain invented messages and credentials.
Real archives, profiles, configuration and logs remain ignored and must never
be added to a public commit or release asset.

## What still needs live verification

- Real provider accounts were not used. Logins, rate limits, workspaces and
  attachment downloads need acceptance testing with the owner's local accounts.
  Keep captured responses private.
- DeepSeek's reported limit of roughly 100 chats per pinned category was
  the separate pinned pass repeating its first page (see the November
  update). A single pass listed all 105 chats of a live account. Cached IDs
  and exact URLs remain supplements. Non-progressing pages are errors.
- Kimi pagination beyond its read window has not been established. A
  continuation token or full 1,000-message response is an error, rather than
  a successful partial archive. Gemini likewise refuses a response filling
  its 10,000-turn window.
- Claude research artifacts, sandbox files and tool outputs; Gemini images,
  citations and deep-research artifacts; and newer AI Studio features need
  separate evidence and end-to-end checks. No new AI Studio RPC changes were
  justified by the MIT sources inspected.
- Reasoning is omitted from normalized Markdown/JSON where identifiable.
  Optional `raw.json` retains the provider response except oversized media,
  and can contain reasoning. See [the output contract](OUTPUT.md).

## November 2026 update

Every source above was compared with its default branch on 8 November.
Eight were unchanged. Two had new commits:

| Project and inspected revision | Findings and decision |
|---|---|
| [chatgpt-exporter, 44affd4](https://github.com/pionxzh/chatgpt-exporter/tree/44affd4d68c88f73be59f8adda521da08ba95ba0) | Inline `url`, `entity` and `image_group` markers in interactive replies; residual private-use markers; official JSON messages without a recipient. Adopted, see below. Image, ZIP and userscript changes do not apply. |
| [better-deepseek, df0c9a1](https://github.com/EdgeTypE/better-deepseek/tree/df0c9a1867f112069cc0d6ecd26509ba8e7a8a5d) | Prompt modules, skills, web search, MCP and UI work only. No history endpoint or cache change, so nothing to adopt. |

**ChatGPT citation markers.** Replies contain private-use markers such as
`\ue200cite\ue202turn0search3\ue201`, described in
`metadata.content_references`. The parser did not resolve them, so saved
Markdown showed text like `citeturn0search3`. They now become what ChatGPT
displays: web citations become links, file citations the file name,
entities their name, hidden and interactive-only markers nothing, and a
source footnote a **Sources** list. Unlike upstream, ordinary reply text is
not normalized, so dashes and non-breaking spaces are kept. A `url` marker
that holds a search reference instead of an address takes its link from
the matching reference. Unreferenced markers are removed whole rather
than leaving their inner text.

**ChatGPT tool calls.** The October change that renders `code` content also
rendered messages addressed to tools: web searches, code runs, plan and
memory updates. In a local test over 42 stored ChatGPT responses, 674 of
1,476 produced turns were such calls. A message whose recipient is set and
is not `all` is now skipped, matching upstream. A missing recipient, as in
some official exports, remains visible. Tool calls stay in `raw.json`.

**ChatGPT workspace cookie.** A live check on 8 November found the
`_account` cookie set to `personal`, while the accounts check keys accounts
by account id and `default`. The exact-key lookup failed, stopping every
listing. The cookie now matches an accounts key, an account id, or, for
`personal`, the account whose structure is `personal`. Exactly one account
must match; an unknown workspace still stops before any chat is fetched.
Upstream instead falls back to sending no workspace header.

**ChatGPT rate limits.** A live update of 238 chats received HTTP 429
for its last few chats. Rate-limited requests waited only 15 seconds in
total and then failed with the message `failed: None`. They now honor
`Retry-After`, otherwise wait 15, 30, 60 and 120 seconds, and report
HTTP 429. Failed chats keep their old sync record, so the next update
retries them.

**Renamed and moved chats (all providers).** A chat folder is named after
the chat title and, for ChatGPT, its project. Renaming a chat, moving it
into a project or renaming the project created a new folder and left the
old one as a stale duplicate; the live update produced 23. When a chat is
saved in a new folder, its previous folder is now retired: its Markdown,
`chat.json` and `raw.json` are removed, media missing from the new folder
is moved there, and identical media is removed. A folder shared with
another chat, containing subfolders or holding conflicting media is kept.
Sync records now store paths relative to the provider folder; older
absolute records are rebased by the provider folder name, so a moved
archive still resolves.

**ChatGPT `--url`.** A chat fetched by URL had no project and was saved
outside its project folder. Its project is now taken from the
conversation's `gizmo_id`. As before, `--url` skips a chat that is already
archived unless `--rebuild` is given.

**Kimi moved to kimi.ai.** Kimi now serves accounts outside mainland
China at kimi.ai, with Google or non-+86 phone sign-in; kimi.com shows a
notice sending those users there. Both run the same web app and `/apiv2`
API, and a live account kept its chat ids. The provider now defaults to
`https://www.kimi.ai`; set `RECLAIM_KIMI_URL=https://www.kimi.com` for a
mainland account. The site stores its token separately, so the first run
asks for a new login. The last listing page is now `{}`, because protobuf
JSON omits empty fields; it ends the listing instead of failing it.
Re-parsing 80 previously saved Kimi responses found no missing answers.

**DeepSeek listing.** The listing cursor is the last row's position,
`(pinned, updated_at)`, in a list sorted pinned-first. The October code ran
a second pass with `pinned=true`; for an unpinned time that request
restarts the unpinned section, so it returned the same 100 chats with
`has_more` forever and every live run failed. The provider now makes one
pass starting at `pinned=true` and takes each cursor's pinned flag from the
last row. Re-parsing 100 previously saved responses found no missing answers.

**Google sign-in (AI Studio and Gemini).** Login completion was detected
with the glob `**/aistudio.google.com/**`, which also matches Google's
account chooser because its address carries `?continue=https://aistudio…`.
An expired session therefore reported "Logged in!" at once, and requests
then failed with HTTP 401. Completion now requires the page's own host.

**Claude with a saved session.** The provider opened claude.ai only when
the session cookie was missing. With a saved session the page stayed on
`about:blank`, and every page-side request failed with `Failed to fetch`;
only runs that needed a login worked. It now opens claude.ai whenever the
page is elsewhere, which also covers `reclaim all`. A live account listed
its chat organization; its API-console organization has no chats (HTTP 403).

ChatGPT archives saved before this change need **one rebuild** to remove
the markers: `reclaim chatgpt --rebuild`, or Rebuild in the GUI.

## Google Antigravity

Added in November 2026 from Antigravity's own files; no upstream project
was used. Antigravity's desktop app, its VS Code extension
(`google.google-antigravity` 1.13.0) and its `agy` command line (1.5.19) share
one folder, `~/.gemini/antigravity`:

| Path | Holds |
|:--|:--|
| `conversations/<id>.db` | SQLite, one file per conversation: `steps` (one row per step: `idx`, `step_type`, and the step as a protobuf `gemini_coder.Step` in `step_payload`) and `trajectory_meta` (`source`: 22 VS Code, 17 CLI) |
| `conversation_summaries.db` | `conversation_summaries`: title, `project_id`, `parent_conversation_id` and `agent_name` (subagents) |
| `annotations/<id>.pbtxt` | Protobuf text with the `title` Antigravity shows, also after a rename |
| `brain/<id>/` | The agent's artifacts at the top; `.system_generated/` holds Antigravity's own logs |
| `../config/projects/<id>.json` | Project `id` and `name` |

The step schema is not published. `agy` (a Go program) embeds its protobuf
file descriptors, which give every message and field name and number; the
numbers the reader uses are listed at the top of
`reclaim/providers/antigravity_steps.py`. To check them after an Antigravity
update, extract the descriptors (search the binary for serialized
`FileDescriptorProto`s, which start with a field 1 holding a name ending in
`.proto`) and look up `gemini_coder.Step`. The plain-text transcript in
`brain/<id>/.system_generated/logs/transcript_full.jsonl` is not used: it is
an append-only log that keeps steps undone by a rewind and can miss the last
steps, while `steps` is the conversation as Antigravity shows it.

Verified read-only on 28 November 2026 against 17 conversations of the VS
Code extension (4,804 steps). They held six step types: user input,
planner response (reply, thinking, tool calls), generic tool steps with
Antigravity's display line (`step_render_info`: "Ran", "Analyzed", "Edited"
with file and line counts), error messages (quota), checkpoints, and system
messages (reminders, plan-mode switches, messages between agents). Five were
`research` subagents, whose instructions arrive as an `agent_message` system
step and whose report leaves as a `send_message` tool call. All 17 were saved,
a second update saved nothing, and a conversation removed from a copy of the
folder was filed under `_Deleted/`.

Not verified: the desktop app (not installed on the test computer; it writes
the same store through the same agent server), conversations made with the
`agy` command line (none existed), images in messages (decoded from the
schema's `ImageData` and `Media` fields, none in the data), and the encrypted
`.pb` files of early desktop app versions, which are counted and reported,
never read.

## Claude Code

Added on 29 November 2026 from Claude Code's own files (version 2.1.330); no
upstream project was used. Each session is `~/.claude/projects/<folder>/<session
id>.jsonl` (`CLAUDE_CONFIG_DIR` moves `~/.claude`), one JSON record per line,
and a subagent's is `<session id>/subagents/agent-<id>.jsonl` beside it.

| Record type | Used for |
|:--|:--|
| `user`, `assistant` | One message each in Anthropic's message format (`text`, `thinking`, `tool_use`, `tool_result`, `image` blocks); `uuid`/`parentUuid` chain them |
| `system` `compact_boundary` | Starts the chain again after a compaction; `logicalParentUuid` points back |
| `attachment` `queued_command` | A message the user sent while the agent was busy (`commandMode: prompt`); `task-notification` ones are not the user's |
| `ai-title`, `custom-title` | The title Claude Code shows (the last one counts) |

The session as shown is the chain from the last message back along
`parentUuid`: a rewound or edited prompt leaves its old branch in the file.
User records marked `isMeta` (in a subagent's file, its task),
`isCompactSummary` or `isVisibleInTranscriptOnly`, and text Claude Code wraps
around a message (`system-reminder`, `ide_selection`, local command output,
task notifications) are not the user's words. A subagent's records are marked
`isSidechain`; older versions kept them in the session's own file. The parent
links a subagent to its task through a `tool_result` whose `toolUseResult`
names the `agentId`. About twenty other record types (`api-request`,
`file-history-*`, `cost-state`, `pr-link` and so on) are bookkeeping.

Verified on the owner's 10 sessions and 3 subagents (6 projects) on 29
November 2026, saved into a temporary database: all saved, a second update
saved nothing, and the folder was unchanged. Not seen in the data: images in
messages (decoded from `image` blocks with a `base64` source).

## Codex

Added on 29 November 2026 from Codex's own files (the VS Code extension,
Codex 0.164 and 0.166); no upstream project was used. `~/.codex` (`CODEX_HOME`
moves it) holds:

| Path | Contents |
|:--|:--|
| `sessions/YYYY/MM/DD/rollout-<time>-<thread>.jsonl.zst` | A thread's records, zstd-compressed (plain `.jsonl` in older versions); a long thread goes on in `rollout-<time>-<thread>_<part>` files, each new context window after a compaction |
| `archived_sessions/` | The same for archived threads |
| `state_5.sqlite` | Table `threads`: `name` (as shown), `title`, `first_user_message`, `cwd`, `archived`, `source` (a subagent's parent, path and nickname) |
| `session_index.jsonl` | `thread_name` per thread id |
| `thread_history_1.sqlite` | Codex's own projection of the rollouts; not read |

Records are `session_meta`, `turn_context`, `response_item` (the model's
input and output), `event_msg`, `compacted`, `token_usage_record` and others.
The conversation as Codex shows it is the `event_msg` records of type
`item_completed`, whose `item` is a `UserMessage` (text, `data:` image URLs),
`AgentMessage` (`phase` `commentary` or `final_answer`), `Reasoning` (summaries
empty in the data), `CommandExecution` (`bash -lc` script, status, exit code),
`FileChange` (per path `add`, `delete`, or `update` with a unified diff and
`move_path`), `McpToolCall`, `WebSearch`, `Extension` (`web.search`,
`clock.sleep`), `ImageView`, `SubAgentActivity`, `ContextCompaction` or
`CollabAgentToolCall`. A thread's later files repeat a few records where the
last one ended, so items are kept once by `id`. A subagent's task arrives as a
`response_item` `agent_message` addressed to its path, whose text is a header
and an `encrypted_content` part; the parent's `spawn_agent`, `followup_task`
and `send_message` calls carry the same message, also encrypted (Fernet,
`gAAAAA…`) in these versions, so the chat names the task but cannot show it.

Verified on the owner's 21 threads (9 archived) and 36 subagents on 29
November 2026, saved into a temporary database: all saved, a second update
saved nothing, and the folder was unchanged.

## Weekly check

`scripts/upstream_watch.py` compares every project linked above with the
revision last reviewed here, and the weekly workflow
`.github/workflows/upstream-watch.yml` opens or updates one issue, "Upstream
changes to review", when a project has new commits. Record each review below
with a link pinned to the reviewed revision; the latest link of a project
counts. The same issue lists runtime dependencies with a newer minor or major
release than `uv.lock` installs: Flet at once, since it is upgraded by hand
(see [GUI.md](GUI.md)), and Playwright only when Dependabot's monthly update
is more than 45 days late. When nothing is left to review, the issue is closed
with a note. Scheduled runs check out `develop`, so reviews and updates count
as soon as they are merged there; a manual run uses the branch it is started
on.

**9 November 2026.** The first run found three new commits in
[chatgpt-exporter, 023cf2b](https://github.com/pionxzh/chatgpt-exporter/tree/023cf2b1ece2d41d9be326c026f7ae6ae10c9ae5).
Adopted for `reclaim import chatgpt`: an official export split across
`conversations-000.json`, `conversations-001.json` and so on is read from the
export folder or ZIP, a conversation found twice keeps its latest version,
and thinking preambles are left out (the export drops their flag and the
message recipient, so a reply directly followed by a reasoning step counts as
one). Scheduled-task runs stay separate replies here already, since the
parser never merges consecutive replies.

**26 November 2026.** Reviewed the remaining upstream changes since the
November update:

| Project and inspected revision | Findings and decision |
|---|---|
| [chatgpt-exporter, 9364915](https://github.com/pionxzh/chatgpt-exporter/tree/9364915555528d0ec2a1c70c22dc207e3c1f2078) | Canvas documents and versioned edits (`canmore.*`, both `text` and `code` tool calls), and `writing_block` drafts in interactive replies. Adopted both into native downloads and official imports. One deliberate difference: a whole-document rewrite (`.*` and similar patterns) is applied once even when the call sets `multiple`, because a repeated regex search also matches the empty text at the end and would show the new document twice. Userscript/screenshot changes do not apply. |
| [HAEVN, e09c97d](https://github.com/aiamblichus/haevn/tree/e09c97de056ec1234debeba89570294cc8ec42f1) | CLI/extension fragment recovery, rough `date:` frontmatter, model metadata, AI Studio picker selector, UI, and documentation work; HAEVN Markdown import and DeepSeek API reader remain compatible. Aligned `reclaim export haevn-md` source names for native `claude`, `googlegemini`, and `kimi`. |
| [better-deepseek, bf0aba3](https://github.com/EdgeTypE/better-deepseek/tree/bf0aba32d452f84d43b46a4d6ecd6c22f6d26ac8) | Defensive bearer-token normalization in page requests; rest is UI cards, announcement panel, and system-prompt scheduling. Adopted token prefix cleanup in DeepSeek page fetches. |

**28 November 2026.** [chatgpt-exporter, 0cf6b87](https://github.com/pionxzh/chatgpt-exporter/tree/0cf6b876619f38a05e5e0fa6d1cb4ed05b35827d)
found that official ChatGPT exports store some drafts as `:::writing` directives
without widget metadata. The official import now renders those drafts using
the same subject and body formatting as interactive drafts. The userscript's
folder export and release changes are specific to its browser interface.

## Runtime and bot updates

Playwright uses a version range rather than vendored provider code. The
November checks ran with Playwright 1.64.1 and Chrome 157. Flet remains an
optional pinned GUI dependency. Dependabot's Flet 1.0.5 and Actions
major-version updates were merged into `develop` after their checks passed.
Flet was upgraded to 1.1.3 on 26 November 2026 (including Flet #7067 for signed
Windows `flet pack` bundles).
