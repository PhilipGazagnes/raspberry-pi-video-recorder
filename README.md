# Raspberry Pi Video Recorder

A generic, production-ready video recorder for the Raspberry Pi. Press a button to
start recording, press it again to stop. The video is cut into 10-minute chunks
with no gap between them; each chunk is uploaded to YouTube in the background as
soon as it is closed, even while recording goes on. LEDs show the status; the
system makes no sound.

Nothing in the code is tied to one use case: durations, pins, paths and upload
settings all come from configuration.

## How it works

```
BOOTING → READY → RECORDING → PROCESSING → READY
            ↑                                 |
            +------- ERROR (press = retry) ---+
```

- **READY** (green steady): press the button to start recording.
- **RECORDING** (green blinking): press to stop. Recording also stops on its own
  after `MAX_SESSION_DURATION` (3 hours).
- **PROCESSING** (orange, 2-3 s): the last chunk is closed and moved into storage,
  then the system is READY again. Presses are ignored.
- **ERROR** (red): disk full, camera missing or save failed. Press to retry the
  checks.

Short and long presses do the same thing.

In the background:
- **Uploads**: one at a time, even while recording, oldest first (part 1 before
  part 2). A failed upload is retried forever: after 5 minutes, then the delay
  doubles up to 1 hour. When the internet comes back, and at start, every failed
  video is retried at once. The blue LED blinks while uploading.
- **Network**: checked every 30 s; the white LED is on when the internet is up.
- **Cleanup**: every hour, uploaded videos older than 7 days (or beyond the 20 most
  recent) are deleted from the Pi.
- **YouTube cleanup**: once a day, videos in `YOUTUBE_PLAYLIST_ID` (all of them,
  hand uploads included) published more than 7 days ago with no like are deleted
  from YouTube, at most 20 per day (API quota). Liked videos are kept forever.
  Ships in dry run: it only logs.
- **Recovery**: at start, any chunk left unsaved (crash, power loss) is saved;
  a cut-off chunk fails validation and goes to `corrupted/`.

### Files on disk

```
temp_videos/
├── recording/         # one folder per session in progress: its open chunk,
│                      #   chunks.csv (closed chunks) and ffmpeg.log
├── pending/           # closed chunks waiting for upload
├── uploaded/          # uploaded, deleted by the cleanup
├── failed/            # upload failed, retried automatically
├── corrupted/         # failed validation
└── video_metadata.db  # SQLite: one row per video and its upload status
```

## Hardware

- Raspberry Pi 5 (a Pi 4 works with `RPi.GPIO`, see INSTALL.md)
- USB webcam (set its resolution per machine, see Configuration)
- 1 momentary push button
- 5 LEDs with built-in resistors: green, orange, red (status), white (internet),
  blue (upload)

| Part | GPIO (BCM) | Physical pin |
|---|---|---|
| Button (other leg to GND, e.g. pin 14) | 18 | 12 |
| Green LED: ready / recording | 13 | 33 |
| Orange LED: processing | 12 | 32 |
| Red LED: error | 19 | 35 |
| White LED: internet up | 27 | 13 |
| Blue LED: uploading | 17 | 11 |

Each LED's other leg goes to a GND pin. The green, orange and red LEDs use hardware
PWM pins so they have the same brightness. Change pins in `config/settings.py`.

## Quick start

On a Pi 5 with Raspberry Pi OS, as the user that will run the service:

```bash
sudo git clone <repository-url> /opt/raspberry-pi-video-recorder
sudo chown -R $(whoami): /opt/raspberry-pi-video-recorder
cd /opt/raspberry-pi-video-recorder
./setup_pi5.sh        # system packages, gpio group, .venv, Python deps
sudo reboot           # needed for the gpio group
```

Then follow [INSTALL.md](INSTALL.md): `.env`, YouTube authentication, the systemd
services and (optional) Grafana Cloud monitoring.

Remote control over SSH (handy for tests):

```bash
echo START > /tmp/recorder_control.cmd   # or STOP, STATUS
python scripts/remote_control.py start   # same thing
```

## Configuration

- **`config/settings.py`**: every setting (pins, durations, LED patterns, storage,
  retention, upload). Modules import from here, never from the environment.
