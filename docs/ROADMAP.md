# Roadmap

What is planned, what was decided against, and the principles behind both.
Finished work is described in the document it affects; the
[releases](https://github.com/matgir99/Reclaim-My-Chats/releases) list it by
version.

## Principles

1. **The window comes first.** Everything a user needs works in the desktop app
   without a terminal. The command line offers the same operations. A feature is
   finished only when it works in the window.
2. **Never lose data, never delete on the user's behalf.** Updates add chats,
   replace them with newer copies or move folders. Permanent deletion is always
   an explicit choice of the user.
3. **Fail loudly and safely.** When the settings are invalid, the database is
   missing, another run is in progress or a service changed, stop and say what
   happened and how to fix it. Never fall back silently.
4. **Check against the real services before every release.** Made-up responses
   cannot show that a service changed.

Terms: the **database** is the local folder with every saved chat. **Archived**
means only a service's own archive feature. **Deleted** means the chat no longer
exists at the service.

## Next

- [ ] **Parallel sync:** several services at once, and two or three downloads at
      once per service, measuring errors and speed. Today everything runs one
      after another (14 ChatGPT chats took 111 seconds). The plan is
      `docs/PARALLEL_SYNC_PLAN.md` on the branch `feat/parallel-sync-engine`.
- [ ] **Several accounts per service**
      ([#95](https://github.com/matgir99/Reclaim-My-Chats/issues/95)). Knowing
      which account a database belongs to, and stopping on a different one, can
      come first. Today only the
      [mass-change brake](ARCHITECTURE.md#safety-rules) protects the saved chats.
- [ ] **Automatic sync in the background**
      ([#89](https://github.com/matgir99/Reclaim-My-Chats/issues/89)): watch the
      coding agents' folders, and check the web services on a timer.
- [ ] **Tests from real responses:** turn `reclaim capture` files into regression
      tests for the web services, starting with the least tested: Google AI
      Studio, Kimi, Claude, Gemini, ChatGPT.

## Later, each its own decision

- [ ] Search across the database in the window.
- [ ] GitHub Copilot Chat in VS Code, which keeps its sessions on the computer
      (`workspaceStorage/*/chatSessions`).
- [ ] Codex cloud tasks (chatgpt.com/codex) and Claude Code on the web
      (claude.ai/code). They are kept in the account, so their requests need
      checking live with the owner.
- [ ] Earlier versions of a chat, kept when it changes at the service. Today the
      saved copy is overwritten.
- [ ] More services: Perplexity, Grok, Microsoft Copilot, Le Chat.
- [ ] A browsable HTML copy, or an Obsidian vault.
- [ ] Code signing for Windows and macOS, if users need it (paid).
- [ ] Check Antigravity's desktop app and `agy` command line on a computer that
      has them. Only the VS Code extension's conversations have been read.

## Decided not to build

- **A Flatpak, Snap or container.** Their sandboxes block starting the installed
  Chrome, writing to a folder the user chooses, or showing a browser for logins.
- **Window screens for `parse`, `import` and `export`.** Nobody has needed them.
  An import screen for an official ChatGPT export would come first.
- **Desktop notifications on Windows.** The window already shows each run's
  summary.
- **Another folder layout for a project named like a chat.** Moves and deletes
  already leave the other chats alone ([details](OUTPUT.md#chat-folders)), and a
  new layout would move files in existing databases.
- **Keeping `raw.json` only for chats that failed to parse.** Compressed, it takes
  about a sixth of the space, and a later parser fix can use it.
- **The coding agents' tool output in the Markdown.** It can be megabytes per
  chat. Each action keeps one line, and `raw.json` keeps the start of each output.
- **`_Deleted/` for Claude Code and Codex.** Claude Code removes sessions after 30
  days by default, so a missing file says nothing about the user.
- **What the agents encrypt:** early Antigravity `.pb` conversations (a run says
  how many there are) and Codex's messages between agents (the chat says so).
- **A window setting for Antigravity's folder.** It is the same on every system;
  `RECLAIM_ANTIGRAVITY_DIR` covers the exception.
