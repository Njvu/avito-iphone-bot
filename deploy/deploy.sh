#!/usr/bin/env bash
set -euo pipefail

APP=/opt/avito-iphone-bot
SRC=/root/avito-deploy
DB=$APP/data/bot.sqlite3
PY=$APP/.venv/bin/python
BACKUPS=/root/avito-backups
KEEP=5

[ -d "$SRC" ] && [ ! -L "$SRC" ] || { echo "Нет папки $SRC"; exit 1; }
[ "$(stat -c '%u %a' "$SRC")" = "0 700" ] || { echo "$SRC должна принадлежать root с правами 700"; exit 1; }
if find "$SRC" -mindepth 1 ! -type f ! -type d | grep -q .; then echo "В $SRC есть ссылки или особые файлы"; exit 1; fi

files=()
while IFS= read -r -d '' f; do
  case "$f" in
    bot/*|webapp/*|deploy/*) ;;
    *) echo "Файл вне bot/, webapp/, deploy/: $f"; exit 1;;
  esac
  case "/$f/" in */../*|*/./*) echo "Плохой путь: $f"; exit 1;; esac
  files+=("$f")
done < <(find "$SRC" -type f -printf '%P\0' | sort -z)
[ "${#files[@]}" -gt 0 ] || { echo "Нет файлов в $SRC"; exit 1; }

as_app() { runuser -u avito -- "$@"; }

state=$(as_app "$PY" - <<'PY'
import sqlite3, time
c = sqlite3.connect("file:/opt/avito-iphone-bot/data/bot.sqlite3?mode=ro", uri=True)
get = lambda k: (c.execute("SELECT value FROM state WHERE key=?", (k,)).fetchone() or [""])[0] or ""
print("browser" if float(get("browser_pause_until") or 0) > time.time() else "paused" if get("paused") == "1" else "ok")
PY
)
if [ "$state" = "browser" ]; then echo "Идёт вход в Авито через /browser, выкладку отменяю"; exit 1; fi
[ "$state" = "paused" ] && echo "Внимание: поиск на паузе, пауза сохранится после перезапуска"

last=$(grep -hE "^20[0-9-]+ [0-9:,]+ .*(Сравнение городов: (начало|конец)|Сравнение городов упало|Тест России: (начало|итог))" \
       "$APP"/data/bot.log.1 "$APP"/data/bot.log 2>/dev/null | sort | tail -1 || true)
case "$last" in *"начало"*) echo "Идёт /scan или /compare_city: $last"; exit 1;; esac

restart=0
for f in "${files[@]}"; do
  case "$f" in webapp/*|bot/assets/*) ;; *) restart=1;; esac
done
[ "${1:-}" = "--restart" ] && restart=1
[ "${1:-}" = "--no-restart" ] && [ "$restart" = 1 ] && restart=2

stamp=$(date +%Y%m%d-%H%M%S)
install -d -m 700 -o root -g root "$BACKUPS"
/usr/bin/python3 -c "import sqlite3; s = sqlite3.connect('file:$DB?mode=ro', uri=True); d = sqlite3.connect('$BACKUPS/pre-deploy-$stamp.sqlite3'); s.backup(d); d.close(); s.close()"
chmod 600 "$BACKUPS/pre-deploy-$stamp.sqlite3"
find "$BACKUPS" -maxdepth 1 -type f -name 'pre-deploy-*.sqlite3' -printf '%T@ %p\0' \
  | sort -zrn | tail -z -n +$((KEEP + 1)) | cut -z -d' ' -f2- | xargs -0r rm -f --
echo "Копия базы: $BACKUPS/pre-deploy-$stamp.sqlite3"

had=(); fresh=()
for f in "${files[@]}"; do
  if [ -f "$APP/$f" ]; then had+=("$f"); else fresh+=("$f"); fi
done
saved="$BACKUPS/files-$stamp.tar"
if [ "${#had[@]}" -gt 0 ]; then tar -cf "$saved" -C "$APP" -- "${had[@]}"; else tar -cf "$saved" -T /dev/null; fi
chmod 600 "$saved"
find "$BACKUPS" -maxdepth 1 -type f -name 'files-*.tar' -printf '%T@ %p\0' \
  | sort -zrn | tail -z -n +$((KEEP + 1)) | cut -z -d' ' -f2- | xargs -0r rm -f --

rollback() {
  tar -xf "$saved" -C "$APP"
  for f in "${fresh[@]}"; do rm -f -- "$APP/$f"; done
  echo "Откат: прежние файлы возвращены из $saved"
}

for f in "${files[@]}"; do
  as_app sh -c 'mkdir -p "$(dirname "$1")" && cat > "$1"' _ "$APP/$f" < "$SRC/$f"
  echo "  $f"
done
find "$SRC" -mindepth 1 -delete

if [ "$restart" != 0 ]; then
  if ! (cd "$APP" && timeout 90 runuser -u avito -- "$PY" -c "import bot.__main__ as m; m.make_bot()" >/tmp/avito-smoke.log 2>&1); then
    echo "Проверка запуска не прошла — бот не перезапускаю:"
    tail -n 15 /tmp/avito-smoke.log
    rollback
    exit 1
  fi
fi

if [ "$restart" = 2 ]; then
  echo "Файлы на месте, нужен перезапуск: /restart в боте"
elif [ "$restart" = 1 ]; then
  systemctl restart avito-bot
  sleep 20
  first=$(systemctl show -p MainPID --value avito-bot)
  sleep 40
  if ! systemctl is-active --quiet avito-bot || [ "$(systemctl show -p MainPID --value avito-bot)" != "$first" ]; then
    echo "Бот не держится после перезапуска — откатываю"
    journalctl -u avito-bot -n 15 --no-pager
    rollback
    systemctl restart avito-bot
    sleep 20
    systemctl is-active avito-bot
    exit 1
  fi
  systemctl is-active avito-bot
  tail -n 5 "$APP/data/bot.log"
else
  echo "Только webapp/ и bot/assets: без перезапуска"
fi