- **`.env`** (copy `.env.example`): secrets and per-machine values, never committed.
  - `YOUTUBE_CLIENT_SECRET_PATH`, `YOUTUBE_TOKEN_PATH`, `YOUTUBE_PLAYLIST_ID`
  - `VIDEO_WIDTH`, `VIDEO_HEIGHT`, `VIDEO_FPS`: must match a mode the camera really
    offers (`v4l2-ctl -d /dev/video0 --list-formats-ext`), otherwise the driver
    silently picks another one. Default 1920x1080 at 30 fps.
  - `MAX_SESSION_DURATION`: longest session in seconds, default 10800 (3 h).
  - `YOUTUBE_CLEANUP_DRY_RUN`: `true` (default) only logs what the YouTube cleanup
    would delete; `false` deletes. The other cleanup settings are in
    `config/settings.py`.

Main settings:

| Setting | Default | Meaning |
|---|---|---|
| `MAX_SESSION_DURATION` (`.env`) | 10800 | Auto-stop after this many seconds |
| `CHUNK_DURATION` | 600 | Length of each chunk of a session, in seconds |
| `BUTTON_LONG_PRESS_DURATION` | 1.0 | Hold time (s) reported as a long press |
| `UPLOADED_RETENTION_DAYS` / `MAX_UPLOADED_VIDEOS` | 7 / 20 | Cleanup of uploaded videos |
| `RETRY_DELAY_SECONDS` / `RETRY_MAX_DELAY_SECONDS` | 300 / 3600 | First retry delay, doubled up to the max |
| `MIN_FREE_SPACE_BYTES` | 5 GB | Below this, recording is refused (red LED) |
| `DEFAULT_PRIVACY_STATUS` | `unlisted` | Privacy of uploaded videos |
| `DEFAULT_VIDEO_TAGS`, `YOUTUBE_CATEGORY_ID` | | YouTube metadata |
| `YOUTUBE_CLEANUP_ENABLED` / `_AFTER_DAYS` / `_DRY_RUN` | on / 7 / on | Once a day, delete playlist videos with 0 likes after N days (dry run only logs) |

Video titles are the session's start day and time plus the chunk's part, for
example `Lundi 10/02/2026 - 19:46 - partie 2` (part label:
`VIDEO_TITLE_PART_FORMAT`; day names: `upload/controllers/upload_controller.py`).
Each chunk is added to `YOUTUBE_PLAYLIST_ID` if set.

### LED patterns

Animated LED states are 12-step patterns in `config/settings.py`, for example:

```python
LED_RECORDING_PATTERN = "G-G-G-G-G-G-G-x-x-x-x-x"
LED_RECORDING_STEP_DURATION = 0.083   # seconds per step
LED_RECORDING_PAUSE_DURATION = 0.0    # blank gap between cycles
```

Steps are separated by `-`: `G` green, `O` orange, `R` red, `x` off; combinations
such as `GO` or `GOR` light several LEDs at once. An optional `..._REPEAT_COUNT`
limits the number of cycles (no value: loop until the state changes).

## Monitoring and logs

- Service log: `/var/log/recorder/service.log` (rotated daily, 7 days kept), also in
  `journalctl -u recorder`. Falls back to `logs/recorder-service.log` if
  `/var/log/recorder` is not writable.
- Heartbeat: `/tmp/recorder_heartbeat.json`, written every second.
- Prometheus metrics: `http://localhost:9101/metrics` (`recorder-metrics` service).
- Auto-recovery: systemd restarts a crashed service; `watchdog.py` restarts a frozen
  one (heartbeat older than 30 s) and reboots the Pi after 3 failed restarts in
  10 minutes.
- Grafana Cloud: metrics and logs per device, dashboard in
  `systemd/grafana-dashboard.json` (see INSTALL.md).

## Code layout

```
recorder_service.py  # orchestrator: states, button, background workers
watchdog.py          # restarts a frozen service, reboots if unrecoverable
metrics_exporter.py  # Prometheus metrics on port 9101
setup_pi5.sh         # Pi 5 system setup
setup_youtube_auth.py  # one-time YouTube OAuth
config/settings.py   # all settings
core/                # network check
hardware/            # GPIO, button, LEDs (real or mock)
recording/           # FFmpeg capture, recording session
storage/             # files, SQLite metadata, disk space, cleanup
upload/              # YouTube upload
scripts/             # remote_control, quick_check, cleanup_orphaned_db_entries
systemd/             # service units, installers, checks, Grafana dashboard
tests/               # pytest, no hardware needed
```

Each module exposes its public API in its `__init__.py`, depends on interfaces, and
has a mock implementation so everything runs without a Pi. See `CLAUDE.md` for the
coding rules.

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-upload.txt -r requirements-dev.txt
./lint.sh     # ruff, isort, black, mypy: must pass with zero errors
pytest        # unit and integration tests, all with mocks
```

`scripts/quick_check.py` runs a full record → save → upload check on a real Pi.
