"""User-visible GUI behavior through Flet's device tester."""

import asyncio

import flet.testing as ftt


async def test_opens_and_shows_grouped_sources_and_navigation(flet_app: ftt.FletTestApp):
    tester = flet_app.tester
    await tester.pump_and_settle()
    for nav_key in ('nav-sync', 'nav-database', 'nav-settings', 'nav-diagnostics'):
        assert (await tester.find_by_key(nav_key)).count == 1
    for provider in ('chatgpt', 'claude', 'googlegemini', 'googleaistudio',
                     'deepseek', 'kimi', 'antigravity', 'claudecode', 'codex'):
        assert (await tester.find_by_key(f'provider-{provider}')).count == 1
    # main.py points Antigravity, Claude Code and Codex at folders that do not exist.
    assert (await tester.find_by_text('Not detected on this computer')).count == 3
    assert (await tester.find_by_text('0 chats in the database')).count == 1


async def test_toggle_source_sync_all_and_preview(flet_app: ftt.FletTestApp):
    tester = flet_app.tester
    await tester.pump_and_settle()
    # Turning Kimi off directly on Sync persists and excludes it from Sync all.
    await tester.tap(await tester.find_by_key('provider-kimi'))
    await tester.pump_and_settle()
    await tester.tap(await tester.find_by_key('sync-all'))
    await asyncio.sleep(0.5)
    await tester.pump_and_settle()
    assert (await tester.find_by_text(
        'Sync completed successfully · ChatGPT: ok, Claude: ok, Google Gemini: ok, '
        'Google AI Studio: ok, DeepSeek: ok')).count == 1
    await tester.tap(await tester.find_by_key('preview-changes'))
    await asyncio.sleep(0.5)
    await tester.pump_and_settle()
    assert (await tester.find_by_text('Synced — no new or changed chats')).count == 6


async def test_navigate_database(flet_app: ftt.FletTestApp):
    tester = flet_app.tester
    await tester.pump_and_settle()
    await tester.tap(await tester.find_by_key('nav-database'))
    await asyncio.sleep(0.2)
    await tester.pump_and_settle()
    assert (await tester.find_by_key('archive-path')).count == 1
    assert (await tester.find_by_key('database-section-tabs')).count == 1


async def test_navigate_settings(flet_app: ftt.FletTestApp):
    tester = flet_app.tester
    await tester.pump_and_settle()
    await tester.tap(await tester.find_by_key('nav-settings'))
    await tester.pump_and_settle()
    assert (await tester.find_by_key('settings-archive')).count == 1
    assert (await tester.find_by_key('settings-theme')).count == 1
    assert (await tester.find_by_key('save-settings')).count == 1


async def test_navigate_diagnostics(flet_app: ftt.FletTestApp):
    tester = flet_app.tester
    await tester.pump_and_settle()
    await tester.tap(await tester.find_by_key('nav-diagnostics'))
    await asyncio.sleep(0.2)
    await tester.pump_and_settle()
    assert (await tester.find_by_key('diagnostics-live')).count == 1
    assert (await tester.find_by_key('diagnostics-copy')).count == 1
    # Progress and results of a run stay in sight here, as on every screen.
    assert (await tester.find_by_key('activity-bar')).count == 1
