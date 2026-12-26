# Parallel Sync Engine Implementation Plan

## Overview & Goals

Reclaim My Chats currently executes all enabled sources sequentially inside a single browser tab (`reclaim/core/service.py`) and downloads conversations and attachments one at a time inside each provider (`reclaim/core/engine.py`). This plan upgrades the sync engine to support:

1. **Multi-provider parallelism:** Run local coding-agent providers (`antigravity`, `claudecode`, `codex`) in worker threads simultaneously alongside multiple cloud web providers running in dedicated tabs of one shared Chrome/Chromium persistent context.
2. **Bounded intra-provider concurrency:** Fetch `2–3` chats concurrently per cloud provider and up to `4` attachments/images per chat with request-start pacing, coordinated HTTP `429` adaptive backoff, readiness polling in place of fixed startup sleeps, and parallel ChatGPT Project listings.
3. **Pipelined database persistence:** Offload disk writes, `raw.json.gz` gzip compression, and `SyncState` persistence to a single-worker background save queue per provider so network fetches never stall on filesystem I/O.

### Feasibility & Measured Baseline

Verified against Playwright's `async_api` Chromium driver in the repository environment:

- Running `6` concurrent `0.30 s` in-page `fetch()` / `request.get()` requests across `2` tabs in one persistent browser context completes in **`0.318 s`** (compared to **`1.800 s`** sequentially).
- `playwright.sync_api.Error` and `playwright.async_api.Error` resolve to the exact same exception class, preserving existing `ProviderNavigationError` and timeout exception handling across `reclaim/core/browser.py`.

---

## Component 1 — Async-Backed Multi-Tab Browser Hub

**Files:** `reclaim/core/browser_async.py` *(new)*, `reclaim/core/service.py`, `reclaim/core/browser.py`

### Architecture

- Launch `playwright.async_api.async_playwright()` and the single shared persistent `BrowserContext` on **one dedicated background `asyncio` event-loop thread** owned by `service._Browser`.
- Keep lazy startup under an initialization lock when the first cloud provider requests a tab; cache any startup exception so local file providers still complete cleanly when Chrome/Chromium is unavailable.
- Allocate one dedicated browser tab (`page`) per active cloud provider. Keep a sentinel/anchor tab open until `_Browser.__exit__` so closing an individual finished provider tab never closes the persistent browser context early.
- Expose thread-safe synchronous proxies (`PageProxy`, `ContextProxy`, `CDPSessionProxy`, `APIRequestProxy`, `RequestProxy`, `ResponseProxy`, `EventInfoProxy`, `ElementHandleProxy`, `JSHandleProxy`) that forward calls onto the browser event loop via `asyncio.run_coroutine_threadsafe(coro, loop).result()`.
  - Implement all 15 `page.*` members used across `reclaim/`:
    `bring_to_front`, `close`, `content`, `context`, `evaluate`, `evaluate_handle`, `expect_response`, `goto`, `is_closed`, `on`, `reload`, `remove_listener`, `request`, `url`, `wait_for_selector`, `wait_for_url`.
  - Wrap `Request` and `Response` event arguments in `RequestProxy` / `ResponseProxy` **before** dispatching callbacks onto the helper `ThreadPoolExecutor` so handlers such as `on('response')` calling `response.body()` run safely off the event-loop thread.
  - Return `EventInfoProxy` from `PageProxy.expect_response(...)`, return `ElementHandleProxy` / `JSHandleProxy` from `PageProxy.evaluate_handle(...)` (supporting `.screenshot()` and `.dispose()`), and unwrap `PageProxy` to its underlying async `Page` inside `ContextProxy.new_cdp_session(page)`.
  - **Why proxies:** Every provider module and all existing synchronous unit and `browser_protocols.py` tests continue using their synchronous `page` API with minimal churn, while worker threads drive multiple tabs and concurrent `fetch()` calls truly in parallel.

### Critical Deadlock Prevention

