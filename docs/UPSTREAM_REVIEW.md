# Web services: sources and formats

The six web services have no public interface for saving chats. Reclaim My Chats
replays the requests their own pages make. This file records what each service
needs, which open-source projects those findings come from, and what is still
unverified. When a service stops working, start here. The coding agents' files
are described in [FORMATS.md](FORMATS.md).

The projects below are references for endpoints and formats. None is installed or
bundled, and no code is copied ([notices](../NOTICE.md)). All have an MIT license;
no AGPL exporter was studied.

## Reviewed revisions

The weekly check compares each project with the revision linked here.

| Project and reviewed revision | Reviewed | Used for |
|:--|:--|:--|
| [chatgpt-exporter, 0a3fb59](https://github.com/pionxzh/chatgpt-exporter/tree/0a3fb59762ab2bbb35a520d35921518a88046a2e) | 2 Jan 2027 | ChatGPT: endpoints, workspaces, projects, citation markers, interactive replies, canvas, file downloads, official exports |
| [Kept, c81d59f](https://github.com/egroup-labs/kept/tree/c81d59f956fad8579f9b937ea01fb7cef2b2f2a1) | 8 Nov 2026 | Claude paging; Gemini records and turn order; Gemini and Kimi read limits |
| [HAEVN, 616a52a](https://github.com/aiamblichus/haevn/tree/616a52ae3c07d8637744c6d612376fd19168eb75) | 2 Jan 2027 | DeepSeek history API and message branches; the HAEVN export format |
| [deepseek-mindtrace, 1a475a8](https://github.com/Lumjiel/deepseek-mindtrace/blob/1a475a8ac1cf8b2e429159426f34df49a6c6d594/export_api.py) | 8 Nov 2026 | DeepSeek paging and older-history limits |
| [better-deepseek, c2e1d1b](https://github.com/EdgeTypE/better-deepseek/tree/c2e1d1b4ed3ed2f636855427dfc7d15d6153327a) | 2 Jan 2027 | Confirms DeepSeek's endpoints and cache; token clean-up; risk-control codes |
| [DeepSeek Chat Exporter, 7468962](https://github.com/blueberrycongee/DeepSeek-Chat-Exporter/tree/7468962f448f29f8a291cfac959f411ece69c5b4) | 8 Nov 2026 | Reading DeepSeek's Markdown from the page's data |
| [scrapemychats, 628e334](https://github.com/conradqh/scrapemychats/tree/628e3341a01751935ca259e5b7bba1490c779576) | 8 Nov 2026 | ChatGPT message tree and attachments; its import |
| [ctk, 8459f7a](https://github.com/queelius/ctk/tree/8459f7a9f49c2fd204ee723f9a46837f7ca662b3) | 2 Jan 2027 | Safe walking of message trees |
| [claude-exporter, 2f9e443](https://github.com/glebmish/claude-exporter/tree/2f9e443a2995cf2f52a63c11f6f8c38d401487e4) | 8 Nov 2026 | Claude's active branch and thinking blocks |
| [gemini-usage, ed68b31](https://github.com/EricAndrechek/gemini-usage/tree/ed68b31576fd4511b41b9413a079b38867ed61f1) | 8 Nov 2026 | Gemini request ids, page tokens and result records |

## What each service needs

For every service: a repeated page cursor or a full read window is an error, never
a complete list, and an empty or unrecognised answer never counts as a saved chat.
Reasoning is left out of the Markdown, but an answer beside it in the same message
is kept.

### ChatGPT

- **Login:** the page's `/api/auth/session` gives a token. The page keeps giving
  it after ChatGPT has ended the login; requests then get HTTP 401.
- **Workspaces:** the `_account` cookie can be a key of the accounts check, an
  account id, or `personal` (the account whose structure is `personal`). Exactly
  one must match, otherwise the run stops before fetching anything.
- **Lists:** totals can be null or too low, so paging goes on until a page is
  empty.
- **Rate limits:** a large update gets HTTP 429. `Retry-After` (numeric seconds
  or an HTTP-date) is honoured, otherwise the waits are 15, 30, 60 and 120
  seconds.
- **Tool calls:** a message whose recipient is set and is not `all` is addressed
  to a tool, and is left out of the Markdown.
- **Citation markers:** replies hold private-use markers such as
  `\ue200cite\ue202turn0search3\ue201`, described in `metadata.content_references`.
  They become what ChatGPT shows: links, file names, entity names, or a
  **Sources** list. A marker without a reference is removed whole.
- **Interactive replies, drafts and canvas:** interactive replies carry their
  Markdown in the message's metadata. Canvas edits (`canmore.*`) are replayed; a
  rewrite of the whole document is applied once, even when it says `multiple`.
- **Files:** `file-service://` pointers, uploads and `sandbox:/mnt/data/` files
  from code runs. The request for a file has to name its chat
  (`conversation_id`): without it, files kept in the user's library get HTTP 403
  (checked live on 28 December 2026). Their link has no host. An image served as
  `application/octet-stream` is recognised by its content.
- **Official export:** it can be split into `conversations-000.json` and so on. A
  chat found twice keeps its latest version. Drafts can be `:::writing` blocks.

### Claude

- **Login:** a `sessionKey` cookie. An ended login gets HTTP 403 with
  `account_session_invalid`. Any other 403, such as Cloudflare's, says nothing
  about the login.
- The page must be on claude.ai before it can send requests.
- Lists come with an offset or a cursor. Older chats hold plain text instead of
  content blocks.

### Google Gemini

- **Login:** the page holds its tokens (`SNlM0e` and others) only while logged in.
  Logged out, it stays on gemini.google.com, so the app opens Google's sign-in.
- The answer to a request is the `wrb.fr` record with its id, not a fixed position
  in the response. Turns come newest first. One read returns up to 10,000 turns.
- **Images:** an address without a size at its end gives a small copy; `=s0` gives
  the original. A message lists its own files at [4][0][3] of its prompt, and repeats
  those of earlier messages at [4][0][4].
- **Inserted blocks:** the text holds a `http://googleusercontent.com/…` address in
  place of each step list, place card, web image or generated image, and the block is
  in `candidate[12]`. `gemini_blocks.py` describes the format. For a web image the app
  takes Google's copy and links the website, which it never contacts. Generated
  images can also come from `https://lh3.google.com/gg/`, and direct links with
  `/u/<n>/app/<id>` are accepted.
- v3.3.12 and earlier saved neither. **Re-download all chats…** fetches them.

### Google AI Studio

- **Login:** logged out, the library page goes to accounts.google.com. That
  address contains the text `aistudio.google.com`, so only the page's host shows
  that the login is done.
- A chat is read by calling the page's own request again, then by capturing the
  response while the page loads the chat, then from the page itself.
- **Attachments** sit at fixed positions of a message: Drive images at [1], Drive
  documents at [3], an image or a file inside the chat at [12] and [23], a YouTube
  video at [13]. The chat's own file in Drive names these fields (`driveImage`,
  `driveDocument`, `inlineImage`, `inlineFile`, `youtubeVideo`). A message with
  another kind is saved with a note, and a warning.
- v3.3.12 and earlier left out the documents and videos. **Re-download all chats…**
  fetches them.

### DeepSeek

- **Login:** a token in the page's local storage. A refused login gets HTTP 200
  with code 40002 (no token) or 40003 (invalid or ended). These codes come from
  other open-source clients and have not been seen live here.
- **Lists:** one pass, pinned chats first. The cursor is the last row's own pinned
  flag and time; a second pass for pinned chats repeats the first page forever.
- **Missing chat:** HTTP 200 with "invalid chat session id".
- **Risk-control codes:** `better-deepseek` documents `40300`–`40304` (challenges),
  `40012` (banned), `40029` (IP restricted) and `50006` (muted).
- Chats found in the page's cache add to the list, because the service may limit
  older history.

### Kimi

- **Addresses:** kimi.ai outside mainland China, kimi.com inside it. Both have the
  same interface, with separate logins.
- **Login:** a token in the page's storage, tested with a small request.
- The last page of a list is an empty object. One read returns up to 1,000
  messages.

## Not verified, or not saved

- **DeepSeek and Kimi** have not been checked live since the new login check (28
  December 2026), because the network used then blocks both.
- **Kimi** chats beyond 1,000 messages, and **Gemini** chats beyond 10,000 turns,
  stop with an error instead of being saved in part.
- **Not saved:** ChatGPT Dot conversations (`/dots/`); Claude research
  artifacts, sandbox files and tool output; Gemini interactive visuals, citations
  and research reports.
- **Chats saved before November 2026** can miss answers (Claude, Gemini, Kimi) or
  show citation markers (ChatGPT). **Re-download all chats…** repairs them.
- **ChatGPT chats saved with v3.3.12 or earlier** can miss attachments that
  ChatGPT refused with HTTP 403. **Re-download all chats…** fetches those it still
  has.

## Weekly check

`scripts/upstream_watch.py` compares every project linked above with its reviewed
revision. The weekly workflow opens or updates one issue, "Upstream changes to
review", when a project has new commits. It also lists newer Flet releases at once
([upgraded by hand](GUI.md#flet)) and newer Playwright releases once Dependabot is
more than 45 days late. When nothing is left to review, it closes the issue.

To record a review, change the project's link and date in the table, and add what
was learned to the service's section. The link must hold the full commit id. The
check reads `develop`, so it counts once merged there.
