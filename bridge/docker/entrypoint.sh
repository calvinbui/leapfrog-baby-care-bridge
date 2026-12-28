#!/bin/bash
# Container entrypoint for the LeapFrog Baby Care bridge.
# Sets up bind mounts for the bionic chroot, starts dnsmasq, runs go2rtc.
set -euo pipefail

ROOTFS=/chroot
api_port=${LEAPFROG_API_PORT-1984}
rtsp_port=${LEAPFROG_RTSP_PORT-8554}
control_port=${LEAPFROG_CONTROL_PORT-8555}
for port in "$api_port" "$rtsp_port" "$control_port"; do
    if [[ ! $port =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )); then
        echo "[entrypoint] ERROR: LEAPFROG_API_PORT, LEAPFROG_RTSP_PORT and LEAPFROG_CONTROL_PORT must be decimal ports from 1 to 65535 without leading zeros" >&2
        exit 2
    fi
done
if [[ $api_port == "$rtsp_port" || $control_port == "$api_port" || $control_port == "$rtsp_port" ]]; then
    echo "[entrypoint] ERROR: LEAPFROG_API_PORT, LEAPFROG_RTSP_PORT and LEAPFROG_CONTROL_PORT must differ" >&2
    exit 2
fi

exec_level=${LEAPFROG_EXEC_LOG_LEVEL:-warn}
case "$exec_level" in
    disabled|error|warn|info|debug|trace) ;;
    *) echo "[entrypoint] ERROR: invalid LEAPFROG_EXEC_LOG_LEVEL" >&2; exit 2 ;;
esac

# go2rtc expands environment references before parsing YAML. Encode both
# strings as JSON scalars so quotes and punctuation stay literal. The config
# on disk contains only references, even after the preload API patches it.
if [[ -v LEAPFROG_RTSP_USERNAME || -v LEAPFROG_RTSP_PASSWORD ]]; then
    if [[ -z ${LEAPFROG_RTSP_USERNAME:-} || -z ${LEAPFROG_RTSP_PASSWORD:-} ||
          $LEAPFROG_RTSP_USERNAME == *:* ]]; then
        echo "[entrypoint] ERROR: set both LEAPFROG_RTSP_USERNAME (no colon) and LEAPFROG_RTSP_PASSWORD or leave both unset" >&2
        exit 2
    fi
else
    echo "[entrypoint] WARNING: remote RTSP access is unauthenticated" >&2
fi
LEAPFROG_RTSP_USER_JSON=$(jq -cn 'env.LEAPFROG_RTSP_USERNAME // ""')
LEAPFROG_RTSP_PASS_JSON=$(jq -cn 'env.LEAPFROG_RTSP_PASSWORD // ""')
export LEAPFROG_RTSP_USER_JSON LEAPFROG_RTSP_PASS_JSON

# A fixed pair per camera survives producer restarts without accumulating
# files. Once the last endpoint closes the kernel discards buffered data.
pipe_root="$ROOTFS/data/local/tmp/leapfrog-pipes"
rm -rf -- "$pipe_root"
mkdir -m 700 "$pipe_root"

# ONVIF lets recorders move cameras, so it always needs a login.
declare -A used_ports=([$api_port]=1 [$rtsp_port]=1 [$control_port]=1)
onvif=0
for var in "${!LEAPFROG_@}"; do
    [[ $var =~ ^LEAPFROG_[1-9][0-9]*_ONVIF_PORT$ && -n ${!var} ]] || continue
    port=${!var}
    if [[ ! $port =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )) || [[ -v 'used_ports[$port]' ]]; then
        echo "[entrypoint] ERROR: $var must be an unused decimal port from 1 to 65535" >&2
        exit 2
    fi
    used_ports[$port]=1
    onvif=1
