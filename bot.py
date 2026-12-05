#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ежедневный бот для uchi.ru.

Что делает:
  1. Заходит в аккаунт (логин/пароль из config.json, сессия сохраняется в session.json).
  2. Забирает ежедневные награды: подарки, яйца, бонусы, бесплатные алмазы.
  3. Решает карточки: до 10 карточек в каждом уроке (cards_per_lesson).
     Верный ответ ищется прямо в DOM карточки (атрибут data-right) — без ИИ.
  4. После каждой карточки забирает награду (+кирки) и, при включённом dig, копает.

Запуск:  python3 bot.py [--max-cards N] [--headless] [--rewards-only]
"""

import argparse
import datetime as dt
import json
import logging
import random
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://uchi.ru"
HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
SESSION_PATH = HERE / "session.json"
LOG_DIR = HERE / "logs"
SHOT_DIR = HERE / "shots"

# Кнопки, которые жмём «в лоб» по тексту
START_BTNS = ["Старт", "Начать", "Начать решать"]
NEXT_BTNS = ["Я понял", "Дальше", "Понятно", "Готово", "Продолжить"]
CLAIM_BTNS = ["Забрать", "Получить", "Забрать подарок", "Забрать бонус", "Хочу", "За яйцами!"]

# Селекторы «вариантов ответа», когда data-right нет
VARIANT_SEL = (
    '[data-correct="true"], [data-right="true"], [aria-correct="true"], '
    ".correct, [class*='correct'], [class*='is-right']"
)
CHOICE_SEL = (
    ".variant, .option, [class*='variant'], [class*='answer-option'], "
    "[class*='answer_option'], [class*='choice']"
)

# Полная цепочка событий мыши — по ней реагируют обработчики карточек
JS_FIRE = """
(el) => {
  const opts = {bubbles: true, cancelable: true, view: window};
  for (const type of ['pointerdown','mousedown','pointerup','mouseup','click']) {
    try {
      const E = (type.startsWith('pointer') && window.PointerEvent) ? PointerEvent : MouseEvent;
      el.dispatchEvent(new E(type, opts));
    } catch (e) {}
  }
  return true;
}
"""

log = logging.getLogger("uchi")

# Общий флаг остановки: панель управления выставляет STOP["v"] = True,
# чтобы прервать текущее решение (проверяется в solve_loop и solve_card).
STOP = {"v": False}


# --------------------------------------------------------------------------- #
#  Общие утилиты
# --------------------------------------------------------------------------- #
def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    SHOT_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    fh = logging.FileHandler(LOG_DIR / f"bot-{dt.date.today().isoformat()}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def wait(page, ms: int = 800) -> None:
    try:
        page.wait_for_timeout(ms)
    except Exception:
        pass


def shot(page, name: str) -> None:
    try:
        ts = dt.datetime.now().strftime("%H%M%S")
        page.screenshot(path=str(SHOT_DIR / f"{ts}-{name}.png"), full_page=False)
    except Exception:
        pass


def js_fire(page, selector: str) -> bool:
    """Отправляет полную цепочку событий мыши на первый элемент по селектору."""
    try:
        loc = page.locator(selector)
        n = loc.count()
        for i in range(min(n, 6)):
            el = loc.nth(i)
            try:
                if not el.is_visible(timeout=200):
                    continue
                el.evaluate(JS_FIRE)
                return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def click_by_text(page, texts, timeout: int = 600) -> bool:
    """Кликает первое видимое совпадение по тексту (кнопки, div.button, ссылки)."""
    for t in texts:
        sel = (
            f'button:has-text("{t}"), div.button:has-text("{t}"), '
            f'[role="button"]:has-text("{t}"), a:has-text("{t}"), '
            f'input[type="submit"][value*="{t}"]'
        )
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=timeout):
                loc.click(timeout=timeout)
                log.info("клик: %r", t)
                return True
        except Exception:
            continue
    return False


def js_click_by_text(page, texts) -> bool:
    """Фолбэк: клик по тексту через эмуляцию событий (когда обычный клик не проходит)."""
    for t in texts:
        sel = (
            f'button:has-text("{t}"), div.button:has-text("{t}"), '
            f'[role="button"]:has-text("{t}"), a:has-text("{t}")'
        )
        if js_fire(page, sel):
            log.info("js-клик: %r", t)
            return True
    return False


def click_data_right(page) -> bool:
    """Верный вариант прямо в DOM (механика карточек uchi.ru)."""
    sel = '[data-right="true"], [data-correct="true"], [aria-correct="true"]'
    try:
        loc = page.locator(sel)
        if loc.count() == 0:
            return False
    except Exception:
        return False
    if js_fire(page, sel):
        log.info("клик по верному варианту")
        return True
    return False


def accept_cookies(page) -> None:
    try:
        bar = page.locator("text=Учи.ру использует Ваши cookie")
        if bar.count() and bar.first.is_visible(timeout=400):
            page.locator('a:has-text("ОК"), button:has-text("ОК")').first.click(timeout=1000)
            log.info("приняты cookie")
    except Exception:
        pass


def close_modals(page) -> None:
    """Закрывает всплывашки: Escape + крестик/«Закрыть»."""
    for _ in range(3):
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        wait(page, 300)
        try:
            close = page.locator('[class*="close"]:not(html):not(body), button:has-text("Закрыть")')
            clicked = False
            for i in range(min(close.count(), 4)):
                el = close.nth(i)
                if el.is_visible(timeout=300):
                    el.click(timeout=600)
                    clicked = True
                    wait(page, 400)
                    break
            if not clicked:
                return
        except Exception:
            return


def _sel_by_text(texts) -> str:
    return ", ".join(
        f'button:has-text("{t}"), div.button:has-text("{t}"), [role="button"]:has-text("{t}")'
        for t in texts
    )


def sweep_claims(page, loop: bool = False, wait_ms: int = 10000) -> int:
    """Жмёт все доступные кнопки-награды. Возвращает число кликов."""
    got = 0
    # кнопки появляются не сразу — подождём первое совпадение
    if wait_ms:
        try:
            page.wait_for_selector(_sel_by_text(CLAIM_BTNS), timeout=wait_ms, state="visible")
        except Exception:
            pass
    try:
        n = page.locator(_sel_by_text(CLAIM_BTNS)).count()
        log.info("совпадений кнопок наград: %d", n)
    except Exception:
        pass
    for t in CLAIM_BTNS:
        guard = 0
        while guard < 4:
            guard += 1
            try:
                loc = page.locator(_sel_by_text([t])).first
                if not loc.is_visible(timeout=400):
                    break
                loc.click(timeout=900)
                got += 1
                log.info("награда: %r", t)
                wait(page, 700)
                if not loop:
                    break
            except Exception:
                break
    if got:
        close_modals(page)
    else:
        log.info("кнопок наград не найдено (возможно, уже забраны)")
    return got


# --------------------------------------------------------------------------- #
#  Вход
# --------------------------------------------------------------------------- #
def on_profile(page) -> bool:
    """Мы на профиле? Сравниваем ПУТЬ, т.к. в query может быть ?next=.../profile/students."""
    try:
        from urllib.parse import urlparse
        return urlparse(page.url).path.startswith("/profile/students")
    except Exception:
        return False


def skip_promo(page) -> bool:
    """Закрывает промо/попап, который сайт показывает после входа."""
    clicked = False
    for t in ["Продолжить", "Не сейчас", "Пропустить", "Закрыть", "Далее", "Понятно", "Начать"]:
        if click_by_text(page, [t], timeout=500):
            clicked = True
            wait(page, 1200)
            break
    if not clicked:
        try:
            close = page.locator('[class*="close"]')
            for i in range(min(close.count(), 5)):
                el = close.nth(i)
                if el.is_visible(timeout=300):
                    el.click(timeout=700)
                    clicked = True
                    wait(page, 1000)
                    break
        except Exception:
            pass
    return clicked


def go_profile(page, attempts: int = 3) -> bool:
    """Открывает профиль и ждёт полной отрисовки (сайт грузится медленно,
    а иногда сначала показывает промо-страницу)."""
    target = f"{BASE}/profile/students/"
    marker = 'a[href*="/next_card"], button:has-text("Решать"), button:has-text("Хочу")'
    for i in range(attempts):
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            log.warning("goto профиль (попытка %d): %s", i + 1, e)
        for _ in range(10):
            wait(page, 3000)
            if not on_profile(page):
                skip_promo(page)
                continue
            try:
                if page.locator(marker).count() > 0:
                    accept_cookies(page)
                    log.info("профиль загружен (попытка %d)", i + 1)
                    return True
                if len(page.evaluate("document.body.innerText") or "") > 2500:
                    accept_cookies(page)
                    log.info("профиль загружен по тексту (попытка %d)", i + 1)
                    return True
            except Exception:
                pass
        log.warning("профиль не отрисовался, url=%s — повтор", page.url)
    return False


def ensure_login(page, cfg: dict) -> bool:
    target = f"{BASE}/profile/students/"

    # 1) пробуем сохранённую сессию
    if SESSION_PATH.exists():
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=60000)
            wait(page, 2500)
            if on_profile(page) and page.locator('input[name="login"]').count() == 0:
                log.info("вход по сохранённой сессии")
                accept_cookies(page)
                return True
        except Exception as e:
            log.warning("сессия не подошла: %s", e)

    # 2) логин/пароль
    try:
        page.goto(f"{BASE}/?next={target}", wait_until="domcontentloaded", timeout=60000)
        # ждём форму с большим запасом (сеть может быть медленной)
        form_ok = False
        for attempt in range(2):
            try:
                page.wait_for_selector('input[name="login"]', timeout=30000)
                page.wait_for_selector('input[name="password"]', timeout=15000)
                form_ok = True
                break
            except Exception as e:
                log.warning("форма входа не появилась (попытка %d): %s", attempt + 1, e)
                try:
                    page.reload(wait_until="domcontentloaded", timeout=60000)
                except Exception:
                    pass
        if not form_ok:
            log.error("форма входа не найдена, url=%s", page.url)
            shot(page, "login-noform")
            return False

        page.fill('input[name="login"]', str(cfg["login"]), timeout=15000)
        page.fill('input[name="password"]', str(cfg["password"]), timeout=15000)
        wait(page, 500)
        if not click_by_text(page, ["ВОЙТИ"], timeout=3000):
            if not js_click_by_text(page, ["ВОЙТИ"]):
                try:
                    page.locator('input[name="password"]').press("Enter")
                except Exception:
                    pass

        # после входа сайт может показать промо — обходим и идём в профиль
        wait(page, 6000)
        logged_in = False
        for _ in range(6):
            if on_profile(page) and page.locator('input[name="login"]').count() == 0:
                logged_in = True
                break
            skip_promo(page)
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                log.warning("goto профиль: %s", e)
            wait(page, 3000)

        if not logged_in:
            log.error("не удалось войти, url=%s", page.url)
            shot(page, "login-fail")
            return False
        log.info("вход выполнен, url=%s", page.url)
        accept_cookies(page)
        return True
    except Exception as e:
        log.error("ошибка входа: %s", e)
        shot(page, "login-error")
        return False


# --------------------------------------------------------------------------- #
#  Разведка: предметы и уроки
# --------------------------------------------------------------------------- #
def discover_subjects(page, cfg) -> list:
    if isinstance(cfg.get("subjects"), list) and cfg["subjects"]:
        return list(cfg["subjects"])
    found = set()
    try:
        if not go_profile(page):
            log.warning("профиль не открылся при разведке предметов")
        html = page.content()
        found.update(int(x) for x in re.findall(r"preferred_subject=(\d+)", html))
        found.update(int(x) for x in re.findall(r"subject_id=(\d+)", html))
        found.update(int(x) for x in re.findall(r"/study/(\d+)/", html))
    except Exception as e:
        log.warning("разведка предметов: %s", e)
    subjects = sorted(found) or [1, 2]
    log.info("предметы: %s", subjects)
    return subjects


def lesson_key(page) -> str:
    """Ключ урока: берём из back-link карточки (/study/1/lesson/190)."""
    for sel in ('a.back-link', 'a[href*="/lesson/"]'):
        try:
            loc = page.locator(sel)
            if loc.count() == 0:
                continue
            href = loc.first.get_attribute("href", timeout=800)
            if href:
                m = re.search(r"(study/\d+(?:/topic/\d+)?/lesson/\d+)", href)
                if m:
                    return m.group(1)
                if "/lesson/" in href:
                    return href
        except Exception:
            continue
    return "unknown"


# --------------------------------------------------------------------------- #
#  Решение карточки
# --------------------------------------------------------------------------- #
def card_done(page) -> bool:
    return "congrats" in page.url


def click_heuristic(page, budget: int) -> bool:
    """Запасные варианты, когда data-right нет (без ИИ)."""
    if budget <= 0:
        return False
    # явно помеченные «правильные» классы
    try:
        loc = page.locator(VARIANT_SEL)
        for i in range(min(loc.count(), 6)):
            el = loc.nth(i)
            if el.is_visible(timeout=300):
                el.click(timeout=900)
                log.info("эвристика: помеченный правильным элемент #%d", i)
                return True
    except Exception:
        pass
    # случайный вариант из списка ответов
    try:
        loc = page.locator(CHOICE_SEL)
        n = min(loc.count(), 8)
        if n:
            el = loc.nth(random.randrange(n))
            if el.is_visible(timeout=300):
                el.click(timeout=900)
                log.info("эвристика: случайный вариант из %d", n)
                return True
    except Exception:
        pass
    return False


def ai_attempt(page, cfg) -> bool:
    """ИИ-фолбэк: скриншот → модель отвечает, куда кликнуть. Включается в config.json."""
    ai = cfg.get("ai") or {}
    if not ai.get("enabled") or not ai.get("api_key"):
        return False
    try:
        import base64
        import urllib.request

        png = page.screenshot(type="png")
        b64 = base64.b64encode(png).decode()
        prompt = (
            "Это скриншот учебной карточки с ruchi-сайта uchi.ru. Нужно решить задание: "
            "выбрать правильный вариант ответа. Верни ТОЛЬКО JSON вида "
            '{"x": 640, "y": 450} — координаты центра элемента, по которому нужно кликнуть, '
            "в пикселях этого изображения (ширина ~1280, высота ~900). "
            "Если на картинке есть кнопка «Старт» — верни координаты её. "
            "Если взаимодействовать не с чем — верни {\"x\": 0, \"y\": 0}."
        )
        payload = {
            "model": ai.get("model") or "gpt-4o-mini",
            "max_tokens": 100,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                }
            ],
        }
        req = urllib.request.Request(
            str(ai.get("base_url") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {ai['api_key']}",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["choices"][0]["message"]["content"]
        m = re.search(r"\{[^{}]*\}", text)
        if not m:
            log.warning("ai: не понял ответ модели: %s", text[:120])
            return False
        coord = json.loads(m.group(0))
        x, y = int(coord.get("x", 0)), int(coord.get("y", 0))
        if x <= 0 or y <= 0:
            return False
        log.info("ai: клик по (%d, %d)", x, y)
        page.mouse.click(x, y)
        return True
    except Exception as e:
        log.warning("ai ошибка: %s", e)
        return False


def solve_card(page, cfg, card_url: str) -> bool:
    """Открывает карточку и доводит до конца. True — если дошли до поздравления."""
    try:
        page.goto(card_url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:
        log.warning("goto %s: %s", card_url, e)
        return False
    wait(page, 1500)
    accept_cookies(page)

    deadline = time.time() + float(cfg.get("per_card_timeout", 120))
    idle = 0
    heur = 6
    ai_left = 4
    log.info("решаем %s", card_url)

    while time.time() < deadline:
        if STOP.get("v"):
            log.info("остановка по команде пользователя")
            return False
        if card_done(page):
            log.info("карточка решена")
            return True

        acted = False
        if click_by_text(page, START_BTNS, timeout=500):
            wait(page, 1400)
            acted = True
        if click_data_right(page):
            wait(page, 1100)          # анимация проверки ~700 мс
            acted = True
        if click_by_text(page, NEXT_BTNS, timeout=500):
            wait(page, 900)
            acted = True
        if not acted and js_click_by_text(page, START_BTNS + NEXT_BTNS):
            wait(page, 1000)
            acted = True
        if not acted and click_heuristic(page, heur):
            heur -= 1
            wait(page, 1000)
            acted = True
        if not acted and ai_left > 0 and ai_attempt(page, cfg):
            ai_left -= 1
            wait(page, 1500)
            acted = True

        if acted:
            idle = 0
            continue

        idle += 1
        if idle in (10, 25, 45):
            shot(page, f"stuck-{idle}")
        if idle > 60:
            log.warning("карточка зависла, пропускаем %s", card_url)
            shot(page, "stuck-final")
            return False
        wait(page, 500)

    ok = card_done(page)
    if not ok:
        log.warning("таймаут карточки %s", card_url)
        shot(page, "timeout")
    return ok


def handle_congrats(page, cfg: dict) -> None:
    """Страница поздравления: забрать подарок, покопать."""
    wait(page, 800)
    sweep_claims(page, loop=False, wait_ms=4000)
    if cfg.get("dig", True):
        if click_by_text(page, ["Копать"], timeout=800):
            wait(page, 1500)
            sweep_claims(page, loop=True)
            close_modals(page)
    wait(page, 400)


# --------------------------------------------------------------------------- #
#  Ежедневные награды на главной
# --------------------------------------------------------------------------- #
def daily_sweep(page, cfg: dict) -> None:
    if not go_profile(page):
        log.warning("не удалось открыть профиль для сбора наград")
        return
    log.info("сбор ежедневных наград")
    sweep_claims(page, loop=True)

    if cfg.get("dig", True):
        if click_by_text(page, ["Копать!", "Копать"], timeout=800):
            wait(page, 1500)
            sweep_claims(page, loop=True)
            close_modals(page)

    if cfg.get("claim_diamonds", True):
        if click_by_text(page, ["В магазин"], timeout=800):
            wait(page, 3000)
            sweep_claims(page, loop=True)
            close_modals(page)
            try:
                page.go_back(wait_until="domcontentloaded", timeout=15000)
                wait(page, 1500)
            except Exception:
                pass
    sweep_claims(page, loop=True)


# --------------------------------------------------------------------------- #
#  Главный цикл решения карточек
# --------------------------------------------------------------------------- #
def solve_loop(page, cfg: dict, subjects: list) -> tuple:
    per_lesson = int(cfg.get("cards_per_lesson", 10))
    max_total = int(cfg.get("max_cards_total", 100))

    lesson_counts: dict = {}
    failed: set = set()
    total = 0
    overfull_streak = 0
    err_streak = 0
    i = 0

    while total < max_total and not STOP.get("v"):
        subject = subjects[i % len(subjects)]
        i += 1

        url = f"{BASE}/next_card?preferred_subject={subject}"
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            log.warning("next_card(%s): %s", subject, e)
            err_streak += 1
            if err_streak > 8:
                break
            continue
        wait(page, 1500)

        cur = page.url
        if "congrats" in cur:
            handle_congrats(page, cfg)
            continue
        m = re.search(r"/cards/(\d+)", cur)
        if not m:
            log.info("нет карточки для предмета %s (url=%s)", subject, cur)
            err_streak += 1
            if err_streak > 8:
                break
            wait(page, 1000)
            continue

        card_id = m.group(1)
        if card_id in failed:
            err_streak += 1
            if err_streak > 8:
                log.info("слишком много повторов — останавливаемся")
                break
            wait(page, 800)
            continue

        lesson = lesson_key(page)
        before = lesson_counts.get(lesson, 0)
        log.info(
            "== карточка %s | урок %s | в уроке %d/%d | всего %d/%d",
            card_id, lesson, before, per_lesson, total, max_total,
        )

        ok = solve_card(page, cfg, cur)
        if not ok:
            failed.add(card_id)
            err_streak += 1
            if err_streak > 10:
                break
            continue

        total += 1
        err_streak = 0
        lesson_counts[lesson] = before + 1
        handle_congrats(page, cfg)

        if before + 1 >= per_lesson:
            overfull_streak += 1
        else:
            overfull_streak = 0
        if overfull_streak >= 8:
            log.info("все встреченные уроки уже по %d карточек — хватит", per_lesson)
            break

    if STOP.get("v"):
        log.info("решение прервано по команде (решено %d)", total)
    return total, lesson_counts


# --------------------------------------------------------------------------- #
#  main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-cards", type=int, default=None)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--rewards-only", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    setup_logging()
    if args.max_cards:
        cfg["max_cards_total"] = args.max_cards
    if args.headless:
        cfg["headless"] = True

    log.info("=== старт бота uchi.ru ===")
    started = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=bool(cfg.get("headless", False)),
            slow_mo=int(cfg.get("slow_mo", 0)),
        )
        ctx_kw = {"viewport": {"width": 1280, "height": 900}, "locale": "ru-RU"}
        if SESSION_PATH.exists():
            ctx_kw["storage_state"] = str(SESSION_PATH)
        context = browser.new_context(**ctx_kw)
        context.set_default_timeout(20000)
        page = context.new_page()

        def _on_dialog(d):
            log.info("dialog: %s", (d.message or "")[:80])
            try:
                d.dismiss()
            except Exception:
                pass

        page.on("dialog", _on_dialog)

        try:
            if not ensure_login(page, cfg):
                return 2
            try:
                context.storage_state(path=str(SESSION_PATH))
            except Exception:
                pass

            daily_sweep(page, cfg)

            total, stats = 0, {}
            if not args.rewards_only:
                subjects = discover_subjects(page, cfg)
                total, stats = solve_loop(page, cfg, subjects)
                daily_sweep(page, cfg)

            log.info("=== итог: карточек решено %d | уроки: %s", total, stats)
            log.info("=== время: %.0f мин ===", (time.time() - started) / 60)
            try:
                context.storage_state(path=str(SESSION_PATH))
            except Exception:
                pass
            return 0 if (total > 0 or args.rewards_only) else 1
        except Exception:
            log.exception("критическая ошибка")
            shot(page, "crash")
            return 3
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
