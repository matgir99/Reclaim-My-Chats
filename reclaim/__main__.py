"""ReclaimMyChats unified CLI.

Usage:
  reclaim <provider> [TITLE] [options]     update: new + changed chats only
  reclaim <provider> --rebuild [options]   everything, freshly (overwrite)
  reclaim <provider> "latex"               chats whose title contains "latex"
  reclaim <provider> --url URL             one exact chat
  reclaim <provider> --list [TITLE]        print chat titles, no download
  reclaim <provider> --log [options]       verbose progress + timings
  reclaim <provider> --dry-run [options]   preview what would be fetched
  reclaim status [-o DIR]                  offline database overview
  reclaim init [DIR]                       create a database (default: the configured folder)
  reclaim doctor [--live]                  check settings, database, locks, browser, logins
  reclaim install-browser                  download Chromium when no Chrome is installed
  reclaim capture <provider> URL [-o FILE] record one chat's sanitized responses
  reclaim tidy [--apply] [-o DIR]          preview or retire duplicate chat folders
  reclaim unlock                           remove a lock left by a run that has ended
  reclaim gui                              launch the desktop application
  reclaim all [options]                    update every provider, in order
  reclaim all --rebuild                    rebuild all providers
  reclaim --version                        print version
  reclaim import kept VAULT [--providers kimi,claude] [-o DIR]
  reclaim import chatgpt EXPORT.zip [-o DIR]
  reclaim import scrapemychats EXPORT_DIR [-o DIR]
  reclaim parse  googleaistudio --from-folder DIR [--titles MAP.json] [-o DIR]
  reclaim export haevn-md . chats.zip

Providers: googleaistudio, deepseek, kimi, chatgpt, claude, googlegemini,
antigravity, claudecode, codex (all = every provider). Common options: --skip N, --limit N, --dry-run,
--no-raw, -o/--output-dir.
Output has exactly two levels: default = essential info + summary only;
--log = full per-chat log + progress/ETA (failures always print).

Examples:
  reclaim googleaistudio                  # update AI Studio (new + changed)
  reclaim all --rebuild                   # fetch everything again, all providers
  reclaim deepseek "latex"                # re-fetch chats with "latex" in title
  reclaim kimi --list                     # print chat titles, no download
  reclaim chatgpt --dry-run               # preview, nothing downloaded
  reclaim claude --dry-run                # preview Claude, nothing downloaded
  reclaim googlegemini --list             # list Gemini chat titles
  reclaim antigravity                     # Antigravity conversations on this computer
  reclaim claudecode                      # Claude Code sessions on this computer
  reclaim codex                           # Codex threads on this computer
  reclaim status                          # offline database overview
"""

from __future__ import annotations

import contextlib
import importlib
import io
import sys

PROVIDERS = {
    'googleaistudio': 'reclaim.providers.googleaistudio',
    'deepseek': 'reclaim.providers.deepseek',
    'kimi': 'reclaim.providers.kimi',
    'chatgpt': 'reclaim.providers.chatgpt',
    'claude': 'reclaim.providers.claude',
    'googlegemini': 'reclaim.providers.googlegemini',
    'antigravity': 'reclaim.providers.antigravity',
    'claudecode': 'reclaim.providers.claudecode',
    'codex': 'reclaim.providers.codex',
}
ALL_PROVIDERS = list(PROVIDERS)
PARSERS = {
    'googleaistudio': 'reclaim.providers.aistudio_files',
}
IMPORTERS = {
    'kept': 'reclaim.providers.kept_vault',
    'chatgpt': 'reclaim.providers.chatgpt_import',
    'scrapemychats': 'reclaim.providers.chatgpt_import',
}
EXPORTERS = {
    'haevn-md': 'reclaim.exporters.haevn_md',
}
# `reclaim <group> <name> ...` runs the named module's main(). The ChatGPT
# importer reads the name itself (chatgpt or scrapemychats); the others get
# only the arguments after it.
GROUPS = {'parse': PARSERS, 'import': IMPORTERS, 'export': EXPORTERS}
TAKES_NAME = {'reclaim.providers.chatgpt_import'}

