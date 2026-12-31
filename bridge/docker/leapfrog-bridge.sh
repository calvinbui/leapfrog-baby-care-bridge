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

# The camera controls stop this process to apply a new video quality.
echo $$ > "/tmp/leapfrog-stream-$camera.pid"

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

# Transcode 8 kHz mono G.711 (A-law by default) to AAC.
AUDIO_CODEC=${LEAPFROG_AUDIO_CODEC:-alaw}

# Audio encoder: ffmpeg holds each picture until the audio beside it is
# encoded. An AAC frame is 1024 samples, so encoding at 48 kHz rather than the
# camera's 8 kHz cuts that wait by about half a second. -cutoff 4000 keeps the
# bit budget on the actual signal bandwidth (Nyquist = 4 kHz at 8 kHz).
#
# Timestamp strategy: stamp both inputs with their arrival time. The raw H.264
# has no timing, and the camera was measured at 10 fps rather than its nominal
# 15. A wrong rate drifts from real time and breaks recorders' timelines.
# Use wallclock timestamps on both inputs or neither. -copyts keeps them on the
# same clock and aresample absorbs jitter and gaps in the audio.
#
# Send NUT to go2rtc, not MPEG-TS. go2rtc cuts MPEG-TS timestamps to 32 bits
# before converting them to the audio clock, so every 13.3 hours the audio
# jumped 11.6 hours ahead of the video and recorders couldn't play it back.
#
# Drawing the overlay needs the video to be re-encoded. The size and position
# follow the height of the picture, and TZ sets the time zone. The camera
# controls keep the temperature and humidity in a file. More threads would
# split each picture into slices, which UniFi Protect mistakes for separate
# frames.
video_args=(-c:v copy)
if [ "${LEAPFROG_OVERLAY:-0}" = "1" ]; then
    text="drawtext=fontfile=/usr/share/fonts/truetype/lato/Lato-Black.ttf:fontsize=h*7/240:fontcolor=white:y=h*7/240-ascent"
    width=43/120
    readings=
    onvif_port="LEAPFROG_${camera}_ONVIF_PORT"
    if [ -n "${LEAPFROG_CONTROL_TOKEN:-}${!onvif_port:-}" ]; then
        readings_file="/tmp/leapfrog-readings-$camera.txt"
        [ -e "$readings_file" ] || echo > "$readings_file"
        width=79/144
        readings=",$text:x=h*11/24-text_w/2:expansion=none:textfile=$readings_file:reload=1"
    fi
    video_args=(
        -vf "drawbox=x=ih/360:y=ih/360:w=ih*$width:h=ih*23/720:color=0x101010@0.62:t=fill,$text:x=h*131/720-text_w/2:text='%{localtime\:%F  %r}'$readings,format=yuv420p"
        -fps_mode passthrough -enc_time_base 1:90000
        -c:v libx264 -preset ultrafast -tune zerolatency -threads 1 -g 10
        -x264-params "cabac=1:deblock=0,0"
        -crf 21 -maxrate 4M -bufsize 4M
        -bsf:v dump_extra=freq=keyframe
    )
fi

ffmpeg -nostdin -hide_banner -loglevel warning \
    -copyts -flags +low_delay \
    -analyzeduration 200000 -probesize 32k \
    -thread_queue_size 512 \
    -use_wallclock_as_timestamps 1 -fflags +nobuffer \
    -f h264 -i "$ROOTFS$pipe_base.video" \
    -thread_queue_size 512 \
    -use_wallclock_as_timestamps 1 -fflags +nobuffer \
    -f "$AUDIO_CODEC" -ar 8000 -ac 1 -i "$ROOTFS$pipe_base.audio" \
    -map 0:v:0 -map 1:a:0 \
    "${video_args[@]}" \
    -af aresample=async=1000 \
    -c:a aac -b:a 48k -ar 48000 -ac 1 -cutoff 4000 \
    -max_delay 0 -flush_packets 1 \
    -f nut -write_index 0 \
    pipe:1 &
ffmpeg_pid=$!
wait -n "$bridge_pid" "$ffmpeg_pid"
