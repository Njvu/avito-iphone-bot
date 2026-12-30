#!/bin/sh
set -eu

CHAIN=EMU_OUT
OWNER=android

for t in iptables ip6tables; do
    $t -N "$CHAIN" 2>/dev/null || $t -F "$CHAIN"
    $t -C OUTPUT -m owner --uid-owner "$OWNER" -j "$CHAIN" 2>/dev/null || $t -I OUTPUT 1 -m owner --uid-owner "$OWNER" -j "$CHAIN"
done
iptables -t nat -N "$CHAIN" 2>/dev/null || iptables -t nat -F "$CHAIN"
iptables -t nat -C OUTPUT -m owner --uid-owner "$OWNER" -j "$CHAIN" 2>/dev/null || iptables -t nat -I OUTPUT 1 -m owner --uid-owner "$OWNER" -j "$CHAIN"

port=${EMU_TPROXY_PORT:-}
if [ -z "$port" ]; then
    echo "android-emu-net: no EMU_TPROXY_PORT, emulator network is direct"
    exit 0
fi

iptables -t nat -A "$CHAIN" -d 127.0.0.0/8 -j RETURN
iptables -t nat -A "$CHAIN" -p tcp -j REDIRECT --to-ports "$port"
iptables -A "$CHAIN" -o lo -j RETURN
iptables -A "$CHAIN" -d 127.0.0.0/8 -j RETURN
iptables -A "$CHAIN" -p udp --dport 53 -j RETURN
iptables -A "$CHAIN" -j REJECT
ip6tables -A "$CHAIN" -o lo -j RETURN
ip6tables -A "$CHAIN" -j REJECT
echo "android-emu-net: emulator TCP goes to local proxy port $port, UDP except DNS and IPv6 are refused"