USAGE = __doc__


def _run_all(rest: list[str]) -> int:
    """Run every configured provider with the same args in ONE browser session.

    Providers are filtered by `.reclaim.json` (see core/config.py); skipped
    providers never open a browser window or wait for a login. A provider's
    failure is reported and the run continues with the next.
    """
    if rest and rest[0] in ('-h', '--help'):
        print(USAGE)
        return 0
    from .core import config, service
    service.provider_module(ALL_PROVIDERS[0]).parse_args(list(rest))
    root = config.default_root()
    chosen, skipped, unknown = config.selected_providers(root, ALL_PROVIDERS,
                                                         present=service.present)
    for prov in skipped:
        reason = (f'not in {config.CONFIG_NAME} providers' if service.present(prov)
                  else 'not found on this computer')
        print(f'  {prov}: skipped ({reason})')
    for prov in unknown:
        print(f'  warning: {config.CONFIG_NAME} lists unknown provider '
              f'"{prov}" (known: {", ".join(ALL_PROVIDERS)})')
    if not chosen:
        print('nothing to do — no providers selected')
        return 1

    summary = service.ArchiveController(root).run_cli(chosen, rest)
    print('\n===== summary =====')
    for prov, code in summary.codes:
        status = 'ok' if code == 0 else f'exit {code}'
        print(f'  {prov}: {status}')
    return summary.exit_code


def _run_single(name: str, rest: list[str]) -> int:
    """One provider through the shared controller, keeping its exit code."""
    from .core import config, service
    summary = service.ArchiveController(config.default_root()).run_cli([name], rest, headers=False)
    return summary.codes[0][1] if summary.codes else 2


def _init(rest: list[str]) -> int:
    import argparse
    from pathlib import Path
    from .core import config, database
    ap = argparse.ArgumentParser(
        prog='reclaim init',
        description='Create a database in DIR, or mark an existing one made by an earlier '
                    'version. Without DIR, use the configured database folder.')
    ap.add_argument('dir', nargs='?', help='folder for the database')
    args = ap.parse_args(rest)
    root = config.default_root()
    configured = config.archive_root(root)
    path = Path(args.dir).expanduser().resolve() if args.dir else configured
    before = database.inspect(path).kind
    if before == 'legacy':
        from .core import locks
        with locks.hold(path, 'update'):  # marking rewrites chat metadata
            database.init(path)
    else:
        database.init(path)
    print({'ready': f'{path} is already a Reclaim My Chats database.',
           'legacy': f'Marked the existing database in {path}.'}.get(
               before, f'Created a new database in {path}.'))
    if path != configured:
        print('To use it, choose it as the database folder in Settings, or set "archive" '
              f'in {config.CONFIG_NAME}.')
    return 0


def _unlock(rest: list[str]) -> int:
    import argparse
    from .core import config, locks
    ap = argparse.ArgumentParser(
        prog='reclaim unlock',
        description='Clear the locks of the database and the login data folder when the '
                    'run that set them is no longer running, for example after another '
                    'computer crashed. A lock of a run on this computer clears itself '
                    'when that run ends.')
    ap.parse_args(rest)
    root = config.default_root()
    code = 0
    for folder in (config.archive_root(root), config.profile_root(root)):
        holder = locks.read_holder(folder)
        if holder is None:
            print(f'{folder}: not locked')
        elif locks.held_here(folder):
            print(f'{folder}: in use by a run on this computer (process '
                  f'{holder.get("pid") or "unknown"}). Close it, then try again.')
            code = 1
        else:
            locks.remove(folder)
            print(f'{folder}: removed the lock held by {holder.get("host") or "an unknown computer"} '
                  f'since {holder.get("started") or "an unknown time"}')
    return code


def _hint(exc: Exception) -> str:
    from .core import database, locks
    if isinstance(exc, database.DatabaseError) and exc.kind in ('missing', 'empty'):
        return 'To create a new database there, run: reclaim init'
    if isinstance(exc, locks.LockedError) and exc.removable:
        return 'To remove the lock, run: reclaim unlock'
    return ''


