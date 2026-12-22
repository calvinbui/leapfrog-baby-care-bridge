# LeapFrog Baby Care RTSP bridge

Stream H.264 video and AAC audio from one or more LeapFrog LF925HD cameras
over RTSP. The bridge targets the SDK libraries of LeapFrog Baby Care
**1.3.1** (`com.leapfrog.babycare.app`).

The [native bridge](bridge/leapfrog_native.c) discovers each camera on the
LAN, authenticates with it and decrypts the media. FFmpeg copies the H.264
video without re-encoding it and converts G.711 audio to AAC. Cameras stay
connected even when nobody is watching.

## Camera configuration

Copy [.env.example](.env.example) to `.env`. Supply the SDK license with
`LEAPFROG_LICENSE_KEY` or set `LEAPFROG_LICENSE_KEY_FILE` to a path inside
the chroot (default `/data/local/tmp/LICENSE_KEY.txt`). The key takes precedence.

Each camera needs a UID, an AV password and an 8-byte connect token.

| Camera settings | Stream |
|---|---|
| `LEAPFROG_1_UID`, `LEAPFROG_1_PASSWORD`, `LEAPFROG_1_CONNECT_TOKEN` | `rtsp://<host>:8554/leapfrog_1` |
| `LEAPFROG_2_UID`, `LEAPFROG_2_PASSWORD`, `LEAPFROG_2_CONNECT_TOKEN` | `rtsp://<host>:8554/leapfrog_2` |

Use a positive camera number without leading zeros. Numbers can have gaps.

**RTSP is open by default.** Set `LEAPFROG_RTSP_USERNAME` and
`LEAPFROG_RTSP_PASSWORD` to require a login from remote viewers. Loopback
clients are exempt. Use a trusted network because RTSP is unencrypted.
The camera SDK may contact external servers.

## Optional settings

Settings apply to all cameras unless the name includes `<n>`.

| Variable | Default | Purpose |
|---|---|---|
| `LEAPFROG_<n>_CAMERA_IP` | Broadcast | Direct discovery to one camera's IP address |
| `LEAPFROG_INIT_WAIT_MS` | `3000` | Wait after SDK initialisation, in milliseconds |
| `LEAPFROG_<n>_INIT_WAIT_MS` | Global wait | Override the wait for one camera |
| `LEAPFROG_LAN_SEARCH_MS` | `3000` | Discovery timeout in milliseconds; `0` skips discovery |
| `LEAPFROG_LAN_SEARCH_PORT` | `32762` | UDP discovery port |
| `LEAPFROG_TUTK_REGION` | SDK default | Override the SDK region |
| `LEAPFROG_ACCOUNT` | `admin` | Camera AV account |
| `LEAPFROG_IOTC_CHANNEL` | `0` | Camera AV channel |
| `LEAPFROG_DISABLE_AUDIO` | `0` | Set to `1` for video only |
| `LEAPFROG_AUDIO_CODEC` | `alaw` | G.711 input codec: `alaw` or `mulaw` |
| `LEAPFROG_VIDEO_FPS` | `15` | Frame rate used for video timestamps |
| `LEAPFROG_DURATION` | `0` | Session length in seconds; `0` streams continuously |
| `LEAPFROG_RTSP_PORT` | `8554` | RTSP listening port |
| `LEAPFROG_API_PORT` | `1984` | Local API and web UI port |
| `LEAPFROG_EXEC_LOG_LEVEL` | `warn` | Set to `trace` to see native bridge logs |
| `LEAPFROG_AUTH_ACK_VAL` | `1` | Startup acknowledgement value |
| `LEAPFROG_DRAIN_IOCTL_SEC` | `0` | Seconds to log control messages before starting video |
| `LEAPFROG_AUDIO_PROBE_SEC` | `0` | Enable extra audio logging when positive; sets the probe duration in seconds in video-only mode |

## Build and run

The build uses an amd64 Android NDK toolchain and produces an arm64 Linux
image. Supply the following files locally. To use other paths, set the
variables in parentheses before running `build-context.sh`:

- `~/bionic-rootfs.tar.gz` or `~/bionic-rootfs/` — Android bionic runtime
  (`ROOTFS_TARBALL` or `ROOTFS_DIR`).
- `device_apk_libs/` (`DEVICE_APK_LIBS`) — `libTUTKGlobalAPIs.so`, `libIOTCAPIs.so`, `libAVAPIs.so`
  and `libsodium.so` from the arm64 build of Baby Care 1.3.1.

```sh
cd bridge/docker
./build-context.sh
podman build --platform linux/arm64 -t leapfrog-bridge .
podman run -d --name leapfrog-bridge --platform linux/arm64 \
    --network host --restart unless-stopped --stop-timeout 20 \
    --cap-add SYS_ADMIN --cap-add SYS_CHROOT --env-file ../../.env leapfrog-bridge
```

Keep `.env` private. The built image contains proprietary libraries and
shouldn't be redistributed.

## Credits

Based on the protocol research and bridge by
[JonGilmore](https://github.com/JonGilmore/vtech-baby-pro-bridge) and
[rinosaur681](https://github.com/rinosaur681/vtech-baby-pro-bridge).
See [LICENSE](LICENSE) for the copyright and licensing notice.

Independent project, unaffiliated with LeapFrog, VTech or ThroughTek.
AI assisted with development.
