#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Отладка: что видит браузер на странице входа uchi.ru."""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://uchi.ru"
HERE = Path(__file__).resolve().parent
TARGET = f"{BASE}/profile/students/"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="ru-RU")
    page = ctx.new_page()
    page.on("console", lambda m: print("CONSOLE:", m.type, m.text[:120]))
    page.on("requestfailed", lambda r: print("REQFAIL:", r.url[:120], r.failure))

    t0 = time.time()
    page.goto(f"{BASE}/?next={TARGET}", wait_until="domcontentloaded", timeout=60000)
    print("goto занял %.1f c, url=%s" % (time.time() - t0, page.url))

    for i in range(12):
        page.wait_for_timeout(1000)
        n = page.locator('input[name="login"]').count()
        ready = page.evaluate("document.readyState")
        print("t=%2ds ready=%s login_inputs=%d url=%s" % (i + 1, ready, n, page.url[:80]))
        if n:
            break

    page.screenshot(path=str(HERE / "shots" / "debug-login.png"))
    print("скриншот: shots/debug-login.png")
    html = page.content()
    print("длина HTML:", len(html))
    print("есть 'ВОЙТИ':", "ВОЙТИ" in html, "| есть input:", "<input" in html)
    # показать все input на странице
    inputs = page.evaluate(
        "Array.from(document.querySelectorAll('input')).map(i => "
        "{n: i.name, t: i.type, ph: i.placeholder, vis: !!i.offsetParent})"
    )
    print("inputs:", inputs)
    browser.close()
