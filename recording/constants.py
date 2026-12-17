"""
Recording Constants

Centralized configuration for video recording system.
All magic numbers, timing values, and FFmpeg settings in one place.

Why separate constants?
- Easy to tune recording behavior
- Clear documentation of system limits
- Type safety with enums
- Single source of truth

Note: Configuration values (durations, video settings, etc.) have been moved to
config/settings.py per CLAUDE.md guidelines. This file now contains only
enums, FFmpeg-specific constants, and utility functions.
"""

from enum import Enum
from pathlib import Path
from typing import Optional

from config.settings import (
    AUDIO_BITRATE,
    AUDIO_CHANNELS,
    AUDIO_SAMPLE_RATE,
    CHUNK_DURATION,
    VIDEO_CODEC,
    VIDEO_CRF,
    VIDEO_FPS,
    VIDEO_HEIGHT,
    VIDEO_PRESET,
    VIDEO_WIDTH,
)

# =============================================================================
# RECORDING DURATION CONFIGURATION
# =============================================================================
# NOTE: Duration settings moved to config/settings.py
# Import from there: MAX_SESSION_DURATION, CHUNK_DURATION


# =============================================================================
# VIDEO CAPTURE CONFIGURATION
# =============================================================================
# NOTE: Video settings moved to config/settings.py
# Import from there: VIDEO_WIDTH, VIDEO_HEIGHT, VIDEO_FPS, VIDEO_CODEC,
# VIDEO_PRESET, VIDEO_CRF, VIDEO_FORMAT


# =============================================================================
# CAMERA DEVICE CONFIGURATION
# =============================================================================
# NOTE: Camera settings moved to config/settings.py
# Import from there: DEFAULT_CAMERA_DEVICE, CAMERA_WARMUP_TIME

# Video input format
# v4l2 is Video4Linux2, standard Linux video capture API
VIDEO_INPUT_FORMAT = "v4l2"


# =============================================================================
# STORAGE CONFIGURATION
# =============================================================================

# Base directory for storing recordings
# Will be created if doesn't exist
DEFAULT_STORAGE_PATH = Path("/home/pi/recordings")

# Filename format using strftime format codes
# Example: "recording_2025-01-15_143022.mp4"
FILENAME_FORMAT = "recording_%Y-%m-%d_%H%M%S"

# Minimum free disk space in GB before refusing to record
# 5 GB ensures space for at least 2-3 recordings
MIN_FREE_SPACE_GB = 5.0


# =============================================================================
# FFMPEG COMMAND CONFIGURATION
# =============================================================================

# FFmpeg log level
# "error" only shows errors, keeps output clean
# Options: quiet, panic, fatal, error, warning, info, verbose, debug
FFMPEG_LOG_LEVEL = "error"

# Files FFmpeg writes next to the chunks in a session folder
CHUNK_LIST_NAME = "chunks.csv"  # one "file,start,end" line per closed chunk
FFMPEG_LOG_NAME = "ffmpeg.log"  # FFmpeg's messages (read to explain failures)

# Created by systemd-timesyncd once the clock is set (see is_clock_synchronized)
CLOCK_SYNC_MARKER = Path("/run/systemd/timesync/synchronized")

# WHY 10M buffer size: Absorbs temporary USB/storage slowdowns without
#   dropping frames
# Context: Video data flows from USB camera -> FFmpeg -> disk. If any stage
#   stalls briefly, buffer prevents frame loss. Raspberry Pi has several
#   potential bottlenecks:
#   1) USB bus contention (shared with other devices)
#   2) SD card write speed variations (wear leveling, garbage collection)
#   3) CPU load spikes (thermal throttling, background processes)
# Tradeoff: Memory vs reliability - 10M uses ~10MB RAM but provides
#   ~0.3-0.5 second buffer at 1080p30 (~20-30 MB/s bitrate depending on
#   scene complexity)
# Calculation: At 30fps, ~4MB/min compressed, 10M buffer ≈ 2.5 minutes raw,
#   0.3s compressed. This handles typical SD card write stalls (100-300ms)
# Risk: Too small (< 5M) = frame drops during brief stalls
#   Too large (> 50M) = excessive memory usage, delayed error detection
# Alternative: Could use default (smaller) buffer, but frame drops are
#   unacceptable for recording sports videos where every moment matters
CAPTURE_BUFFER_SIZE = "10M"

