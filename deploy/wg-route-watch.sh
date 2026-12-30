#!/bin/bash
set -u
ip link show wg0 >/dev/null 2>&1 || exit 0
if ! ip route show table 77 | grep -q '^default dev wg0'; then
  ip route replace default dev wg0 table 77
  logger -t wg-route-watch "вернул маршрут default dev wg0 в таблицу 77"
fi
if ! ip rule show | grep -q 'from 10.77.0.2 lookup 77'; then
  ip rule add from 10.77.0.2 lookup 77 priority 100
  logger -t wg-route-watch "вернул правило from 10.77.0.2 lookup 77 (ответы сайта через туннель)"
fi