done
for var in "${!LEAPFROG_@}"; do
    if [[ $var =~ ^LEAPFROG_[1-9][0-9]*_ONVIF_MAC$ && ! ${!var} =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]]; then
        echo "[entrypoint] ERROR: $var must be a MAC address such as 02:00:00:00:00:01" >&2
        exit 2
    fi
    if [[ $var =~ ^LEAPFROG_[1-9][0-9]*_ONVIF_SOURCE$ && ! ${!var} =~ ^rtsps?://[^[:space:]\"\\]+$ ]]; then
        echo "[entrypoint] ERROR: $var must be an RTSP address" >&2
        exit 2
    fi
done
if (( onvif )) && [[ -z ${LEAPFROG_ONVIF_USERNAME:-${LEAPFROG_RTSP_USERNAME:-}} ||
                     -z ${LEAPFROG_ONVIF_PASSWORD:-${LEAPFROG_RTSP_PASSWORD:-}} ]]; then
    echo "[entrypoint] ERROR: ONVIF needs LEAPFROG_ONVIF_USERNAME and LEAPFROG_ONVIF_PASSWORD" >&2
    exit 2
fi

echo "[entrypoint] bind-mounting /proc /sys /dev into ${ROOTFS}/"
for d in proc sys dev; do
    if ! mountpoint -q "${ROOTFS}/${d}"; then
        mount --bind "/${d}" "${ROOTFS}/${d}"
    fi
done

# The preload API patches this file. Always start with a fresh copy.
sed -e "s/@API_PORT@/$api_port/g" -e "s/@RTSP_PORT@/$rtsp_port/g" \
    -e "s/@EXEC_LOG_LEVEL@/$exec_level/g" \
    /etc/go2rtc/go2rtc.yaml.base > /etc/go2rtc/go2rtc.yaml
# Ensure the template ends with a newline so the appended sections always
# start on their own line.
if [ -n "$(tail -c 1 /etc/go2rtc/go2rtc.yaml)" ]; then
    echo >> /etc/go2rtc/go2rtc.yaml
fi

# go2rtc exec sources share an environment. Each wrapper references its
# camera's environment variables at runtime, keeping values out of the file.
CAMERAS=()
CAMERA_NUMBERS=()
STREAM_LINES=()

register_camera() {
    local n="$1"
    local LC_ALL=C  # Match the native byte count for the token.
    local uid_var="LEAPFROG_${n}_UID"
    local pass_var="LEAPFROG_${n}_PASSWORD"
    local token_var="LEAPFROG_${n}_CONNECT_TOKEN"
    local uid="${!uid_var:-}"
    local pass="${!pass_var:-}"
    local token="${!token_var:-}"

    if [ -z "$uid" ] || [ -z "$pass" ] || [ "${#token}" -ne 8 ]; then
        echo "[entrypoint] WARNING: incomplete camera ${n} config" >&2
        echo "[entrypoint]   (need ${uid_var}, ${pass_var} and an 8-byte" >&2
        echo "[entrypoint]   ${token_var}); not registering leapfrog_${n}." >&2
        return 0
    fi

    if [[ ${LEAPFROG_DISABLE_AUDIO:-0} != 1 ]]; then
        mkfifo -m 600 "$pipe_root/$n.audio" "$pipe_root/$n.video"
    fi
    local wrapper="/tmp/leapfrog-${n}.sh"
    cat > "$wrapper" << EOF
#!/bin/bash
# Generated by the entrypoint from ${uid_var}, ${pass_var} and
# ${token_var} on every start.
export LEAPFROG_UID="\$${uid_var}"
export LEAPFROG_PASSWORD="\$${pass_var}"
export LEAPFROG_CONNECT_TOKEN="\$${token_var}"
export LEAPFROG_INIT_WAIT_MS="\${LEAPFROG_${n}_INIT_WAIT_MS:-\${LEAPFROG_INIT_WAIT_MS:-3000}}"
export LEAPFROG_CAMERA_IP="\${LEAPFROG_${n}_CAMERA_IP:-}"
exec /usr/local/bin/leapfrog-bridge.sh ${n}
EOF
    chmod +x "$wrapper"
    echo "[entrypoint] camera ${n} fully configured -> registering leapfrog_${n}"

    CAMERAS+=("leapfrog_${n}")
    CAMERA_NUMBERS+=("$n")
    # SIGTERM (15) lets the bridge close its session and the wrapper
    # reap its children. The entrypoint owns the per-camera FIFOs.
    STREAM_LINES+=("  leapfrog_${n}:" \
        "    - \"exec:${wrapper}#killsignal=15#killtimeout=2#starttimeout=60\"")

    # Recorders may only accept video from the camera's own address, so pass
    # a replacement stream through. go2rtc expands the reference.
    local source_var="LEAPFROG_${n}_ONVIF_SOURCE"
    if [[ -n ${!source_var:-} ]]; then
        STREAM_LINES+=("  leapfrog_${n}_onvif:" "    - \"\${${source_var}}\"")
    fi
}

# Discover numbered groups by name, including partial ones so they get a
# warning. Only positive decimal camera numbers enter paths and YAML keys.
declare -A seen=()
for var in "${!LEAPFROG_@}"; do
    [[ $var == LEAPFROG_RTSP_PASSWORD || $var == LEAPFROG_ONVIF_PASSWORD ]] && continue
    if [[ $var =~ ^LEAPFROG_([^_]*)_(UID|PASSWORD|CONNECT_TOKEN|CAMERA_IP|INIT_WAIT_MS|ONVIF_PORT|ONVIF_MAC|ONVIF_SOURCE)$ ]]; then
        n=${BASH_REMATCH[1]}
        if [[ ! $n =~ ^[1-9][0-9]*$ ]]; then
            echo "[entrypoint] WARNING: ignoring $var; use a positive camera number without leading zeros" >&2
            continue
        fi
        if [[ ! -v 'seen[$n]' ]]; then
            seen[$n]=1
            register_camera "$n"
        fi
    elif [[ $var =~ ^LEAPFROG_([0-9]+_.*|UID|PASSWORD|CONNECT_TOKEN|CAMERA_IP)$ ]]; then
        echo "[entrypoint] WARNING: ignoring unrecognised camera setting $var" >&2
    fi
done

if [ "${#CAMERAS[@]}" -eq 0 ]; then
    echo "[entrypoint] ERROR: no valid cameras configured; check LEAPFROG_<n>_* settings" >&2
    exit 2
fi

{
    echo "# Camera entries registered by the entrypoint on this start."
    echo "streams:"
    printf '%s\n' "${STREAM_LINES[@]}"
} >> /etc/go2rtc/go2rtc.yaml

declare -A preload_workers=()
# shellcheck disable=SC2329 # Invoked by the EXIT trap.
shutdown() {
    trap '' TERM INT
    # Only signal jobs still owned by this shell. A successful preload may
    # have exited long ago and its PID may have been reused.
    local pid
    for pid in $(jobs -pr); do
        if [[ -v 'preload_workers[$pid]' ]]; then
            kill -TERM -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
        fi
    done
    # go2rtc's Linux exec children receive SIGTERM when their parent exits.
    # Keep the container alive while the wrappers close their sessions.
    if [[ -n ${go2rtc_pid:-} ]]; then
        kill "$go2rtc_pid" 2>/dev/null || true
        wait "$go2rtc_pid" 2>/dev/null || true
        flock -w 5 /tmp/leapfrog-sessions.lock true || echo "[entrypoint] session shutdown timed out" >&2
    fi
    kill "$dns_pid" 2>/dev/null || true
    wait "$dns_pid" 2>/dev/null || true
}

echo "[entrypoint] starting dnsmasq on 127.0.0.1:53"
rm -f /tmp/dnsmasq.pid
dnsmasq --keep-in-foreground --pid-file=/tmp/dnsmasq.pid \
    --conf-file=/etc/dnsmasq.d/loopback-only.conf &
dns_pid=$!
trap shutdown EXIT
trap 'exit 0' TERM INT

# A pre-existing listener on the host must not pass our readiness check.
deadline=$((SECONDS + 5))
until [[ -s /tmp/dnsmasq.pid && $(< /tmp/dnsmasq.pid) == "$dns_pid" ]] &&
      ss -Hlnu 'sport = :53' 2>/dev/null | grep -Fq '127.0.0.1:53'; do
    if ! kill -0 "$dns_pid" 2>/dev/null || (( SECONDS >= deadline )); then
        echo "[entrypoint] ERROR: dnsmasq failed to start; check for a resolver already using 127.0.0.1:53" >&2
        exit 1
    fi
    sleep 0.2
done

echo "[entrypoint] starting go2rtc"
/usr/local/bin/go2rtc -c /etc/go2rtc/go2rtc.yaml &
go2rtc_pid=$!
deadline=$((SECONDS + 15))
for port in "$api_port" "$rtsp_port"; do
    until ss -Hltnp "sport = :$port" 2>/dev/null | grep -Fq "pid=$go2rtc_pid,"; do
        if ! kill -0 "$go2rtc_pid" 2>/dev/null || (( SECONDS >= deadline )); then
            echo "[entrypoint] ERROR: go2rtc failed to listen on TCP port $port; check for a port conflict" >&2
            exit 1
        fi
        sleep 0.2
    done
done

# Give each worker its own process group so shutdown also interrupts
# in-flight HTTP requests and backoff sleeps before stopping go2rtc.
for camera in "${CAMERAS[@]}"; do
    setsid /usr/local/bin/preload.sh "$camera" "$api_port" &
    preload_workers[$!]=1
done

# The control API and ONVIF are optional and must never take the video down.
# shellcheck disable=SC2016 # Expanded by the inner shell.
if [[ -n ${LEAPFROG_CONTROL_TOKEN:-} ]] || (( onvif )); then
    echo "[entrypoint] starting camera controls"
    setsid bash -c 'while true; do
        python3 -u /usr/local/lib/leapfrog/leapfrog_control.py "$@" || true
        echo "[entrypoint] camera controls exited; restarting in 10s" >&2
        sleep 10
    done' control "${CAMERA_NUMBERS[@]}" &
    preload_workers[$!]=1
fi

wait -n "$dns_pid" "$go2rtc_pid" || true
echo "[entrypoint] ERROR: dnsmasq or go2rtc exited unexpectedly" >&2
exit 1
