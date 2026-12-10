#!/usr/bin/env bash
# Reproducible "remote host": a network namespace behind a veth pair with
# injected latency, a known set of open ports, and a firewall that DROPs
# (instead of rejecting) ports 1000-1999.
#   sudo dnf install iproute-tc kernel-modules-extra   # netem lives in modules-extra on Fedora
# usage: sudo ./netns_setup.sh up [delay_ms_each_way=10] | down
set -euo pipefail
NS=knock-target; H=10.99.0.1; T=10.99.0.2
case "${1:-}" in
up)
  D="${2:-10}"
  ip netns add $NS
  ip link add veth-h type veth peer name veth-t
  ip link set veth-t netns $NS
  ip addr add $H/24 dev veth-h; ip link set veth-h up
  ip netns exec $NS ip addr add $T/24 dev veth-t
  ip netns exec $NS ip link set veth-t up
  ip netns exec $NS ip link set lo up
  tc qdisc add dev veth-h root netem delay ${D}ms limit 100000
  ip netns exec $NS tc qdisc add dev veth-t root netem delay ${D}ms limit 100000
  ip netns exec $NS nft add table inet f
  ip netns exec $NS nft 'add chain inet f in { type filter hook input priority 0; }'
  ip netns exec $NS nft add rule inet f in tcp dport 1000-1999 drop
  ip netns exec $NS python3 "$(dirname "$0")/listeners.py" >/tmp/knock-listeners.log 2>&1 &
  echo "target up at $T  (RTT ~$((D*2))ms, ports 1000-1999 filtered)";;
down)
  pkill -f listeners.py || true
  ip netns del $NS || true; ip link del veth-h 2>/dev/null || true
  echo "target removed";;
*) echo "usage: $0 up [delay_ms] | down"; exit 1;;
esac
