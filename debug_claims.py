#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Отладка: работает ли селектор кнопок наград на профиле."""
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://uchi.ru"
HERE = Path(__file__).resolve().parent
SESSION = HERE / "session.json"

TEXTS = ["Забрать", "Получить", "Забрать подарок", "Забрать бонус", "Хочу", "За яйцами!"]
SEL = ", ".join(
    f'button:has-text("{t}"), div.button:has-text("{t}"), [role="button"]:has-text("{t}")'
    for t in TEXTS
)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    kw = {"viewport": {"width": 1280, "height": 900}, "locale": "ru-RU"}
    if SESSION.exists():
        kw["storage_state"] = str(SESSION)
    page = browser.new_context(**kw).new_page()

    page.goto(f"{BASE}/profile/students/", wait_until="domcontentloaded", timeout=60000)

    t0 = time.time()
    try:
        page.wait_for_selector('a[href*="/next_card"], button:has-text("Решать")',
                               timeout=40000, state="visible")
        print("профиль готов за %.1f c" % (time.time() - t0))
    except Exception as e:
        print("маркер профиля НЕ найден:", str(e)[:200])

    page.wait_for_timeout(8000)
    print("url:", page.url)

    #1: общий селектор
    t0 = time.time()
    try:
        page.wait_for_selector(SEL, timeout=8000, state="visible")
        print("ОБЩИЙ селектор найден за %.1f c" % (time.time() - t0))
    except Exception as e:
        print("ОБЩИЙ селектор: ИСКЛЮЧЕНИЕ за %.1f c -> %s" % (time.time() - t0, str(e)[:300]))

    #2: по одному
    for t in TEXTS:
        s1 = f'button:has-text("{t}")'
        try:
            n = page.locator(s1).count()
            vis = page.locator(s1).first.is_visible(timeout=800) if n else False
        except Exception as e:
            n, vis = "ERR", str(e)[:80]
        print("  %-20s count=%s visible=%s" % (t, n, vis))

    #3: вообще какие кнопки есть прямо сейчас
    btns = page.evaluate("""() => Array.from(document.querySelectorAll('button'))
        .map(b => (b.innerText||'').trim().replace(/\\s+/g,' '))
        .filter(t => t && t.length < 30).slice(0, 40)""")
    print("\nтекущие кнопки:", btns)

    page.screenshot(path=str(HERE / "shots" / "debug-claims.png"))
    print("скриншот: shots/debug-claims.png")
    browser.close()