# WHY 512 input queue size: Reduces frame drops from USB camera timing
#   jitter
# Context: USB cameras send frames at variable intervals due to:
#   1) USB protocol overhead and bus arbitration
#   2) Camera's internal processing variations
#   3) USB host controller scheduling
#   The queue decouples camera timing from FFmpeg processing timing
# Tradeoff: Memory vs frame drop protection - Each queue slot holds a frame
#   pointer (~bytes). 512 slots ≈ 17 seconds of frames at 30fps, but actual
#   memory is minimal
# Calculation: 512 frames ÷ 30fps = ~17 seconds of buffering capacity
#   Actual memory usage is small (pointers + metadata), not full frame data
# Risk: Too small (< 128) = FFmpeg can't keep up with camera burst delivery,
#   drops frames
#   Too large (> 2048) = Increased latency if we want to stop recording
#   quickly (must drain queue first)
# Source: FFmpeg documentation recommends 512-1024 for USB cameras
# Alternative: Default queue size is 8, which is far too small for USB
#   cameras
THREAD_QUEUE_SIZE = 512


# =============================================================================
# RECORDING STATE TRACKING
# =============================================================================


class RecordingState(Enum):
    """
    States a recording session can be in.

    Lifecycle: IDLE -> STARTING -> RECORDING -> STOPPING -> IDLE
    """

    IDLE = "idle"  # No recording active
    STARTING = "starting"  # Camera warming up, preparing to record
    RECORDING = "recording"  # Actively recording video
    STOPPING = "stopping"  # Finalizing recording, closing file
    ERROR = "error"  # Recording failed


# =============================================================================
# ERROR CODES
# =============================================================================


class RecordingError(Enum):
    """
    Error conditions that can occur during recording.

    Used for specific error handling and user feedback.
    """

    CAMERA_NOT_FOUND = "camera_not_found"
    CAMERA_BUSY = "camera_busy"
    STORAGE_FULL = "storage_full"
    FFMPEG_ERROR = "ffmpeg_error"
    DURATION_EXCEEDED = "duration_exceeded"
    UNKNOWN_ERROR = "unknown_error"


# =============================================================================
# HEALTH CHECK CONFIGURATION
# =============================================================================

# How often to check recording health (seconds)
# Quick checks during recording to detect issues
HEALTH_CHECK_INTERVAL = 5.0

# Maximum time without anything new on disk before a recording counts as
#   frozen. WHY 30 s: FFmpeg writes a whole group of pictures at once, so up
#   to 10 s without a write is normal (measured on a Pi 5).
STALL_TIMEOUT = 30.0

# With sound, how long FFmpeg may take to write its first data (about 1.3 s
#   normally). Longer means that the microphone is blocked.
SOUND_START_TIMEOUT = 5.0

# Maximum CPU temperature before warning (Celsius)
# Pi 5 throttles at 80°C, warn at 75°C
MAX_CPU_TEMP = 75.0


# =============================================================================
# UTILITY FUNCTIONS
# =============================================================================


def _audio_input_options(audio_device: str) -> list[str]:
    """FFmpeg options that open the microphone (none without a device)."""
    if not audio_device:
        return []
    return [
        "-f",
        "alsa",  # Linux sound driver, works without a desktop session
        "-channels",
        str(AUDIO_CHANNELS),
        "-sample_rate",
        str(AUDIO_SAMPLE_RATE),
        "-thread_queue_size",
        str(THREAD_QUEUE_SIZE),
        "-i",
        audio_device,
    ]


