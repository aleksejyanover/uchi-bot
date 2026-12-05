#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Панель управления ботом uchi.ru — отдельная программа с кнопками.

Возможности:
  * сверху — ссылка на нашу новую программу (на неё можно нажать);
  * «Начать / Закончить решение карточек»;
  * ниже — «Начать / Закончить забирание ежедневных призов»;
  * живой журнал работы внизу окна.

Программа работает в фоновом режиме: окно можно свернуть (кнопка «Свернуть
в фон» или крестик) — браузер продолжит работать. Полный выход — «Выход».

Запуск:  python3 panel.py     (или ./run-panel.sh)
"""

import logging
import queue
import subprocess
import threading
import time
import webbrowser

import tkinter as tk
from tkinter import ttk

import bot
from playwright.sync_api import sync_playwright

REWARDS_EVERY = 600   # раз в 10 минут забирать призы, пока режим включён
POLL_MS = 200         # как часто обновлять журнал/статус
PROGRAM_FILE = bot.HERE / "panel.py"
UCI_PROFILE = bot.BASE + "/profile/students/"

# Наш сайт (GitHub Pages) — ссылка в шапке панели
SITE_URL = "https://aleksejyanover.github.io/uchi-bot/"
SITE_REPO = "https://github.com/aleksejyanover/uchi-bot"

GREEN = "#1a7f37"
GREEN_BG = "#d6f5dd"
RED_BG = "#fde3e3"
GRAY_BG = "#ececec"


# --------------------------------------------------------------------------- #
#  Логирование → окно
# --------------------------------------------------------------------------- #
class UILogHandler(logging.Handler):
    """Прокидывает записи логов в очередь, которую читает окно."""

    def __init__(self, q):
        super().__init__()
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.q.put(self.format(record))
        except Exception:
            pass


# --------------------------------------------------------------------------- #
#  Фоновый процесс (один поток = один браузер)
# --------------------------------------------------------------------------- #
class Worker:
    def __init__(self, q):
        self.q = q
        self.thread = None
        self.cards_on = False
        self.rewards_on = False
        self.quit_flag = False
        self.state = "не запущена"
        self.solved_total = 0
        self._kick = threading.Event()      # «забрать призы сейчас»

    # ---- кнопки ---------------------------------------------------------- #
    def start_cards(self):
        self.ensure_started()
        bot.STOP["v"] = False
        self.cards_on = True
        bot.log.info("▶ НАЧАТО: решение карточек")

    def stop_cards(self):
        self.cards_on = False
        bot.STOP["v"] = True               # прервёт текущую карточку
        bot.log.info("■ ЗАКОНЧЕНО: решение карточек (жду следующей команды)")

    def start_rewards(self):
        self.ensure_started()
        self.rewards_on = True
        self._kick.set()
        bot.log.info("▶ НАЧАТО: забирание ежедневных призов")

    def stop_rewards(self):
        self.rewards_on = False
        bot.log.info("■ ЗАКОНЧЕНО: забирание ежедневных призов")

    def ensure_started(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, daemon=True, name="uchi-worker")
        self.thread.start()

    def shutdown(self):
        self.cards_on = False
        self.rewards_on = False
        self.quit_flag = True
        bot.STOP["v"] = True
        if self.thread:
            self.thread.join(timeout=15)

    # ---- фоновая работа --------------------------------------------------- #
    def _save(self, context):
        try:
            context.storage_state(path=str(bot.SESSION_PATH))
        except Exception:
            pass

    def _on_dialog(self, d):
        bot.log.info("dialog: %s", (d.message or "")[:80])
        try:
            d.dismiss()
        except Exception:
            pass

    def _run(self):
        cfg = bot.load_config()
        log = bot.log
        try:
            with sync_playwright() as p:
                self.state = "запускаю браузер…"
                browser = p.chromium.launch(
                    headless=bool(cfg.get("headless", False)),
                    slow_mo=int(cfg.get("slow_mo", 0)),
                )
                ctx_kw = {"viewport": {"width": 1280, "height": 900}, "locale": "ru-RU"}
                if bot.SESSION_PATH.exists():
                    ctx_kw["storage_state"] = str(bot.SESSION_PATH)
                context = browser.new_context(**ctx_kw)
                context.set_default_timeout(20000)
                page = context.new_page()
                page.on("dialog", self._on_dialog)

                try:
                    self.state = "вхожу в аккаунт…"
                    if not bot.ensure_login(page, cfg):
                        self.state = "не удалось войти"
                        log.error("не удалось войти — нажмите кнопку позже ещё раз")
                        return

                    self._save(context)
                    self.state = "готова"
                    log.info("панель готова, жду команд (работаю в фоне)")

                    subjects = []
                    rounds = 0
                    last_rewards = 0.0

                    while not self.quit_flag:
                        # --- режимы выключены: тихо ждём ---
                        if not (self.cards_on or self.rewards_on):
                            self.state = "пауза — работаем в фоне"
                            time.sleep(0.4)
                            continue

                        # --- ежедневные призы ---
                        if self.rewards_on and (
                            self._kick.is_set() or time.time() - last_rewards >= REWARDS_EVERY
                        ):
                            self._kick.clear()
                            self.state = "забираю ежедневные призы…"
                            bot.STOP["v"] = False
                            try:
                                bot.daily_sweep(page, cfg)
                            except Exception as e:
                                log.warning("сбор призов: %s", e)
                            last_rewards = time.time()
                            self._save(context)
                            continue

                        # --- решение карточек ---
                        if self.cards_on:
                            self.state = "решаю карточки (всего решено: %d)" % self.solved_total
                            if bot.STOP.get("v"):
                                bot.STOP["v"] = False
                            if not subjects:
                                subjects = bot.discover_subjects(page, cfg) or [1, 2]
                                log.info("предметы: %s", subjects)

                            # решаем порциями по cards_per_lesson, чтобы успевать
                            # реагировать на кнопки «стоп» и на сбор призов
                            cfg["max_cards_total"] = max(int(cfg.get("cards_per_lesson", 10)), 1)
                            total, stats = bot.solve_loop(page, cfg, subjects)
                            self.solved_total += total
                            rounds += 1
                            log.info(
                                "=== заход %d: решено %d (всего %d) | уроки: %s",
                                rounds, total, self.solved_total, stats,
                            )
                            self._save(context)
                            if total == 0:
                                time.sleep(15)   # нечего решать — ждём подольше
                            continue

                        time.sleep(0.4)
                finally:
                    self.state = "браузер закрыт"
                    try:
                        browser.close()
                    except Exception:
                        pass
        except Exception:
            self.state = "ошибка"
            bot.log.exception("фоновый процесс остановился")
        finally:
            if not self.quit_flag:
                self.state = "процесс не запущен — нажмите любую кнопку"


# --------------------------------------------------------------------------- #
#  Окно
# --------------------------------------------------------------------------- #
class Panel:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.q = queue.Queue()
        self.worker = Worker(self.q)
        self.max_lines = 2000

        root.title("Uchi.ru — панель управления")
        root.geometry("760x680")
        root.minsize(640, 560)
        root.configure(bg="#f6f7f9")
        root.protocol("WM_DELETE_WINDOW", self.hide_to_background)

        self._build_header()
        self._build_cards_section()
        self._build_rewards_section()
        self._build_log()
        self._build_footer()

        # логи → окно
        bot.setup_logging()
        root.getLogger = None  # noqa — просто держим ссылки чистыми
        self.handler = UILogHandler(self.q)
        logging.getLogger().addHandler(self.handler)
        bot.log.info("панель запущена")

        self.refresh()
        self.worker.ensure_started()   # браузер поднимаем сразу, чтобы кнопки ждали готовности

    # ------------------------------------------------------------------ #
    def _build_header(self):
        head = tk.Frame(self.root, bg="#f6f7f9")
        head.pack(fill="x", padx=14, pady=(12, 6))

        tk.Label(
            head, text="Наша новая программа (нажмите на ссылку):",
            bg="#f6f7f9", fg="#444", font=("Helvetica", 11),
        ).pack(anchor="w")

        link = tk.Label(
            head,
            text=SITE_URL,
            bg="#f6f7f9", fg="#0b57d0", font=("Helvetica", 13, "underline"), cursor="hand2",
        )
        link.pack(anchor="w", pady=(2, 0))
        link.bind("<Button-1>", lambda e: self.open_site())
        link.bind("<Enter>", lambda e: link.configure(fg="#6b17d0"))
        link.bind("<Leave>", lambda e: link.configure(fg="#0b57d0"))

        sub = tk.Frame(head, bg="#f6f7f9")
        sub.pack(anchor="w", pady=(2, 0))
        tk.Label(sub, text="на компьютере:", bg="#f6f7f9", fg="#777",
                 font=("Helvetica", 10)).pack(side="left")
        local = tk.Label(sub, text=str(PROGRAM_FILE), bg="#f6f7f9", fg="#0b57d0",
                         font=("Helvetica", 10, "underline"), cursor="hand2")
        local.pack(side="left", padx=(4, 0))
        local.bind("<Button-1>", lambda e: self.open_program())
        local.bind("<Enter>", lambda e: local.configure(fg="#6b17d0"))
        local.bind("<Leave>", lambda e: local.configure(fg="#0b57d0"))

        tk.Label(sub, text="   что делаем:", bg="#f6f7f9", fg="#777",
                 font=("Helvetica", 10)).pack(side="left")
        uci = tk.Label(sub, text=UCI_PROFILE, bg="#f6f7f9", fg="#0b57d0",
                       font=("Helvetica", 10, "underline"), cursor="hand2")
        uci.pack(side="left", padx=(4, 0))
        uci.bind("<Button-1>", lambda e: webbrowser.open(UCI_PROFILE))

        self.status = tk.Label(
            head, text="Статус: не запущена", bg="#ffffff", fg="#111",
            font=("Helvetica", 12, "bold"), anchor="w", padx=10, pady=7,
            relief="groove", bd=1,
        )
        self.status.pack(fill="x", pady=(10, 0))

    def _build_cards_section(self):
        box = tk.LabelFrame(
            self.root, text=" Решение карточек ",
            bg="#f6f7f9", fg="#222", font=("Helvetica", 12, "bold"),
            padx=10, pady=10, relief="groove", bd=1,
        )
        box.pack(fill="x", padx=14, pady=(10, 0))

        self.btn_cards_on = tk.Button(
            box, text="▶  Начать решение карточек", font=("Helvetica", 13, "bold"),
            bg=GREEN_BG, fg=GREEN, activebackground="#bceac9", activeforeground=GREEN,
            relief="raised", bd=1, padx=14, pady=8, cursor="hand2",
            command=self.on_start_cards,
        )
        self.btn_cards_on.pack(side="left", padx=(0, 10), pady=4)

        self.btn_cards_off = tk.Button(
            box, text="■  Закончить решение карточек", font=("Helvetica", 13, "bold"),
            bg=RED_BG, fg="#b3261e", activebackground="#f8cfcf", activeforeground="#b3261e",
            relief="raised", bd=1, padx=14, pady=8, cursor="hand2",
            command=self.on_stop_cards,
        )
        self.btn_cards_off.pack(side="left", padx=(0, 10), pady=4)

        self.lbl_cards = tk.Label(box, text="выключено", bg="#f6f7f9", fg="#777",
                                  font=("Helvetica", 11))
        self.lbl_cards.pack(side="left", padx=6)

    def _build_rewards_section(self):
        box = tk.LabelFrame(
            self.root, text=" Ежедневные призы ",
            bg="#f6f7f9", fg="#222", font=("Helvetica", 12, "bold"),
            padx=10, pady=10, relief="groove", bd=1,
        )
        box.pack(fill="x", padx=14, pady=(12, 0))

        self.btn_rewards_on = tk.Button(
            box, text="▶  Начать забирать ежедневные призы", font=("Helvetica", 13, "bold"),
            bg=GREEN_BG, fg=GREEN, activebackground="#bceac9", activeforeground=GREEN,
            relief="raised", bd=1, padx=14, pady=8, cursor="hand2",
            command=self.on_start_rewards,
        )
        self.btn_rewards_on.pack(side="left", padx=(0, 10), pady=4)

        self.btn_rewards_off = tk.Button(
            box, text="■  Закончить забирание призов", font=("Helvetica", 13, "bold"),
            bg=RED_BG, fg="#b3261e", activebackground="#f8cfcf", activeforeground="#b3261e",
            relief="raised", bd=1, padx=14, pady=8, cursor="hand2",
            command=self.on_stop_rewards,
        )
        self.btn_rewards_off.pack(side="left", padx=(0, 10), pady=4)

        self.lbl_rewards = tk.Label(box, text="выключено", bg="#f6f7f9", fg="#777",
                                    font=("Helvetica", 11))
        self.lbl_rewards.pack(side="left", padx=6)

    def _build_log(self):
        box = tk.LabelFrame(
            self.root, text=" Журнал работы ",
            bg="#f6f7f9", fg="#222", font=("Helvetica", 12, "bold"),
            padx=8, pady=6, relief="groove", bd=1,
        )
        box.pack(fill="both", expand=True, padx=14, pady=(12, 0))

        self.log_text = tk.Text(
            box, height=14, wrap="word", state="disabled",
            bg="#111418", fg="#d7e0ea", font=("Menlo", 11),
            insertbackground="#d7e0ea", relief="flat", padx=8, pady=8,
            selectbackground="#3a4654",
        )
        scroll = ttk.Scrollbar(box, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)

    def _build_footer(self):
        foot = tk.Frame(self.root, bg="#f6f7f9")
        foot.pack(fill="x", padx=14, pady=10)

        tk.Button(
            foot, text="Свернуть в фон", font=("Helvetica", 11),
            bg=GRAY_BG, fg="#333", relief="raised", bd=1, padx=12, pady=6,
            cursor="hand2", command=self.hide_to_background,
        ).pack(side="left")

        tk.Button(
            foot, text="Выход", font=("Helvetica", 11),
            bg=GRAY_BG, fg="#333", relief="raised", bd=1, padx=12, pady=6,
            cursor="hand2", command=self.on_quit,
        ).pack(side="right")

        tk.Label(
            foot, text="окно можно свернуть — браузер продолжит работать",
            bg="#f6f7f9", fg="#888", font=("Helvetica", 10),
        ).pack(side="right", padx=10)

    # ------------------------------------------------------------------ #
    #  Кнопки
    # ------------------------------------------------------------------ #
    def on_start_cards(self):
        self.worker.start_cards()

    def on_stop_cards(self):
        self.worker.stop_cards()

    def on_start_rewards(self):
        self.worker.start_rewards()

    def on_stop_rewards(self):
        self.worker.stop_rewards()

    def open_site(self):
        try:
            webbrowser.open(SITE_URL)
            bot.log.info("открыт наш сайт: %s", SITE_URL)
        except Exception as e:
            bot.log.warning("не удалось открыть сайт: %s", e)

    def open_program(self):
        try:
            subprocess.Popen(["open", "-R", str(PROGRAM_FILE)])
            bot.log.info("открыта папка программы: %s", bot.HERE)
        except Exception as e:
            bot.log.warning("не удалось открыть: %s", e)

    def hide_to_background(self):
        self.root.iconify()
        bot.log.info("окно свёрнуто — программа продолжает работать в фоне")

    def on_quit(self):
        bot.log.info("выход из панели…")
        self.worker.shutdown()
        self.root.destroy()

    # ------------------------------------------------------------------ #
    #  Обновление UI
    # ------------------------------------------------------------------ #
    def _append(self, line):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        n = int(self.log_text.index("end-1c").split(".")[0])
        if n > self.max_lines:
            self.log_text.delete("1.0", f"{n - self.max_lines}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def refresh(self):
        # журнал
        try:
            while True:
                line = self.q.get_nowait()
                self._append(line)
        except queue.Empty:
            pass

        # статус и кнопки
        w = self.worker
        self.status.configure(text="Статус: %s" % w.state)

        self.lbl_cards.configure(
            text="включено" if w.cards_on else "выключено",
            fg=GREEN if w.cards_on else "#777",
        )
        self.lbl_rewards.configure(
            text="включено" if w.rewards_on else "выключено",
            fg=GREEN if w.rewards_on else "#777",
        )
        self.btn_cards_on.configure(state="disabled" if w.cards_on else "normal",
                                    bg=GRAY_BG if w.cards_on else GREEN_BG)
        self.btn_cards_off.configure(state="normal" if w.cards_on else "disabled",
                                     bg=RED_BG if w.cards_on else GRAY_BG)
        self.btn_rewards_on.configure(state="disabled" if w.rewards_on else "normal",
                                      bg=GRAY_BG if w.rewards_on else GREEN_BG)
        self.btn_rewards_off.configure(state="normal" if w.rewards_on else "disabled",
                                       bg=RED_BG if w.rewards_on else GRAY_BG)

        self.root.after(POLL_MS, self.refresh)


def main():
    root = tk.Tk()
    try:
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
    except Exception:
        pass
    Panel(root)
    root.mainloop()


if __name__ == "__main__":
    main()
