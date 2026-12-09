#!/usr/bin/env python3
"""Screenshots of the real window, without opening it on the desktop.

Serves the window as a local web page (Flet's web view; no browser tab is
opened) and photographs it with headless Chromium at a few sizes. Use a
throwaway home so nothing real is touched:

    uv run --no-sync --with flet-web==1.1.3 python scripts/window_screenshots.py \\
        --home /tmp/reclaim-shots/home --out /tmp/reclaim-shots

Unit tests check the window's controls, not its layout: a control Flutter
cannot lay out is drawn as a grey box, which only a picture shows.
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

SIZES = ((1200, 900), (800, 720))
_SERVE = ('import sys, webbrowser, flet as ft\n'
          'webbrowser.open = lambda *a, **k: True\n'
          'from reclaim import gui\n'
          'ft.run(gui.app, view=ft.AppView.WEB_BROWSER, port=int(sys.argv[1]))\n')


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _wait_for(url: str, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=2):  # noqa: S310 - our own local server
                return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f'the window did not start at {url}')


def shoot(url: str, out: Path, sizes=SIZES, settle: float = 10.0) -> list[Path]:
    from playwright.sync_api import sync_playwright
    saved = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in sizes:
            page = browser.new_page(viewport={'width': width, 'height': height})
            page.goto(url)
            time.sleep(settle)  # Flutter draws after the page has loaded
            path = out / f'window-{width}x{height}.png'
            page.screenshot(path=str(path))
            saved.append(path)
            page.close()
        browser.close()
    return saved


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Screenshots of the real window, without opening it on the desktop.')
    ap.add_argument('--home', required=True, help='RECLAIM_HOME for the window (a throwaway one)')
    ap.add_argument('--out', required=True, help='folder for the PNG files')
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    Path(args.home).mkdir(parents=True, exist_ok=True)
    port = _free_port()
    env = {**os.environ, 'RECLAIM_HOME': args.home, 'RECLAIM_NO_UPDATE_CHECK': '1',
           'BROWSER': 'true'}  # Python's webbrowser runs `true`: no tab opens
    server = subprocess.Popen([sys.executable, '-c', _SERVE, str(port)], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_for(f'http://127.0.0.1:{port}/', 120)
        for path in shoot(f'http://127.0.0.1:{port}/', out):
            print(path)
    finally:
        server.terminate()
        server.wait(timeout=10)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