def _sync_options(audio_device: str) -> list[str]:
    """Camera input options that line the picture up with the sound.

    WHY: the two devices do not start together (the camera needs about 0.8 s
      more), and FFmpeg starts each input at 0, so the sound would be 0.8 s
      out of sync. "-isync 0" keeps the real difference with input 0 (the
      microphone). It needs both inputs on the same clock: the microphone
      uses the system clock, "-timestamps abs" makes the camera use it too.
    Risk: a clock jump of hours or days ends the recording. See
      is_clock_synchronized(), which must be checked before using sound.
      Later corrections of a few seconds are harmless (tested).
    """
    if not audio_device:
        return []
    return ["-timestamps", "abs", "-isync", "0"]


def _audio_output_options(audio_device: str) -> list[str]:
    """FFmpeg options that encode the sound, or drop any sound ("-an")."""
    if not audio_device:
        # "-an" is a safety net: no audio stream, even if a camera adds one
        return ["-an"]
    return [
        "-map",
        "1:v",  # picture from the camera (input 1)
        "-map",
        "0:a",  # sound from the microphone (input 0)
        "-c:a",
        "aac",
        "-b:a",
        AUDIO_BITRATE,
        # WHY aresample=async: the microphone and the camera each have their
        #   own clock. Over 3 h they drift apart; this stretches the sound
        #   slightly, or fills a gap with silence, to follow the picture.
        # WHY afade: the microphone gives a loud pop for about 0.6 s when it
        #   opens (measured). The session's first 0.6 s are silenced, then
        #   faded in. Only the session start: the filter runs once per session.
        "-af",
        "aresample=async=1000,afade=t=in:st=0.6:d=0.2",
    ]


# One parameter per independent FFmpeg setting: grouping them would only
# hide what the command depends on.
def get_ffmpeg_command(  # noqa: PLR0913
    input_device: str,
    output_pattern: str,
    chunk_list: str,
    chunk_duration: float = CHUNK_DURATION,
    max_duration: Optional[float] = None,
    width: int = VIDEO_WIDTH,
    height: int = VIDEO_HEIGHT,
    fps: int = VIDEO_FPS,
    audio_device: str = "",
) -> list[str]:
    """
    Generate FFmpeg command for chunked video capture.

    One FFmpeg process captures the USB webcam and cuts the video into
    chunks of chunk_duration seconds. Because FFmpeg never restarts, the
    chunks join with no missing frames.

    Args:
        input_device: Camera device path (e.g., /dev/video0)
        output_pattern: Chunk path pattern, e.g. "dir/session_part%03d.mp4"
        chunk_list: CSV file where FFmpeg appends one line per closed chunk
        chunk_duration: Chunk length in seconds
        max_duration: Stop FFmpeg after this many seconds (None = no limit)
        width: Video width in pixels
        height: Video height in pixels
        fps: Frame rate
        audio_device: ALSA microphone to record (empty = no sound)

    Returns:
        List of command arguments for subprocess

    Example:
        cmd = get_ffmpeg_command("/dev/video0", "s_part%03d.mp4", "s.csv")
        subprocess.Popen(cmd)
    """
    command = [
        "ffmpeg",
        # WHY the microphone comes first: FFmpeg opens inputs in order. A
        #   missing microphone then fails at once, before the camera opens,
        #   so the caller can quickly start again without sound.
        *_audio_input_options(audio_device),
        # Video input options
        "-f",
        VIDEO_INPUT_FORMAT,  # Video4Linux2 input
        "-input_format",
        "mjpeg",  # MJPEG from camera (less CPU than raw)
        "-video_size",
        f"{width}x{height}",  # Resolution
        "-framerate",
        str(fps),  # Frame rate
        "-thread_queue_size",
        str(THREAD_QUEUE_SIZE),  # Buffer size
        *_sync_options(audio_device),
        "-i",
        input_device,  # Video input device
        # Video encoding
        "-c:v",
        VIDEO_CODEC,  # H264 video codec
        "-preset",
        VIDEO_PRESET,  # Encoding speed
        "-crf",
        str(VIDEO_CRF),  # Quality level
        "-pix_fmt",
        "yuv420p",  # Pixel format (compatible)
        *_audio_output_options(audio_device),
    ]

    # WHY force keyframes on chunk boundaries?
    # Context: the segment muxer can only cut on a keyframe. Forcing one
    #   every chunk_duration seconds makes each chunk exactly that long
    #   and lets each one start with a full picture (playable on its own).
    command.extend(
        ["-force_key_frames", f"expr:gte(t,n_forced*{chunk_duration})"],
    )
    if max_duration:
        command.extend(["-t", str(max_duration)])

    # Segment muxer: one output, cut into numbered chunk files
    command.extend(
        [
            "-f",
            "segment",
            "-segment_time",
            str(chunk_duration),
            "-segment_start_number",
            "1",  # part001 is the first chunk
            "-reset_timestamps",
            "1",  # each chunk starts at t=0
            "-segment_format",
            "mp4",
            # WHY a chunk list: FFmpeg appends "file,start,end" to this CSV
            #   only when a chunk is closed, so a listed chunk is complete.
            "-segment_list",
            chunk_list,
            "-segment_list_type",
            "csv",
            "-segment_format_options",
            # WHY frag_keyframe+empty_moov: Ensures valid MP4 even if
            # interrupted. Context: We stop FFmpeg with SIGTERM (manual stop),
            # not natural completion. Standard movflags require FFmpeg to
            # finish normally to finalize the moov atom (MP4 metadata). If
            # interrupted, file is corrupted ("moov atom not found").
            # These flags create fragmented MP4:
            #   - empty_moov: Write moov atom at start (empty placeholder)
            #   - frag_keyframe: Create fragments at each keyframe
            # Result: File is always valid, even if SIGTERM interrupts
            # recording. Tradeoff: Slightly larger file size (~2-5%) vs
            # guaranteed validity
            # Alternative: +faststart requires natural completion (not
            # suitable)
            "movflags=+frag_keyframe+empty_moov",
            # Logging
            "-loglevel",
            FFMPEG_LOG_LEVEL,
            # Output pattern (overwrite if exists)
            "-y",
            output_pattern,
        ],
    )

    return command


