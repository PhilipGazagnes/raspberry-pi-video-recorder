"""
Central Configuration File

ALL configuration values live here. This is the single source of truth.

Guidelines:
- Secrets (API keys, credentials) should be in .env, NOT here
- Import these settings in modules: from config.settings import GPIO_BUTTON_PIN
- Keep values generic and domain-agnostic
"""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


def _env_int(name: str, default: int) -> int:
    """Read a positive integer from the environment, or use the default.

    WHY not plain int(os.getenv(...))?
    Context: settings are imported when the service starts. A typo in .env
      ("3h", "0") would crash it at every restart (systemd crash loop).
      A bad value is logged and replaced by the default instead.
    "or" also covers an empty value ("NAME=" in .env).
    """
    raw = os.getenv(name) or str(default)
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        logging.getLogger(__name__).warning(
            f"Invalid {name}={raw!r} in .env, using default {default}",
        )
        return default
    return value


def _env_bool(name: str, default: bool) -> bool:
    """Read true/false from the environment, or use the default.

    Accepts true/false, yes/no, on/off, y/n, 1/0 (any case). Anything else
    is logged and replaced by the default, for the same reason as _env_int.
    """
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    if raw.lower() in ("true", "yes", "on", "y", "1"):
        return True
    if raw.lower() in ("false", "no", "off", "n", "0"):
        return False
    logging.getLogger(__name__).warning(
        f"Invalid {name}={raw!r} in .env, using default {default}",
    )
    return default


# =============================================================================
# HARDWARE CONFIGURATION
# =============================================================================

# GPIO Pin Assignments
GPIO_BUTTON_PIN = 18  # Hardware PWM pin (physical pin 12)
GPIO_LED_GREEN = 13  # Hardware PWM pin (physical pin 33)
GPIO_LED_ORANGE = 12  # Hardware PWM pin (physical pin 32)
GPIO_LED_RED = 19  # Hardware PWM pin (physical pin 35)
GPIO_LED_WHITE = 27  # Status LED for network connectivity (dimmed)
GPIO_LED_BLUE = 17  # Status LED for upload activity (dimmed, blinking)

# Button Configuration
BUTTON_LONG_PRESS_DURATION = 1.0  # seconds - hold duration for long press

# =============================================================================
# LED ANIMATION CONFIGURATION
# =============================================================================
# Pattern Format: 12 steps separated by "-"
# Step codes: G=Green, O=Orange, R=Red, x=Blank (or _ for blank)
# Multi-LED steps: GO=Green+Orange, GOR=All three, etc.
#
# Each pattern has 3-4 parameters:
# - PATTERN: 12-step sequence string defining LED states
# - STEP_DURATION: Seconds per step (12 steps = one full cycle)
# - PAUSE_DURATION: Seconds of blank gap between cycles (0 = continuous)
# - REPEAT_COUNT: Number of cycles before stopping (omit for infinite loop)
#
# Timing calculation: total_cycle_time = (12 * STEP_DURATION) + PAUSE_DURATION
#
# Examples:
#   "G-x-G-x-G-x-G-x-G-x-G-x"     → Simple blink (6 on, 6 off)
#   "GO-x-GO-x-GO-x-GO-x-GO-x-GO-x" → Green+Orange alternating blink
#   "G-O-R-GOR-G-O-R-GOR-x-x-x-x" → Sequence with multi-LED step
#   "GGG-x-x-x-GGG-x-x-x-x-x-x-x" → Double pulse pattern

# Ready State - Green solid (handled separately, no pattern needed)
# This is a static state, not animated

# Recording - Normal green blink
LED_RECORDING_PATTERN = "G-G-G-G-G-G-G-x-x-x-x-x"
LED_RECORDING_STEP_DURATION = 0.083
LED_RECORDING_PAUSE_DURATION = 0.0

# Recording Starting - Quick acknowledgment on button press
LED_RECORDING_STARTING_PATTERN = "x-x-x-x-x-x-x-x-x-x-x-G"
LED_RECORDING_STARTING_STEP_DURATION = 0.02  # 12 * 0.083 = ~1.0s per cycle
LED_RECORDING_STARTING_PAUSE_DURATION = 1  # Continuous during camera init

# Recording Started - Confirmation flash when camera ready
LED_RECORDING_STARTED_PATTERN = "G-x-G-x-G-x-G-x-G-x-G-x"
LED_RECORDING_STARTED_STEP_DURATION = 0.05
LED_RECORDING_STARTED_PAUSE_DURATION = 0
LED_RECORDING_STARTED_REPEAT_COUNT = 1

# Error - Red flash to grab attention
LED_ERROR_PATTERN = "R-R-R-R-R-R-x-x-x-x-x-x"
LED_ERROR_STEP_DURATION = 0.083
LED_ERROR_PAUSE_DURATION = 0.0
LED_ERROR_DURATION = 3.0

