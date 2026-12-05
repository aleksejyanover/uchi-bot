#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Отладка: какие кнопки реально есть на профиле uchi.ru."""
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://uchi.ru"
HERE = Path(__file__).resolve().parent
SESSION = HERE / "session.json"
CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    kw = {"viewport": {"width": 1280, "height": 900}, "locale": "ru-RU"}
    if SESSION.exists():
        kw["storage_state"] = str(SESSION)
    page = browser.new_context(**kw).new_page()

    page.goto(f"{BASE}/profile/students/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(6000)
    print("url:", page.url)

    if page.locator('input[name="login"]').count():
        print("!! не залогинен — нужен вход")
        browser.close()
        raise SystemExit(1)

    # все видимые интерактивные элементы с текстом
    data = page.evaluate("""() => {
      const els = Array.from(document.querySelectorAll(
        'button, [role="button"], a, input[type=submit], div[class*="button"], span[class*="button"]'
      ));
      const out = [];
      for (const e of els) {
        const t = (e.innerText || e.value || '').trim().replace(/\\s+/g, ' ');
        if (!t || t.length > 40) continue;
        const r = e.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) continue;
        out.push({t, tag: e.tagName, cls: (e.className || '').toString().slice(0, 50)});
      }
      return out;
    }""")
    print("\n=== видимые кнопки/ссылки (%d) ===" % len(data))
    seen = set()
    for d in data:
        key = d["t"]
        if key in seen:
            continue
        seen.add(key)
        print("  %-32s <%s> %s" % (repr(d["t"])[:32], d["tag"], d["cls"][:45]))

    # отдельно: есть ли искомые тексты
    for probe in ["Забрать", "Хочу", "За яйцами", "Копать", "В магазин", "Решать", "Получить"]:
        n = page.locator(f'text="{probe}"').count()
        print("probe %-12s -> %d" % (probe, n))

    page.screenshot(path=str(HERE / "shots" / "debug-profile.png"))
    print("\nскриншот: shots/debug-profile.png")
    browser.close()
