#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Отладка: что за промо-страница и как её закрыть."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://uchi.ru"
HERE = Path(__file__).resolve().parent
SESSION = HERE / "session.json"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    kw = {"viewport": {"width": 1280, "height": 900}, "locale": "ru-RU"}
    if SESSION.exists():
        kw["storage_state"] = str(SESSION)
    page = browser.new_context(**kw).new_page()

    page.goto(f"{BASE}/profile/students/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(15000)
    print("url:", page.url)
    print("ready:", page.evaluate("document.readyState"))

    info = page.evaluate("""() => {
      const out = {text: document.body.innerText.slice(0, 600), els: []};
      const sel = 'button, [role=button], a[href], [class*=close], [class*=Close], [class*=cross]';
      for (const e of Array.from(document.querySelectorAll(sel))) {
        const t = (e.innerText || e.value || '').trim().replace(/\\s+/g, ' ').slice(0, 30);
        const r = e.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) continue;
        out.els.push({t, tag: e.tagName, cls: (e.className||'').toString().slice(0,40),
                      href: e.getAttribute('href') || '', x: Math.round(r.x), y: Math.round(r.y)});
      }
      return out;
    }""")
    print("\n=== текст промо ===")
    print(info["text"])
    print("\n=== элементы (%d) ===" % len(info["els"]))
    for e in info["els"][:40]:
        print("  %-28s <%s> cls=%-30s href=%s @(%s,%s)" % (
            repr(e["t"])[:28], e["tag"], e["cls"], e["href"][:40], e["x"], e["y"]))

    page.screenshot(path=str(HERE / "shots" / "debug-promo.png"))
    print("\nскриншот: shots/debug-promo.png")
    browser.close()