# Processing/Uploading - Orange solid (handled separately, no pattern needed)
# This is a static state, not animated

# Upload Activity (Blue LED) - Simple blink while uploading
LED_UPLOAD_BLINK_PATTERN = "x-x-x-x-x-x-x-x-x-x-x-x"  # Will use simple on/off
LED_UPLOAD_BLINK_INTERVAL = 0.5  # Seconds (on/off each 0.5s = 1.0s cycle)

# =============================================================================
# RECORDING CONFIGURATION
# =============================================================================

# Recording Durations (in seconds)
# WHY the session maximum comes from .env: each site decides how long one
#   session may last (default 3 h). Reaching it stops the recording like a
#   button press.
MAX_SESSION_DURATION = _env_int("MAX_SESSION_DURATION", 10800)
# A session is cut into chunks of this length, each uploaded as soon as it
#   is closed while the next one records.
CHUNK_DURATION = 600  # 10 minutes

# Network Connectivity Monitoring
NETWORK_CHECK_INTERVAL = 30  # Check internet every 30 seconds (configurable)
NETWORK_CHECK_TIMEOUT = 3  # Timeout for connectivity check (seconds)
NETWORK_CHECK_HOST = "8.8.8.8"  # Google DNS - reliable external host
NETWORK_CHECK_PORT = 53  # DNS port

# Video Settings
# WHY resolution and fps come from .env: each Pi has its own camera.
# Context: a USB camera only offers fixed modes (e.g. 1280x720). If we ask
#   for a mode it lacks, the driver silently picks another one, so the
#   recording size no longer matches the setting. Set them per machine.
# Check a camera's modes: v4l2-ctl -d /dev/video0 --list-formats-ext
VIDEO_WIDTH = _env_int("VIDEO_WIDTH", 1920)
VIDEO_HEIGHT = _env_int("VIDEO_HEIGHT", 1080)
VIDEO_FPS = _env_int("VIDEO_FPS", 30)
VIDEO_CODEC = "libx264"
VIDEO_PRESET = "ultrafast"  # FFmpeg encoding preset
VIDEO_CRF = 23  # Constant Rate Factor (quality)
VIDEO_FORMAT = "mp4"

# Camera Configuration
DEFAULT_CAMERA_DEVICE = "/dev/video0"
CAMERA_WARMUP_TIME = 1.0  # seconds

# =============================================================================
# STORAGE CONFIGURATION
# =============================================================================

# Storage Paths
STORAGE_BASE_PATH = Path("./temp_videos")  # /home/pi/videos

# Directory Names (subdirectories under STORAGE_BASE_PATH)
# WHY a separate work folder for recordings in progress?
# Context: pending/ must only hold finished, saved videos. FFmpeg writes
#   into DIR_RECORDING; storage then moves the finished file to pending/.
DIR_RECORDING = "recording"
DIR_PENDING = "pending"
DIR_UPLOADED = "uploaded"
DIR_FAILED = "failed"
DIR_CORRUPTED = "corrupted"

# Video File Naming
VIDEO_FILENAME_PREFIX = "recording"
VIDEO_FILENAME_EXTENSION = ".mp4"
VIDEO_FILENAME_PATTERN = (
    f"{VIDEO_FILENAME_PREFIX}_%Y-%m-%d_%H%M%S{VIDEO_FILENAME_EXTENSION}"
)
METADATA_DB_NAME = "video_metadata.db"

# Space Management (in bytes)
MIN_FREE_SPACE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB
LOW_SPACE_WARNING_BYTES = 10 * 1024 * 1024 * 1024  # 10 GB

# Video Retention
MAX_UPLOADED_VIDEOS = 20  # Maximum videos in uploaded directory
UPLOADED_RETENTION_DAYS = 7  # Days to keep uploaded videos

# Upload Retry Configuration
# A failed upload is retried forever: first after RETRY_DELAY_SECONDS, then
#   the delay doubles at each failure, up to RETRY_MAX_DELAY_SECONDS.
#   When the internet comes back (and at start) every failed video is
#   retried at once.
RETRY_DELAY_SECONDS = 300  # 5 minutes
RETRY_MAX_DELAY_SECONDS = 3600  # 1 hour

# File Validation
MIN_VIDEO_SIZE_BYTES = 1 * 1024 * 1024  # 1 MB minimum
VALIDATION_TIMEOUT_SECONDS = 10  # Timeout for video validation
ENABLE_FFMPEG_VALIDATION = True  # Use FFmpeg for video validation

# Cleanup Configuration (local files)
# Uploaded videos are deleted from the Pi after UPLOADED_RETENTION_DAYS, or when
#   there are more than MAX_UPLOADED_VIDEOS
#   (20 = about one 3 h session of 10-min chunks).
CLEANUP_INTERVAL_SECONDS = 3600  # 1 hour
CLEANUP_BATCH_SIZE = 10  # Files per batch during cleanup
AUTO_CLEANUP_ENABLED = True

