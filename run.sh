#!/bin/bash
cd "$(dirname "$0")" || exit 1
PY=python3
for v in python3.14 python3.13 python3.12; do command -v $v >/dev/null && PY=$v && break; done
$PY -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "Нужен Python 3.12 или новее / Python 3.12+ is required"; exit 1; }
if [ ! -f .venv/installed.ok ]; then
  echo "Первый запуск: ставлю зависимости и Chromium / First run: installing dependencies and Chromium"
  [ -x .venv/bin/python ] || $PY -m venv .venv || exit 1
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt || exit 1
  .venv/bin/python -m playwright install chromium || exit 1
  touch .venv/installed.ok
fi
[ -f .env ] || .venv/bin/python -m bot.setup_env || exit 1
while true; do
  .venv/bin/python -m bot
  code=$?
  [ $code -eq 130 ] && exit 0
  echo "Бот остановился. Перезапуск через 15 секунд, Ctrl+C для выхода / Restarting in 15 seconds"
  sleep 15 || exit 0
done
