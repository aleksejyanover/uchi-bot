#!/bin/zsh
# Устанавливает автозапуск бота при входе в систему (при первом открытии Mac за день)
set -e
cd "$(dirname "$0")"

chmod +x run.sh install.sh

# Браузер для Playwright (если ещё не скачан)
./.venv/bin/playwright install chromium >/dev/null 2>&1 || true

mkdir -p logs shots
cp com.uchi.bot.plist "$HOME/Library/LaunchAgents/"

# Перезагрузка агента (оба способа — для разных версий macOS)
launchctl unload "$HOME/Library/LaunchAgents/com.uchi.bot.plist" 2>/dev/null || true
launchctl load "$HOME/Library/LaunchAgents/com.uchi.bot.plist" 2>/dev/null || \
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.uchi.bot.plist" 2>/dev/null || true

echo "Готово: бот будет запускаться при каждом входе в систему."
echo "Проверить сейчас:  /Users/alexey/uchi-bot/run.sh"
echo "Логи:              /Users/alexey/uchi-bot/logs/"
