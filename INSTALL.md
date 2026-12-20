# Installation Guide

How to set up a Raspberry Pi so it runs the recorder like a production device. The
paths assume the repository lives in `/opt/raspberry-pi-video-recorder` and that the
commands run as the user who will run the service.

What needs a person: wiring the button and LEDs, the Google login for YouTube, and
creating a Grafana Cloud token.

## 1. Prerequisites

- Raspberry Pi 5 with Raspberry Pi OS (Bookworm or later), internet access
- USB webcam on `/dev/video0` (`ls /dev/video*`, `v4l2-ctl --list-devices`)
- Button and LEDs wired as in the README's Hardware table
- `client_secret.json` for a Google Cloud project with the YouTube Data API v3
  enabled (OAuth client of type "Desktop app")

## 2. System setup

```bash
sudo git clone <repository-url> /opt/raspberry-pi-video-recorder
sudo chown -R $(whoami): /opt/raspberry-pi-video-recorder
cd /opt/raspberry-pi-video-recorder
./setup_pi5.sh
sudo reboot
```

`setup_pi5.sh` does the following (to do it by hand, run the same steps):

```bash
sudo apt-get update
sudo apt-get install -y python3-lgpio python3-rpi-lgpio ffmpeg v4l-utils
sudo usermod -a -G gpio $(whoami)                 # GPIO without sudo
python3 -m venv .venv --system-site-packages      # see the note below
.venv/bin/pip install -r requirements.txt -r requirements-upload.txt
sudo mkdir -p /var/log/recorder && sudo chown $(whoami): /var/log/recorder
cp .env.example .env                              # if .env does not exist yet
```

Two Pi 5 requirements:
- Use `python3-rpi-lgpio`, not `RPi.GPIO`: the Pi 5 GPIO chip (RP1) needs it. It
  provides the same `import RPi.GPIO` API. On a Pi 4 or older, install
  `python3-rpi.gpio` instead.
- Create the venv with `--system-site-packages`, otherwise it cannot see the GPIO
  package installed by apt.

The reboot makes the `gpio` group membership active.

## 3. Per-machine settings (`.env`)

Edit `.env` (copied from `.env.example`):

```bash
YOUTUBE_CLIENT_SECRET_PATH=credentials/client_secret.json
YOUTUBE_TOKEN_PATH=credentials/token.json
YOUTUBE_PLAYLIST_ID=                  # optional: playlist ID (PL...) to add videos to

# Camera: must be a mode the camera really offers, check with
#   v4l2-ctl -d /dev/video0 --list-formats-ext
VIDEO_WIDTH=1280
VIDEO_HEIGHT=720
VIDEO_FPS=30

# Microphone (optional, default: no sound), find the name with
#   arecord -L | grep plughw
# AUDIO_INPUT_DEVICE=plughw:CARD=Camera,DEV=0

# Longest recording session in seconds (optional, default 10800 = 3 h)
# MAX_SESSION_DURATION=10800
```

If the camera does not offer the configured size, the driver silently picks another
one, so set it per machine. Without these lines the default is 1920x1080 at 30 fps.

Before you turn sound on, tell the people who can be recorded: a microphone picks up
private conversations. Sound needs the clock to be set by `systemd-timesyncd` (the
Raspberry Pi OS default); check with `ls /run/systemd/timesync/synchronized`.

## 4. YouTube authentication (once per Pi)

```bash
mkdir -p credentials
# copy client_secret.json to credentials/client_secret.json
.venv/bin/python setup_youtube_auth.py
```

The script opens a browser for the Google login, so run it on the Pi's desktop
(screen or VNC). It writes `credentials/token.json`; the token then refreshes on its
own. `credentials/` is git-ignored.

## 5. Check the hardware

Stop the service first if it is already installed (`sudo systemctl stop recorder`).

```bash
cd /opt/raspberry-pi-video-recorder

# LEDs: steady green, orange, red, then blinking green
.venv/bin/python -c "import logging; logging.basicConfig(level=logging.INFO); from hardware import LEDController; led = LEDController(); led.test_sequence(); led.cleanup()"

# Button: logs each press for 10 seconds
.venv/bin/python -c "import logging; logging.basicConfig(level=logging.INFO); from hardware import ButtonController; b = ButtonController(); b.test_button(); b.cleanup()"

# Camera: grab one frame
ffmpeg -f v4l2 -i /dev/video0 -frames 1 /tmp/test.jpg

# Full record → save → upload check
.venv/bin/python scripts/quick_check.py
```

## 6. Install the services

```bash
./systemd/install.sh
```

It installs, enables (start on boot) and starts three services, with the current
user and folder filled in:

| Service | Runs | Role |
|---|---|---|
| `recorder` | `recorder_service.py` | The recorder; systemd restarts it 10 s after a crash |
| `recorder-watchdog` | `watchdog.py` | Restarts a frozen recorder (heartbeat > 30 s old); reboots after 3 failed restarts in 10 min |
| `recorder-metrics` | `metrics_exporter.py` | Prometheus metrics on port 9101 |

The watchdog runs `sudo systemctl restart recorder.service` and `sudo reboot`.
If the user cannot run them without a password, allow them (use `visudo`, never
edit the file directly):

```bash
sudo visudo -f /etc/sudoers.d/recorder-watchdog
```

```
<user> ALL=(ALL) NOPASSWD: /bin/systemctl restart recorder.service
<user> ALL=(ALL) NOPASSWD: /bin/systemctl status recorder.service
<user> ALL=(ALL) NOPASSWD: /sbin/reboot
```

`install.sh` prints these lines with your user name (template:
`systemd/sudoers.conf`).

Check it works:

