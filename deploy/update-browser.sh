#!/usr/bin/env bash
set -euo pipefail

APP=/opt/avito-iphone-bot
PY=$APP/.venv/bin/python
PIP=$APP/.venv/bin/pip
WAIT_MIN=120

[ "$(id -u)" -eq 0 ] || { echo "Запустите от root"; exit 1; }

if [ "${1:-}" = "--install" ]; then
  here=$(cd "$(dirname "$0")" && pwd)
  install -m 700 -o root -g root "$here/update-browser.sh" /root/avito-update-browser.sh
  install -m 644 -o root -g root "$here/avito-browser-update.service" "$here/avito-browser-update.timer" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now avito-browser-update.timer
  systemctl list-timers avito-browser-update.timer --no-pager
  exit 0
fi

cd "$APP"
as_app() { runuser -u avito -- "$@"; }

busy() {
  local state last
  state=$(as_app "$PY" - <<'PY'
import sqlite3, time
c = sqlite3.connect("file:/opt/avito-iphone-bot/data/bot.sqlite3?mode=ro", uri=True)
get = lambda k: (c.execute("SELECT value FROM state WHERE key=?", (k,)).fetchone() or [""])[0] or ""
print("browser" if float(get("browser_pause_until") or 0) > time.time() else "ok")
PY
)
  if [ "$state" = "browser" ]; then echo "Идёт вход в Авито через /browser"; return 0; fi
  last=$(grep -hE "^20[0-9-]+ [0-9:,]+ .*(Сравнение городов: (начало|конец)|Сравнение городов упало|Тест России: (начало|итог))" \
         "$APP"/data/bot.log.1 "$APP"/data/bot.log 2>/dev/null | sort | tail -1 || true)
  case "$last" in *"начало"*) echo "Идёт /scan или /compare_city: $last"; return 0;; esac
  return 1
}

check() {
  as_app "$PY" - <<'PY'
from importlib.metadata import version
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch()
    print(f"playwright {version('playwright')}, chromium {b.version}")
    b.close()
PY
}

if reason=$(busy); then echo "$reason, обновление отложено"; exit 75; fi

old=$(as_app "$PY" -c "from importlib.metadata import version; print(version('playwright'))")
as_app "$PIP" install -q --disable-pip-version-check -U playwright
if ! as_app env PLAYWRIGHT_SKIP_BROWSER_GC=1 "$PY" -m playwright install chromium || ! now=$(check); then
  if as_app "$PIP" install -q --disable-pip-version-check "playwright==$old" && as_app "$PY" -m playwright install chromium; then
    echo "Новый Chromium не запустился, playwright возвращён к $old, бот не перезапускался"
  else
    echo "Откат к playwright $old не удался, бот не перезапускался, проверьте вручную"
  fi
  exit 1
fi

for _ in $(seq $((WAIT_MIN * 2))); do
  reason=$(busy) || break
  echo "$reason, жду перед перезапуском"
  sleep 30
done

systemctl restart avito-bot
sleep 20
as_app "$PY" -m playwright install chromium || true
echo "Было: playwright $old"
echo "Стало: $now"
systemctl is-active avito-bot