def is_clock_synchronized() -> bool:
    """
    Check that the system clock was set from the internet since boot.

    WHY: a Pi without a clock battery boots with an old date, then jumps to
      the right one when the internet comes up. systemd-timesyncd creates
      this file once that is done.
    """
    return CLOCK_SYNC_MARKER.exists()


def format_duration(seconds: float) -> str:
    """
    Format duration in seconds to human-readable string.

    Args:
        seconds: Duration in seconds

    Returns:
        Formatted string (e.g., "10:00", "1:30")

    Example:
        format_duration(630) -> "10:30"
        format_duration(90) -> "1:30"
    """
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}:{secs:02d}"


def calculate_file_size_estimate(duration_seconds: float) -> float:
    """
    Estimate recording file size in MB.

    Based on h264 encoding at CRF 23, 1080p @ 30fps.
    Rough estimate: ~3-5 MB per minute depending on motion.

    Args:
        duration_seconds: Recording duration in seconds

    Returns:
        Estimated file size in megabytes

    Example:
        calculate_file_size_estimate(600) -> ~40 MB
    """
    minutes = duration_seconds / 60
    # Conservative estimate: 4 MB per minute for 1080p h264
    mb_per_minute = 4.0
    return minutes * mb_per_minute


def validate_camera_device(device_path: str) -> bool:
    """
    Check if camera device exists and is accessible.

    Args:
        device_path: Path to camera device (e.g., /dev/video0)

    Returns:
        True if device exists, False otherwise

    Example:
        if validate_camera_device("/dev/video0"):
            print("Camera found!")
    """
    from pathlib import Path

    device = Path(device_path)
    return device.exists() and device.is_char_device()