```bash
systemctl status recorder recorder-watchdog recorder-metrics
cat /tmp/recorder_heartbeat.json          # updated every second
curl -s localhost:9101/metrics | head
echo START > /tmp/recorder_control.cmd    # record a few seconds...
echo STOP > /tmp/recorder_control.cmd     # ...then check the video on YouTube
journalctl -u recorder -f
```

Auto-recovery checks:
- `./systemd/test-summary.sh`: status of every component.
- `./systemd/test-checklist.sh`: guided tests (kill, freeze, restart limit).
- `sudo kill -9 $(pgrep -f recorder_service.py)`: the service is back within ~15 s.
- After `sudo reboot`, `./systemd/test-checklist-post-reboot.sh` checks that
  everything started on boot.

## 7. Grafana Cloud monitoring (optional)

Each Pi sends its metrics (service up, CPU, temperature, videos, uploads) and logs to
a Grafana Cloud stack (the free tier is enough for a few devices).

**a. Token and credentials (a person does this).** In Grafana Cloud, create one
access-policy token per Pi with the scopes `metrics:write` and `logs:write`. Note
the Prometheus and Loki URLs and user IDs from the stack's Prometheus and Loki
connection pages. On the Pi, create `credentials/grafana/cloud-credentials.txt`
(git-ignored) with mode 600:

```bash
# Prometheus (metrics) - keep the /api/prom/push ending
PROMETHEUS_URL=https://prometheus-prod-XX-prod-XX-XX.grafana.net/api/prom/push
PROMETHEUS_USERNAME=123456
PROMETHEUS_PASSWORD=glc_...

# Loki (logs) - keep the /loki/api/v1/push ending
LOKI_URL=https://logs-prod-XX.grafana.net/loki/api/v1/push
LOKI_USERNAME=123456
LOKI_PASSWORD=glc_...

# Labels: INSTANCE_LABEL must be unique, it is the device name in the dashboard
INSTANCE_LABEL=site-room
CUSTOMER_LABEL=site
LOCATION_LABEL=room
```

Grafana Cloud often shows the URLs without their push path; the Alloy installer adds
it if it is missing.

**b. Install the exporters:**

```bash
./systemd/install-node-exporter.sh    # system metrics on port 9100
./systemd/install-alloy.sh            # ships metrics (9100, 9101) and logs
```

Grafana Alloy is installed with apt, so it is updated with the system. Its config
(`/etc/alloy/config.alloy`) contains the token, so only root and the `alloy` service
can read it. Run the script again after changing the credentials or labels.

On a Pi that still runs the old Grafana Agent (end-of-life), the script stops it and
leaves its files in place, so you can go back. Once the data arrives in Grafana,
remove them:

```bash
sudo rm -rf /etc/grafana-agent /var/lib/grafana-agent /usr/local/bin/grafana-agent \
    /etc/systemd/system/grafana-agent.service
sudo systemctl daemon-reload
```

**c. Dashboard (once per stack):** import `systemd/grafana-dashboard.json` in
Grafana (Dashboards → New → Import). The "Device" dropdown switches between Pis.

## 8. Updating a Pi

```bash
cd /opt/raspberry-pi-video-recorder
git pull
.venv/bin/pip install -r requirements.txt -r requirements-upload.txt
sudo systemctl restart recorder recorder-watchdog recorder-metrics
```

If the update changed files in `systemd/`, run `./systemd/install.sh` again:
the units are copied to `/etc/systemd/system` at install time, so a pull alone
does not apply them.

Recordings, `.env`, `credentials/` and the database (`temp_videos/`) are not tracked
by git, so a pull never touches them.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Cannot determine SOC peripheral base address` | Pi 5 with the wrong GPIO library: install `python3-rpi-lgpio` and recreate the venv with `--system-site-packages` |
| `ModuleNotFoundError: RPi` in the venv | `rm -rf .venv && python3 -m venv .venv --system-site-packages`, then reinstall the requirements |
| `Permission denied` on GPIO | `sudo usermod -a -G gpio $(whoami)`, then reboot |
| `sudo python` cannot find modules | Use the venv's Python: `sudo .venv/bin/python ...` |
| Recording size differs from the settings | The camera does not offer that mode: set `VIDEO_WIDTH` / `VIDEO_HEIGHT` in `.env` |
| Service does not start | `journalctl -u recorder -n 50`, then run it by hand: `.venv/bin/python recorder_service.py` |
| Watchdog cannot restart the service | Check the sudoers lines (section 6) and `/var/log/recorder/watchdog.log` |
| Red LED | Disk full or camera missing: see `/var/log/recorder/service.log`, fix, then press the button |
| No data in Grafana | `systemctl status alloy`, `sudo journalctl -u alloy -n 50`; HTTP 401 means a wrong token, 405 a URL without its push path |

## Uninstall

```bash
sudo systemctl disable --now recorder recorder-watchdog recorder-metrics
sudo rm -f /etc/systemd/system/recorder*.service /etc/sudoers.d/recorder-watchdog

# If Grafana monitoring was installed (the Alloy config holds the token)
sudo apt-get purge -y alloy
sudo systemctl disable --now node-exporter
sudo rm -f /etc/systemd/system/node-exporter.service \
    /usr/local/bin/node_exporter /etc/apt/sources.list.d/grafana.list \
    /etc/apt/keyrings/grafana.asc
sudo rm -rf /etc/alloy /var/lib/alloy

sudo systemctl daemon-reload
```

`./UNINSTALL.sh` resets a Pi to test the setup from scratch: it removes the venv
and the GPIO packages, and **deletes `temp_videos/` (every recording, including
videos not uploaded yet, and the database)**. Upload or copy what you need first.
