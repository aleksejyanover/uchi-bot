#!/bin/zsh
# Ежедневный запуск бота uchi.ru (вызывается launchd при входе в систему)
cd "/Users/alexey/uchi-bot" || exit 1
exec ./.venv/bin/python bot.py
