# LeapFrog Baby Care RTSP bridge

Stream H.264 video and AAC audio from one or more LeapFrog LF925HD cameras
over RTSP, and control them from Home Assistant. The bridge targets the SDK libraries of LeapFrog Baby Care
**1.3.1** (`com.leapfrog.babycare.app`).

The [native bridge](bridge/leapfrog_native.c) discovers each camera on the
LAN, authenticates with it and decrypts the media. FFmpeg copies the H.264
video without re-encoding it, unless the overlay is on, and converts G.711 audio to AAC. Cameras stay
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
| `LEAPFROG_OVERLAY` | `0` | Set to `1` to draw the date and time on the video, in the time zone set by `TZ`, and the room's temperature and humidity if the camera controls are on. Re-encodes the video, so it needs more CPU |
| `LEAPFROG_AUDIO_CODEC` | `alaw` | G.711 input codec: `alaw` or `mulaw` |
| `LEAPFROG_DURATION` | `0` | Session length in seconds; `0` streams continuously |
| `LEAPFROG_RTSP_PORT` | `8554` | RTSP listening port |
| `LEAPFROG_API_PORT` | `1984` | Local API and web UI port |
| `LEAPFROG_CONTROL_TOKEN` | Unset | Enable [camera controls](#camera-controls) and require this token |
| `LEAPFROG_CONTROL_PORT` | `8555` | Camera control port |
| `LEAPFROG_<n>_ONVIF_PORT` | Unset | Offer this camera over [ONVIF](#onvif) on this port |
| `LEAPFROG_<n>_ONVIF_MAC` | Derived from the UID | MAC address to report over ONVIF |
| `LEAPFROG_ONVIF_USERNAME`, `LEAPFROG_ONVIF_PASSWORD` | RTSP login | ONVIF login, required with an ONVIF port |
| `LEAPFROG_EXEC_LOG_LEVEL` | `warn` | Set to `trace` to see native bridge logs |
| `LEAPFROG_AUTH_ACK_VAL` | `1` | Startup acknowledgement value |
| `LEAPFROG_DRAIN_IOCTL_SEC` | `0` | Seconds to log control messages before starting video |
| `LEAPFROG_AUDIO_PROBE_SEC` | `0` | Enable extra audio logging when positive; sets the probe duration in seconds in video-only mode |

## Camera controls

Set `LEAPFROG_CONTROL_TOKEN` to a long random string, such as the output of
`openssl rand -hex 32`, to start the control API. It opens a second session to
each camera, separate from the video. The API is unencrypted, so keep it on a
trusted network.

### Home Assistant

Add this repository to HACS as a custom integration, or copy
`custom_components/leapfrog_baby_care` into your configuration. Restart Home
Assistant, add **LeapFrog Baby Care** and enter the bridge's host, port and
control token. Each camera gets:

| Entity | Controls |
|---|---|
| Camera | Live video and sound |
| Night light | On/off, colour, brightness and the rainbow, sun and ocean effects |
| Night light auto brightness | Let the camera set the brightness |
| Night light timer, Sound timer | Non-stop, 15, 30 or 60 minutes |
| Sound | Pick a melody or soothing sound, or turn it off |
| Sounds | The same as a media player, with volume (five steps) |
| Sleep profile | The camera's own mix of light and sound for sleep |
| Night vision | Colour or black and white |
| Parking mode | Turn the camera and microphone off |
| Temperature, Humidity | Room readings from the camera, updated about every 30 seconds |
| Parent viewer | Whether the parent viewer is connected to the camera, updated about every 30 seconds |
| Motion detection, Sound detection | Off, or low, medium or high sensitivity |
| Motion recording | Record motion to the app's event log. Needs motion detection |
| Temperature detection, Maximum temperature, Minimum temperature | The app's temperature alert |
| Camera LEDs | Turn the camera's status lights on or off |
| Video quality | Restarts that camera's video. The camera switches to 720p and refuses changes while the parent viewer is on. Video that starts then restarts at the chosen quality once the viewer is off |

Video stops while a camera is parked.

The `leapfrog_baby_care.ptz` action pans and tilts a camera. For arrows on top of
the video that move while you hold them, use the
[WebRTC Camera card](https://github.com/AlexxIT/WebRTC):

```yaml
type: custom:webrtc-camera
entity: camera.leapfrog_camera_1
ptz:
  service: leapfrog_baby_care.ptz
  data_start_left: {entity_id: camera.leapfrog_camera_1, direction: left, hold: true}
  data_start_right: {entity_id: camera.leapfrog_camera_1, direction: right, hold: true}
  data_start_up: {entity_id: camera.leapfrog_camera_1, direction: up, hold: true}
  data_start_down: {entity_id: camera.leapfrog_camera_1, direction: down, hold: true}
  data_end_left: &stop {entity_id: camera.leapfrog_camera_1, direction: stop}
  data_end_right: *stop
  data_end_up: *stop
  data_end_down: *stop
```

A held move ends by itself after 10 seconds.

The card uses MSE for this camera's AAC audio, which adds about a second of delay.
To use WebRTC with sound, add an Opus track in the card's go2rtc and point the
card at that stream with `url: nursery` and `mode: webrtc,mse`:

```yaml
streams:
  nursery:
    - rtsp://<host>:8554/leapfrog_1
    - ffmpeg:nursery#audio=opus
```

### API

Send the token as `Authorization: Bearer <token>`.

- `GET /api/cameras` returns every camera, its state and its RTSP stream,
  including the RTSP login if one is set.
- `GET /api/ws` is a WebSocket that sends every camera, then each change.
- `POST /api/cameras/<n>/<command>` runs a command with JSON arguments, for
  example `volume` with `{"level": 3}`. The commands are listed in
  [leapfrog_control.py](bridge/leapfrog_control.py).

## ONVIF

ONVIF lets video recorders add a camera, view it with sound and move it. Give the
camera a port and set a login:

```sh
LEAPFROG_1_ONVIF_PORT=80
LEAPFROG_ONVIF_USERNAME=recorder
LEAPFROG_ONVIF_PASSWORD=YOUR_ONVIF_PASSWORD_HERE
```

Recorders on the same network should find it by themselves. From another network,
add it by the bridge's address. The control API doesn't need to be on. If RTSP has
a login, use the same one here because recorders use it for both. ONVIF is
unencrypted, so keep it on a trusted network.

It offers one stream, snapshots and continuous pan and tilt. The camera moves in one
direction at a time at one speed. There are no presets, zoom or motion events.

It has been tested with Home Assistant's ONVIF integration and UniFi Protect 7.4.
In Protect, use **Advanced Adoption** with the bridge's address if the camera isn't
listed, then move it with the arrow keys in its live view. Return Home and zoom do
nothing.

Give the bridge a hostname per camera and add each to Protect as `<hostname>:<port>`.
Protect identifies a camera by the bridge's own MAC address or, if another camera
already has that, by the MAC address reported over ONVIF. Removing a camera with its
recordings archived and adding it with the same identity brings the recordings back.
To take over from another camera, set `LEAPFROG_<n>_ONVIF_MAC` to its MAC address.

## Build and run

Build for the host's own architecture. On amd64, install `qemu-user-static` to run
the one arm64 program, which talks to the cameras. Video and everything else run
natively. On arm64, the build needs to emulate the amd64 Android NDK toolchain.

Supply the following files locally. To use other paths, set the variables in
parentheses before running `build-context.sh`:

- `~/bionic-rootfs.tar.gz` or `~/bionic-rootfs/` — Android bionic runtime
  (`ROOTFS_TARBALL` or `ROOTFS_DIR`).
- `device_apk_libs/` (`DEVICE_APK_LIBS`) — `libTUTKGlobalAPIs.so`, `libIOTCAPIs.so`, `libAVAPIs.so`
  and `libsodium.so` from the arm64 build of Baby Care 1.3.1.

```sh
cd bridge/docker
./build-context.sh
podman build -t leapfrog-bridge .
podman run -d --name leapfrog-bridge \
    --network host --restart unless-stopped --stop-timeout 20 \
    --cap-add SYS_ADMIN --cap-add SYS_CHROOT --env-file ../../.env leapfrog-bridge
```

Keep `.env` private. The built image contains proprietary libraries and
shouldn't be redistributed.

## Tests

The tests run the integration against the control API and a simulated camera.

```sh
pip install -r requirements_test.txt
pytest
```

## Credits

Based on the protocol research and bridge by
[JonGilmore](https://github.com/JonGilmore/vtech-baby-pro-bridge) and
[rinosaur681](https://github.com/rinosaur681/vtech-baby-pro-bridge).
See [LICENSE](LICENSE) for the copyright and licensing notice.

The icon in `custom_components/leapfrog_baby_care/brand` is the LeapFrog Baby Care
app's icon (`com.leapfrog.babycare.app`), with its corners rounded. The icon and the
LeapFrog name belong to LeapFrog and its owners. They are used only to identify the
cameras this works with, and aren't covered by this repository's licence.

Independent project, unaffiliated with LeapFrog, VTech or ThroughTek.
AI assisted with development.