def _configure_stdio() -> None:
    """Use UTF-8 for wrapped CLI streams so Unicode titles and dashes never garble on Windows."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            with contextlib.suppress(OSError, ValueError):
                stream.reconfigure(encoding='utf-8', errors='replace')


def main(argv=None):
    from .core import config, database, locks
    _configure_stdio()
    try:
        return _dispatch(argv)
    except (config.SettingsError, database.DatabaseError, locks.LockedError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        hint = _hint(exc)
        if hint:
            print(hint, file=sys.stderr)
        return 2


def _module_main(module: str, argv: list[str]) -> int:
    """Run a command implemented by another module (imported only when used)."""
    return importlib.import_module(module).main(argv)


def _version(_rest: list[str]) -> int:
    from importlib.metadata import PackageNotFoundError, version
    try:
        print(f'reclaim {version("reclaimmychats")}')
    except PackageNotFoundError:
        print('reclaim (dev, not installed)')
    return 0


def _gui(rest: list[str]) -> int:
    if rest:
        print('usage: reclaim gui')
        return 2
    from .gui import main as gui_main
    return gui_main()


def _capture(rest: list[str]) -> int:
    import argparse
    from pathlib import Path
    from .core import capture, config, service
    from .core.events import ProgressEvent
    from .core.render import TerminalRenderer, fanout
    ap = argparse.ArgumentParser(
        prog='reclaim capture',
        description='Record one chat’s provider responses with the chat’s text replaced, '
                    'for a bug report or test fixture.')
    ap.add_argument('provider', choices=[p for p in ALL_PROVIDERS if service.uses_browser(p)],
                    help='provider that owns the chat')
    ap.add_argument('url', help='URL of the chat to capture')
    ap.add_argument('-o', '--output', metavar='FILE',
                    help='where to save the capture (default: captures/<provider>-<time>.json)')
    args = ap.parse_args(rest)
    root = config.default_root()
    target = (Path(args.output).expanduser().resolve() if args.output
              else capture.default_path(root, args.provider))
    events: list[ProgressEvent] = []
    summary = service.ArchiveController(root).capture(
        args.provider, args.url,
        sink=fanout(events.append, TerminalRenderer(sys.stdout)),
        destination=target)
    if summary.exit_code != 0:
        return 2
    if not any(e.kind == 'captured' for e in events):
        print(f'Saved capture: {target}')
    print('Open the file and check that nothing private remains before sharing it.')
    return 0


def _install_browser(rest: list[str]) -> int:
    import argparse
    from .core import browser, chromium, config, service
    from .core.render import TerminalRenderer
    ap = argparse.ArgumentParser(
        prog='reclaim install-browser',
        description=f'Download the Chromium this version uses ({chromium.SIZE}), for a '
                    'computer without a usable Chrome or Chromium. It is saved in the '
                    'Playwright browser folder; other browsers there are kept.')
    ap.parse_args(rest)
    try:
        path = service.ArchiveController(config.default_root()).install_browser(
            TerminalRenderer(sys.stdout))
    except browser.BrowserUnavailableError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return 0 if path else 130


COMMANDS = {
    '--version': _version,
    'install-browser': _install_browser,
    'all': _run_all,
    'init': _init,
    'unlock': _unlock,
    'gui': _gui,
    'doctor': lambda rest: _module_main('reclaim.core.doctor', rest),
    'capture': _capture,
    'tidy': lambda rest: _module_main('reclaim.core.tidy', rest),
    'status': lambda rest: _module_main('reclaim.core.status', rest),
}


def _dispatch(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ('-h', '--help'):
        print(USAGE)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd in PROVIDERS:
        return _run_single(cmd, rest)
    if cmd in COMMANDS:
        return COMMANDS[cmd](rest)
    group = GROUPS.get(cmd, {})
    if rest and rest[0] in group:
        module = group[rest[0]]
        return _module_main(module, rest if module in TAKES_NAME else rest[1:])
    print(f'unknown command: {" ".join(argv)}\n')
    print(USAGE)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
