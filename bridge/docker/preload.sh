#!/bin/bash
# Each camera retries independently until go2rtc has a preload consumer.
set -euo pipefail

name=$1
api="http://127.0.0.1:$2/api/preload"
delay=10
while true; do
    if wget --no-proxy -q -O /dev/null --tries=1 --timeout=75 \
            --method=PUT --body-data='' "$api?src=$name&video"; then
        break
    fi
    # PUT may have attached the consumer before a config write failed.
    if wget --no-proxy -qO- --tries=1 --timeout=5 "$api" |
            jq -e --arg name "$name" 'has($name)' >/dev/null; then
        break
    fi
    echo "[entrypoint] preload failed for $name; retrying in ${delay}s" >&2
    sleep "$delay"
    delay=$((delay * 2 > 300 ? 300 : delay * 2))
done
echo "[entrypoint] preloaded $name"
