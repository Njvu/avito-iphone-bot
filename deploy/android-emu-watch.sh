#!/bin/sh
set -u

STATE=/run/android-emu-watch.down
ADB="runuser -u avito -- /opt/android/platform-tools/adb -s emulator-5554"

systemctl is-active --quiet android-emu || exit 0
[ "$($ADB shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] || exit 0
if $ADB shell "dumpsys connectivity | grep 'Active default network'" 2>/dev/null | grep -q "network: none"; then
    if [ -f "$STATE" ]; then
        rm -f "$STATE"
        echo "android-emu-watch: no network inside the emulator for two checks in a row, restarting it"
        systemctl restart android-emu
    else
        touch "$STATE"
    fi
else
    rm -f "$STATE"
fi
