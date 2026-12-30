#!/bin/sh
set -u

PKG=${1:-com.avito.android}
LIMIT=${2:-21600}
ENV=/etc/android-emu.env
KEEP=/etc/android-emu.env.proxy
LOG=/var/log/android-emu-install.log
ADB="runuser -u avito -- /opt/android/platform-tools/adb -s emulator-5554"

say() { echo "$(date '+%F %T') $*" >> "$LOG"; }
booted() { [ "$($ADB shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; }
wait_boot() {
    i=0
    while [ $i -lt 120 ]; do
        booted && return 0
        sleep 2
        i=$((i + 1))
    done
    return 1
}
installed() { $ADB shell pm path "$PKG" 2>/dev/null | grep -q '^package:'; }

umask 077
if [ ! -f "$KEEP" ]; then
    grep -q '^EMU_TPROXY_PORT=' "$ENV" || { say "no EMU_TPROXY_PORT in $ENV, nothing to do"; exit 1; }
    cp "$ENV" "$KEEP"
fi
grep -v '^EMU_TPROXY_PORT=' "$KEEP" > "$ENV"
systemctl restart android-emu
say "direct network until $PKG is installed (limit ${LIMIT}s)"
wait_boot || say "emulator did not boot in 4 min"

disabled=0
start=$(date +%s)
while :; do
    if installed; then
        $ADB shell pm disable-user --user 0 "$PKG" >/dev/null 2>&1 && disabled=1
        say "$PKG installed, disabled=$disabled, switching back to proxy"
        break
    fi
    if [ $(($(date +%s) - start)) -ge "$LIMIT" ]; then
        say "time is up, $PKG not installed, switching back to proxy"
        break
    fi
    sleep 1
done

cp "$KEEP" "$ENV"
rm -f "$KEEP"
systemctl restart android-emu
if wait_boot; then
    say "proxy network back"
else
    say "emulator did not boot in 4 min after switching back"
fi
if [ "$disabled" = 1 ]; then
    i=0
    until $ADB shell pm enable "$PKG" >/dev/null 2>&1 || [ $i -ge 30 ]; do
        sleep 2
        i=$((i + 1))
    done
    say "$PKG enabled again"
fi