- `page.on('request' | 'response', callback)` Python handlers fire inside the Playwright `asyncio` event loop. Any handler that calls back into synchronous proxy methods (for example `googleaistudio.init_replay`'s `grab_key` listener calling `page.evaluate(...)`) would deadlock if executed directly on the loop thread.
- Dispatch all user-registered event callbacks from `PageProxy.on` onto a small helper `ThreadPoolExecutor` so callbacks run off the event-loop thread and can safely call `page.evaluate(...)`.

---

## Component 2 — Serialized Interactive Sign-In Gate & Readiness Polling

**Files:** `reclaim/core/browser.py`, `reclaim/providers/chatgpt.py`, `reclaim/providers/claude.py`, `reclaim/providers/googleaistudio.py`, `reclaim/providers/googlegemini.py`, `reclaim/providers/deepseek.py`, `reclaim/providers/kimi.py`

### Serialized Sign-In Mutex (`_login_gate`)

- **Fast path (already authenticated):** Tabs probe their session concurrently off-screen without taking the lock.
- **Interactive sign-in path:** Guard `ask_for_login` / human wait loops inside `wait_for_login` and `interactive_login` with a module-level `_login_gate = threading.Lock()`:
  - Only one provider brings the Chrome window forward and emits `login_needed` at a time.
  - When a queued provider acquires `_login_gate`, invoke an optional `reopen` / target-URL reload hook before re-running its session `probe()` so queued Google tabs parked on `accounts.google.com/ServiceLogin` reload `APP_URL`/`LIBRARY_URL` before deciding whether to prompt (for example, signing into Google once in AI Studio satisfies Google Gemini without a second prompt).
  - Defer focus-stealing background `context.new_page()` calls while an interactive sign-in is active so new provider tabs do not pull focus away from the user's login tab.
  - Replace the single-page `_active_page` / `_active_owner` globals with a lock-protected active-login-page reference, and track active login count so `set_window_bounds(..., state='minimized')` minimizes the browser window only when no other provider is actively waiting to sign in.

### Readiness Polling

- Replace hardcoded `time.sleep(2..4)` startup waits in all six web providers with `browser.wait_until_ready(page, probe, grace_s=...)`:
  - Polls every `0.2 s` up to the existing `3–6 s` grace window before opening an interactive login prompt.
  - Honors `engine.should_stop()` and `_page_closed(page)` during polling so cancellation remains responsive.

---

## Component 3 — Parallel Multi-Provider Runner & Thread-Context Propagation

**Files:** `reclaim/core/concurrency.py` *(new)*, `reclaim/core/service.py`, `reclaim/core/manifest.py`, `reclaim/core/events.py`

### Concurrent Execution Scheduling

- Run local file providers (`antigravity`, `claudecode`, `codex`; up to `3` workers) and cloud browser providers (up to `4` concurrent tabs) concurrently using bounded pools.
- Ensure every browser provider tab is cleanly closed (or replaced on `ProviderNavigationError`) in a `finally` block after that provider finishes.
- Collect and return `RunSummary.codes` in the deterministic user-selected provider order.

### Thread-Local & ContextVar Propagation

`service._execute` and `engine` rely on `threading.local()` and `ContextVar` state. Provide a context snapshot helper in `reclaim/core/concurrency.py` that captures and restores all four thread-locals plus the active `contextvars.Context` inside every worker thread:

- `config.use_root` (`_root_ctx`)
- `events.routed` (`_route`)
- `engine.stoppable` (`_stop`)
- `browser.no_login_wait` (`_no_wait`)
- `retry._recorder` and `logs` thread-locals (for capture and structured logging inside worker threads)
- `contextvars.copy_context()` — isolate a fresh missed-file list per worker rather than sharing a mutable `engine._MISSED` list reference across concurrent tasks.

### Event Sink & Shared File Synchronization

- Wrap the top-level `EventSink` passed into `service._run_providers` with a `locked_sink` (`threading.Lock`) so concurrent threads emitting `ProgressEvent` items never interleave UI updates, terminal output, or `LogRenderer` lines.
- Protect `manifest.record_check` read-modify-writes to `.reclaim_checks.json` with a module-level `_checks_lock = threading.Lock()` so finishing concurrent providers cannot clobber each other's timestamps.
- `locks._held` and `logs._handler` are already guarded by module-level locks; keep those guards intact when running providers concurrently.
- Snapshot per-run `config` settings (for example `kimi_region` instead of calling `config.load()` inside `kimi.base_url()` on every request) so worker threads never re-read `.reclaim.json` per HTTP call.

---

## Component 4 — Bounded Per-Provider Concurrency, Adaptive `429` Backoff & Pipelined Disk Writer

**Files:** `reclaim/core/engine.py`, `reclaim/core/retry.py`

### `AdaptiveLimiter` & Per-Provider Concurrency Caps

- Default per-provider concurrent chat download caps:
  - **`3` workers:** `chatgpt`, `googleaistudio`, `deepseek`, `kimi`
  - **`2` workers:** `claude`, `googlegemini`
  - **`1` worker:** local file providers (`antigravity`, `claudecode`, `codex`)
- Pace **request start timestamps** by at least `provider.pace` seconds across sibling workers of the same provider (using a shared start-time gate) rather than sleeping after each finished download + disk write.

### Coordinated HTTP `429` Backoff

- Add a lightweight optional context-local rate-limit hook in `retry.send()`:
  - When any worker receives HTTP `429`, notify the provider's `AdaptiveLimiter`.
  - The limiter sets a shared cooldown until `time.monotonic() + rate_limit_wait(...)` so sibling workers pause immediately instead of sending more requests into a rate limit, and keeps `retry.send()` waits stop-aware without stacking duplicate sleeps on top of the limiter's cooldown.
  - Permanently reduce that provider's concurrency limit to `1` and double its minimum start spacing (`pace`) for the remainder of the run.

### Per-Provider Pipelined Background Save Queue

- Inside `engine.download`, separate network fetching (`provider.fetch`) from database persistence (`manifest.save_chat`) using a dedicated 1-worker `ThreadPoolExecutor` per provider:
  - Fetch workers return downloaded `(ref, got, missing)` results into the save queue without holding up the next HTTP fetch.
  - Guard `SyncState` mutations and reads with a `threading.RLock`, and compute `_missed_version` strictly on the save worker so fetch threads never race with `SyncState.mark` / `sync.save`.
  - The single save worker per provider runs `save_chat` (`writer.write_chat`, optional gzip compression of `raw.json.gz`, and `SyncState.mark` / `sync.save`) strictly sequentially.
  - **Why 1 save worker per provider:** Folder collision resolution (`writer._chat_folder`), `writer.retire_previous`, and `.last_sync_<provider>.json` atomic updates stay 100% deterministic and race-free while overlapping CPU/disk compression with network latency.
  - Drain queued writes cleanly on normal completion or user Stop before calling `sync.save()` and `finish_run`.

---

## Component 5 — Intra-Chat Media Concurrency, Project Listings & Provider Thread-Safety

**Files:** `reclaim/providers/chatgpt.py`, `reclaim/providers/googleaistudio.py`, `reclaim/providers/claude.py`, `reclaim/providers/deepseek.py`, `reclaim/providers/kimi.py`, `reclaim/providers/googlegemini.py`

- **Parallel attachment/media fetches (`up to 4` per chat):**
  - Materialize attachment/image bytes concurrently using bounded worker futures, preserving exact original turn and attachment index ordering.
  - Give each media worker its own missed-file list (merged deterministically after joining futures, never sharing a mutable `engine._MISSED` list via `contextvars.copy_context()`), and propagate `retry._recorder` and `logs` thread-locals into media workers.
  - Applies to `chatgpt._add_files`, `googleaistudio.DriveClient` (`metadata` + `fetch`), `claude.fetch_conversation`, `deepseek.materialize_attachments`, and `kimi._materialize_images`.
- **ChatGPT Project listing concurrency:**
  - Fetch `list_project_conversations` for up to `3` ChatGPT Projects concurrently inside `chatgpt.list_all_conversations`, then apply deterministic project-first deduplication so chats inside projects keep their project folder metadata.
  - Guard `chatgpt` `s.project_names` updates with a lock (or populate strictly after joining project-listing futures) so concurrent workers cannot race on the dict.
  - In `chatgpt._GET_JS`, cache an in-flight `window.__reclaimAccountPromise` instead of racing multiple `/backend-api/accounts/check/...` calls when concurrent workers share the tab on first request.
- **Provider state safety:**
  - Protect `googleaistudio.DriveClient.token()` refresh with a `threading.Lock()` so parallel Drive attachment fetches never issue duplicate `GenerateAccessToken` RPCs or clobber `_token`.
  - Run AI Studio's rare `intercept_rpc` / `extract_dom_fallback` page navigation fallback in a temporary secondary tab (`s.page.context.new_page()`) closed in `finally`, keeping the primary `s.page` and `window.__msRpc` undisturbed for sibling workers.
  - Replace non-atomic `s.reqid += 1` increments in `googlegemini.py` with `itertools.count(100000)` (`next(s.reqid)`).

---

## Component 6 — Desktop GUI & CLI Parallel Progress

**Files:** `reclaim/gui/runs.py`, `reclaim/core/render.py`

### Monotonic GUI Progress Bar

- Replace sequential `_provider_index` progress math in `Runs._show_progress` with a per-provider completion map (`dict[str, float]` mapping each active provider from `0.0` through `completed / total` to `1.0`).
- Report overall progress as `sum(provider_progress.values()) / provider_count`, monotonically clamped so out-of-order chats and overlapping providers always advance the progress bar smoothly.
- Track per-provider active status/latest chat lines in `Runs._show_status_line` rather than overwriting with stale sequential assumptions.
- Coalesce/throttle `page.update()` calls inside `Runs.event()` to at most `15–20 Hz` (flushing immediately on terminal/state-transition events such as `login_needed`, `error`, `provider_completed`, and `run_completed`) so high-throughput parallel events never flood the Flet UI loop.

### Provider-Scoped Login Banner

- Track active login requests in `_login_providers: dict[str, str]` inside `Runs._show_login`.
- Add on `login_needed`, remove by provider on `logged_in` / `provider_completed` / `error` / `stopped`, and clear all on `run_completed`.
- Keep `self.login_banner.visible = bool(self._login_providers)` so a fast background provider finishing (such as a local coding agent) never hides an active browser sign-in prompt for another provider.

### Disambiguated Multi-Provider CLI Output

- Preserve single-provider `TerminalRenderer` output formatting verbatim (`headers=False`).
- Guard `TerminalRenderer.__call__` with a print lock and prefix concurrent multi-provider output lines (`[provider] ...`) when `headers=True` and more than one provider is active, avoiding interleaved `========== provider ==========` banners and ETA lines.

---

## Verification Checklist

1. **Automated Unit & Protocol Tests:**
   - Multi-tab async `BrowserContext` proxy concurrency test verifying overlapping `fetch()` / `request.get()` execution, `RequestProxy` / `ResponseProxy` (`response.body()`), `EventInfoProxy`, `ElementHandleProxy` / `JSHandleProxy`, `ContextProxy.new_cdp_session(page)` unwrapping, and event-listener non-deadlock (`tests/browser_protocols.py`).
   - Serialized `_login_gate` tests confirming queued providers run their `reopen`/reload hook before re-probing, defer background `new_page()` focus during sign-in, and minimize only when the last login completes.
   - `AdaptiveLimiter` tests verifying `429` cooldown propagation without compounded `retry.send()` waits, concurrency reduction to `1`, doubled `pace`, and stop-aware cancellation.
   - Thread-context propagation tests covering `config.use_root`, `events.routed`, `engine.stoppable`, `browser.no_login_wait`, `retry._recorder`, `logs` thread-locals, and isolated per-worker `engine._MISSED` lists.
   - Stress tests confirming `SyncState` `RLock` safety, race-free duplicate chat-title folder naming, `.reclaim_checks.json` concurrent updates, and GUI monotonic progress / scoped login banner / throttled `page.update()` behavior.
2. **Repository Quality Gates:**
   - `.venv/Scripts/python.exe -W error::ResourceWarning -m unittest discover -s tests -q`
   - `.venv/Scripts/python.exe -m unittest discover -s tests -p browser_protocols.py`
   - `.venv/Scripts/ruff.exe check reclaim tests scripts flet_integration` (`C901 <= 12`)
   - `.venv/Scripts/pyright.exe --pythonpath .venv/Scripts/python.exe reclaim tests scripts flet_integration`
   - `.venv/Scripts/uv.exe lock --check`
3. **Packaged App Verification:**
   - Package Windows zip via `scripts/pack_desktop.py` and verify startup with `scripts/smoke_desktop.py`.
