# Local file formats

How Google Antigravity, Claude Code and Codex keep their conversations on a
computer, as the providers that read them (`providers/antigravity.py`,
`claudecode.py`, `codex.py`) understand them, and what was verified. None of
these formats is published; each was read from the program's own files. When
a provider stops reading one, start here. The web providers' sources and
reviews are in [UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md).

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
