#!/bin/bash
# go2rtc exec source. Keep stdout exclusively for the media stream.
set -euo pipefail

# Hold a shared lock through native shutdown, including video-only exec.
exec 9>/tmp/leapfrog-sessions.lock
flock -s 9

ROOTFS=/chroot
BRIDGE=/data/local/tmp/leapfrog_native
camera=${1:?missing camera number}
[[ $camera =~ ^[1-9][0-9]*$ ]] || exit 2
DISABLE_AUDIO=${LEAPFROG_DISABLE_AUDIO:-0}
VIDEO_FPS=${LEAPFROG_VIDEO_FPS:-15} # camera defaults to HD@15fps

# The native process resolves the license path inside the chroot.
LICENSE_FILE=${LEAPFROG_LICENSE_KEY_FILE:-/data/local/tmp/LICENSE_KEY.txt}

if [ -z "${LEAPFROG_UID:-}" ] || [ -z "${LEAPFROG_PASSWORD:-}" ]; then
    echo "[leapfrog-bridge] ERROR: check LEAPFROG_<n>_UID and LEAPFROG_<n>_PASSWORD for this camera" >&2
    exit 2
fi

if [ -z "${LEAPFROG_LICENSE_KEY:-}" ]; then
    if [ ! -s "$ROOTFS$LICENSE_FILE" ]; then
        echo "[leapfrog-bridge] ERROR: set LEAPFROG_LICENSE_KEY or provide a key file at $ROOTFS$LICENSE_FILE" >&2
        exit 2
    fi
    export LEAPFROG_LICENSE_KEY_FILE="$LICENSE_FILE"
fi

# Video-only mode: raw Annex-B H.264 to stdout.
if [ "$DISABLE_AUDIO" = "1" ]; then
    exec chroot "$ROOTFS" "$BRIDGE"
fi

# The entrypoint owns the FIFOs. Hold this camera's lock in the wrapper and
# both children until all three exit, including after a forced group kill.
pipe_base="/data/local/tmp/leapfrog-pipes/$camera"
exec 8>"$ROOTFS$pipe_base.lock"
flock -w 2 8 || { echo "[leapfrog-bridge] camera $camera still in use" >&2; exit 1; }
cleanup() {
    trap '' TERM INT HUP
    for pid in "${bridge_pid:-}" "${ffmpeg_pid:-}"; do
        if [ -n "$pid" ]; then
            kill "$pid" 2>/dev/null || true
        fi
    done
    wait || true
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP
export LEAPFROG_AUDIO_FIFO="$pipe_base.audio"
chroot "$ROOTFS" "$BRIDGE" > "$ROOTFS$pipe_base.video" &
bridge_pid=$!

# Transcode 8 kHz mono G.711 (A-law by default) to AAC for MPEG-TS.
AUDIO_CODEC=${LEAPFROG_AUDIO_CODEC:-alaw}

# Audio encoder: -b:a 48k is the practical ceiling for AAC LC at 8 kHz
# mono (above that the codec clamps with a "Too many bits per frame"
# warning). -cutoff 4000 tells the encoder to focus its bit budget on
# the actual signal bandwidth (Nyquist = 4 kHz at 8 kHz sample rate).
#
# Timestamp strategy: both streams use frame-count-based PTS starting from 0.
# +genpts on video copies DTS (generated from -r) to PTS so go2rtc gets a
# real PTS on every video packet. Audio uses alaw demuxer sample-count PTS.
# Both grow at 90000 ticks/s in the 90kHz MPEG-TS clock — no divergence.
# DO NOT add -use_wallclock_as_timestamps to audio: it stamps with Unix epoch
# (>>10^12 ticks) while video PTS starts at 0, causing massive A/V desync
# that makes go2rtc buffer the stream indefinitely, producing slow-motion.
ffmpeg -nostdin -hide_banner -loglevel warning \
    -flags +low_delay \
    -analyzeduration 200000 -probesize 32k \
    -thread_queue_size 512 \
    -fflags +nobuffer+genpts \
    -r "$VIDEO_FPS" -f h264 -i "$ROOTFS$pipe_base.video" \
    -thread_queue_size 512 \
    -fflags +nobuffer \
    -f "$AUDIO_CODEC" -ar 8000 -ac 1 -i "$ROOTFS$pipe_base.audio" \
    -map 0:v:0 -map 1:a:0 \
    -c:v copy \
    -c:a aac -b:a 48k -ar 8000 -ac 1 -cutoff 4000 \
    -max_delay 0 -flush_packets 1 \
    -f mpegts -muxdelay 0 -muxpreload 0 \
    -mpegts_flags +resend_headers \
    pipe:1 &
ffmpeg_pid=$!
wait -n "$bridge_pid" "$ffmpeg_pid"
