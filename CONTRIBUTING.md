# Contributing

Bug reports, endpoint research, documentation and code are all welcome. Please be
respectful.

- **No chat data.** Never commit provider output, browser profiles, sync records or
  anything saved from a service. `.gitignore` covers all of it; keep it that way.
  Test fixtures must be made up, or cleaned with `reclaim capture` and checked by eye.
- **No credentials.** No tokens, cookies or secrets in code, logs or documents.
- **Privacy is the point.** Changes that weaken the ignore rules, or the removal of
  media from `raw.json`, will be refused.

Work on a small branch and open the PR into `develop`. Say what the problem is, what
now happens, and what you tested. The [maintainer guide](docs/MAINTAINING.md) has the
[setup](docs/MAINTAINING.md#set-up-a-development-computer) and the
[checks](docs/MAINTAINING.md#checks) to run first.