# =============================================================================
# MONITORING CONFIGURATION
# =============================================================================

# Heartbeat Configuration
HEARTBEAT_INTERVAL = float(os.getenv("HEARTBEAT_INTERVAL", "1.0"))  # seconds
# /tmp is intentional - standard location for watchdog monitoring
HEARTBEAT_FILE = os.getenv(
    "HEARTBEAT_FILE",
    "/tmp/recorder_heartbeat.json",  # noqa: S108
)
HEARTBEAT_TIMEOUT = int(os.getenv("HEARTBEAT_TIMEOUT", "30"))  # seconds

# Remote Control Configuration
# File-based control for triggering actions via SSH/scripts
# Commands: START, STOP, STATUS
CONTROL_FILE = os.getenv(
    "CONTROL_FILE",
    "/tmp/recorder_control.cmd",  # noqa: S108
)

# Restart Counter (persistent across service restarts)
RESTART_COUNTER_FILE = os.getenv(
    "RESTART_COUNTER_FILE",
    "/tmp/recorder_restart_count.txt",  # noqa: S108
)

# Watchdog Configuration
WATCHDOG_CHECK_INTERVAL = int(os.getenv("WATCHDOG_CHECK_INTERVAL", "10"))  # seconds
WATCHDOG_MAX_RESTART_ATTEMPTS = int(
    os.getenv("WATCHDOG_MAX_RESTART_ATTEMPTS", "3"),
)
WATCHDOG_RESTART_WINDOW = int(
    os.getenv("WATCHDOG_RESTART_WINDOW", "600"),
)  # seconds

# Metrics Configuration
METRICS_PORT = int(os.getenv("METRICS_PORT", "9101"))
NODE_EXPORTER_PORT = int(os.getenv("NODE_EXPORTER_PORT", "9100"))

# Logging Configuration
LOG_DIR = "/var/log/recorder"
LOG_SERVICE_FILE = "service.log"
LOG_WATCHDOG_FILE = "watchdog.log"
LOG_REBOOT_TRIGGER_FILE = "reboot_trigger.log"

# =============================================================================
# UPLOAD CONFIGURATION
# =============================================================================

# Video Metadata (GENERIC - customize for your use case)
SESSION_TITLE_PREFIX = "Video Session"  # Change to match your domain
# Added to a chunk's title, after the session's day and time
#   ("Mercredi 03/12/2026 - 16:07 - partie 2")
VIDEO_TITLE_PART_FORMAT = " - partie {part}"
DEFAULT_VIDEO_TAGS = ["recording", "session"]  # Customize tags
DEFAULT_PRIVACY_STATUS = "unlisted"  # public, private, or unlisted

# YouTube Category
YOUTUBE_CATEGORY_ID = "17"  # 17 = Sports (change as needed)

# YouTube Cleanup (videos in YOUTUBE_PLAYLIST_ID, including hand uploads)
# A video older than YOUTUBE_CLEANUP_AFTER_DAYS with 0 likes is deleted from
#   YouTube; a video with at least one like is kept.
# Dry run: only log what would be deleted. Keep it on until a dry-run log
#   on the real playlist looks right. Per machine: YOUTUBE_CLEANUP_DRY_RUN
#   in .env (default true).
YOUTUBE_CLEANUP_ENABLED = True
YOUTUBE_CLEANUP_AFTER_DAYS = 7
YOUTUBE_CLEANUP_DRY_RUN = _env_bool("YOUTUBE_CLEANUP_DRY_RUN", True)
YOUTUBE_CLEANUP_INTERVAL_SECONDS = 86400  # once a day
# Each deletion costs 50 of the 10,000 daily API quota units that uploads
#   also need: 20 deletions = 1,000 units. A backlog is spread over days.
YOUTUBE_CLEANUP_MAX_DELETES = 20

# Upload Settings
UPLOAD_CHUNK_SIZE = 10 * 1024 * 1024  # 10 MB chunks
UPLOAD_TIMEOUT = 600  # 10 minutes
HTTP_TIMEOUT = 30  # seconds

# =============================================================================
# SECRETS (loaded from .env)
# =============================================================================
# IMPORTANT: These should NEVER be committed to version control!
# Create a .env file in the project root with these values

# YouTube OAuth Configuration (file-based)
# These point to credential files, not inline secrets
YOUTUBE_CLIENT_SECRET_PATH = os.getenv(
    "YOUTUBE_CLIENT_SECRET_PATH",
    "credentials/client_secret.json",
)
YOUTUBE_TOKEN_PATH = os.getenv("YOUTUBE_TOKEN_PATH", "credentials/token.json")
YOUTUBE_PLAYLIST_ID = os.getenv("YOUTUBE_PLAYLIST_ID", "")  # Optional playlist ID
