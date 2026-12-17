"""
FFmpeg Video Capture Implementation

Real video capture using FFmpeg subprocess.
Captures video from USB webcam and encodes it into consecutive chunk files.

This wraps FFmpeg to match our VideoCaptureInterface.
"""

import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import IO, List, Optional, Union

from config.settings import (
    AUDIO_INPUT_DEVICE,
    CAMERA_WARMUP_TIME,
    DEFAULT_CAMERA_DEVICE,
    VIDEO_FPS,
    VIDEO_HEIGHT,
    VIDEO_WIDTH,
)
from recording.constants import (
    CHUNK_LIST_NAME,
    FFMPEG_LOG_NAME,
    SOUND_START_TIMEOUT,
    STALL_TIMEOUT,
    get_ffmpeg_command,
    is_clock_synchronized,
    validate_camera_device,
)
from recording.interfaces.video_capture_interface import (
    CameraBusyError,
    CameraNotFoundError,
    CaptureError,
    CaptureProcessError,
    VideoCaptureInterface,
)


class FFmpegCapture(VideoCaptureInterface):
    """
    Video capture using FFmpeg.

    Uses subprocess to run FFmpeg, capturing video from USB webcam
    into chunk files. Non-blocking - FFmpeg runs in background process.

    Usage:
        capture = FFmpegCapture(camera_device="/dev/video0")
        capture.start_capture(Path("recording/session_1"), duration=10800)
        # ... recording happens in background ...
        capture.stop_capture()
        capture.cleanup()
    """

    def __init__(
        self,
        camera_device: str = DEFAULT_CAMERA_DEVICE,
        width: int = VIDEO_WIDTH,
        height: int = VIDEO_HEIGHT,
        fps: int = VIDEO_FPS,
        audio_device: str = AUDIO_INPUT_DEVICE,
    ):
        """
        Initialize FFmpeg capture.

        Args:
            camera_device: Path to camera device (e.g., /dev/video0)
            width: Video width in pixels
            height: Video height in pixels
            fps: Frame rate
            audio_device: ALSA microphone to record (empty = no sound)

        Usage:
            # Using context manager (recommended)
            with FFmpegCapture() as capture:
                capture.start_capture(Path("recording/session_1"))
                # ... recording happens ...
            # Cleanup guaranteed even if exception occurs

            # Using explicit cleanup (legacy)
            capture = FFmpegCapture()
            try:
                capture.start_capture(Path("recording/session_1"))
            finally:
                capture.cleanup()
        """
        self.logger = logging.getLogger(__name__)

        # Configuration
        self.camera_device = camera_device
        self.width = width
        self.height = height
        self.fps = fps
        self.audio_device = audio_device

        # State tracking
        self._process: Optional[subprocess.Popen] = None
        self._output_dir: Optional[Path] = None
        self._log_file: Optional[IO[bytes]] = None
        self._start_time: Optional[float] = None
        self._target_duration: Optional[float] = None
        self._cleaned_up = False
        # Frozen recording detection: last (file, size) seen, and when
        self._last_progress: Optional[tuple[Path, int]] = None
        self._last_progress_time = 0.0

        self.logger.info(
            f"FFmpeg Capture initialized "
            f"(camera: {camera_device}, resolution: {width}x{height}, fps: {fps}, "
            f"sound: {audio_device or 'off'})",
        )

    def start_capture(
        self,
        output_dir: Path,
        duration: Optional[float] = None,
    ) -> bool:
        """
        Start capturing chunks with FFmpeg.

        Launches FFmpeg subprocess in background.
        Returns immediately - capture happens asynchronously.
        """
        # Check if already capturing
        if self.is_capturing():
            self.logger.error("Already capturing, cannot start new capture")
            return False

        # Validate camera is available
        if not validate_camera_device(self.camera_device):
            raise CameraNotFoundError(
                f"Camera device not found: {self.camera_device}",
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        self.logger.info(f"Starting FFmpeg capture to: {output_dir}")

        try:
            self._launch_with_sound_if_possible(output_dir, duration)

            # Success - track state
            self._start_time = time.time()
            self._target_duration = duration
            self._last_progress = None
            self._last_progress_time = time.monotonic()

            assert self._process is not None
            self.logger.info(
                f"Capture started successfully "
                f"(PID: {self._process.pid}, duration: {duration or 'unlimited'}s)",
            )
            return True

        except FileNotFoundError:
            self._cleanup_failed_capture()
            raise CaptureError(
                "FFmpeg not found. Install with: sudo apt-get install ffmpeg",
            )
        except Exception as e:
            self.logger.error(f"Failed to start capture: {e}")
            self._cleanup_failed_capture()
            raise

    def _launch_with_sound_if_possible(
        self,
        output_dir: Path,
        duration: Optional[float],
    ) -> None:
        """
        Start FFmpeg with sound if configured, else with the picture only.

        WHY fall back: the picture matters most. A microphone problem must
        never cost a recording, so it is logged and the sound is dropped.

        Raises:
            CameraBusyError: If the camera is used by another program
            CaptureProcessError: If FFmpeg stops at once
        """
        if self.audio_device and not is_clock_synchronized():
            # A clock jump would end a recording with sound (_sync_options)
            self.logger.error("Clock not synchronized yet: recording without sound")
        elif self.audio_device:
            try:
                self._launch(output_dir, duration, self.audio_device)
                return
            except CaptureError as e:
                self.logger.error(f"Cannot record sound, picture only: {e}")
                self._cleanup_failed_capture()
        self._launch(output_dir, duration, "")

    def _launch(
        self,
        output_dir: Path,
        duration: Optional[float],
        audio_device: str,
    ) -> None:
        """
        Run FFmpeg and check that it really starts.

        Raises:
            CameraBusyError: If the camera is used by another program
            CaptureProcessError: If FFmpeg stops at once or records nothing
        """
        command = get_ffmpeg_command(
            input_device=self.camera_device,
            output_pattern=str(output_dir / f"{output_dir.name}_part%03d.mp4"),
            chunk_list=str(output_dir / CHUNK_LIST_NAME),
            max_duration=duration,
            width=self.width,
            height=self.height,
            fps=self.fps,
            audio_device=audio_device,
        )
        self.logger.debug(f"FFmpeg command: {' '.join(command)}")

        # WHY FFmpeg's messages go to a log file, not a pipe:
        # Context: a pipe holds ~64 KB. Nobody reads it while recording,
        #   so over a 3 h session FFmpeg could fill it and then block,
        #   freezing the recording. A file never fills up, and its tail
        #   explains a failure.
        # stdin=DEVNULL: FFmpeg gets no keyboard input (prevents hangs).
        self._log_file = (output_dir / FFMPEG_LOG_NAME).open("wb")
        self._process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=self._log_file,
            stdin=subprocess.DEVNULL,
        )
        self._output_dir = output_dir

        # Give FFmpeg time to initialize
        time.sleep(CAMERA_WARMUP_TIME)
        if audio_device:
            self._wait_for_first_data()

        # Check if process is still running (didn't crash immediately)
        if self._process.poll() is not None:
            error_msg = self._read_log_tail()
            if "Device or resource busy" in error_msg:
                raise CameraBusyError(f"Device is busy: {error_msg}")
            raise CaptureProcessError(f"FFmpeg failed to start: {error_msg}")

    def _wait_for_first_data(self) -> None:
        """
        Wait until FFmpeg writes data or dies (the caller checks which).

        WHY only with sound: the microphone opens first, so the camera opens
        later than usual, and a blocked microphone stops the picture too.

        Raises:
            CaptureProcessError: If nothing is written in time
        """
        assert self._process is not None
        deadline = time.monotonic() + SOUND_START_TIMEOUT
        while self._process.poll() is None:
            progress = self._current_progress()
            if progress and progress[1] > 0:
                return
            if time.monotonic() > deadline:
                raise CaptureProcessError("FFmpeg records nothing")
            time.sleep(0.1)

    def _current_progress(self) -> Optional[tuple[Path, int]]:
        """The chunk being written and its size in bytes (None if no chunk)."""
        chunks = sorted(self._output_dir.glob("*.mp4")) if self._output_dir else []
        return (chunks[-1], chunks[-1].stat().st_size) if chunks else None

    def stop_capture(self) -> bool:
        """
        Stop FFmpeg capture gracefully.

        Sends SIGTERM to FFmpeg and waits for it to close the last chunk
        and list it. This may block briefly (1-2 seconds).
        """
        if not self.is_capturing():
            # FFmpeg may have exited on its own: release what it left
            self.logger.warning("Not capturing, nothing to stop")
            self._close_log_file()
            self._process = None
            return False

        # At this point, self._process is guaranteed to be non-None by is_capturing()
        assert self._process is not None

        self.logger.info("Stopping capture...")

        try:
            # WHY SIGTERM (terminate), never SIGKILL (kill)?
            # Context: FFmpeg catches SIGTERM, flushes its buffers, closes
            #   the current chunk and appends it to the chunk list. SIGKILL
            #   cannot be caught: the last chunk would be cut and unlisted.
            self._process.terminate()

            # WHY a 5 s timeout: closing takes 0.5-2 s, slow SD cards more.
            #   If FFmpeg is really stuck, kill it rather than hang the app
            #   (the last chunk is then lost, the earlier ones are safe).
            try:
                returncode = self._process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.logger.warning("FFmpeg didn't stop gracefully, force killing")
                self._process.kill()
                returncode = self._process.wait()

            # WHY 255 is normal here: FFmpeg exits with 255 when it stops on
            #   a signal, which is exactly what we asked for.
            if returncode in (0, 255):
                self.logger.info("Capture stopped successfully")
                # WHY also on success: if the microphone is lost mid-session,
                #   FFmpeg goes on with the picture and only its log says so
                #   (the log is empty when all went well).
                if messages := self._read_log_tail():
                    self.logger.error(f"FFmpeg reported problems: {messages}")
            else:
                self.logger.warning(
                    f"FFmpeg exited with code {returncode}: {self._read_log_tail()}",
                )

            chunks = self.get_completed_chunks()
            self.logger.info(f"Capture produced {len(chunks)} chunk(s)")
            return True

        except Exception as e:
            self.logger.error(f"Error stopping capture: {e}")
            return False

        finally:
            # Reset state (keep _output_dir: the chunk list stays readable)
            self._close_log_file()
            self._process = None
            self._start_time = None
            self._target_duration = None

    def is_capturing(self) -> bool:
        """
        Check if FFmpeg process is running.
        """
        if self._process is None:
            return False

        # Check if process is still alive
        return self._process.poll() is None

    def get_capture_duration(self) -> float:
        """
        Get seconds since capture started.
        """
        if not self.is_capturing() or self._start_time is None:
            return 0.0

        return time.time() - self._start_time

    def get_completed_chunks(self) -> List[Path]:
        """
        Read the chunk list FFmpeg appends to when it closes a chunk.

        Each CSV line is "file,start,end"; only closed chunks are listed.
        """
        if self._output_dir is None:
            return []
        chunk_list = self._output_dir / CHUNK_LIST_NAME
        if not chunk_list.exists():
            return []
        # WHY drop the text after the last newline: FFmpeg may be writing a
        #   line right now. Only a line that ends in a newline is complete
        #   (a half-written one would give a cut-off file name).
        lines = chunk_list.read_text().split("\n")[:-1]
        return [self._output_dir / line.split(",")[0] for line in lines if line]

    def get_output_file(self) -> Optional[Path]:
        """
        Get the current session folder (where chunks are written).
        """
        return self._output_dir

    def check_health(self) -> dict:
        """
        Check FFmpeg process health.

        Returns health information including process status,
        file size, and any errors.
        """
        health: dict[str, Union[bool, str, int, float, None]] = {
            "is_healthy": True,
            "error_message": None,
            "frames_captured": 0,  # FFmpeg doesn't easily expose this
            "fps": self.fps,
            "file_size_mb": 0.0,
        }

        # Check if process is running
        if not self.is_capturing():
            health["is_healthy"] = False
            health["error_message"] = "Capture not running"
            return health

        # Check if process crashed
        assert self._process is not None
        if self._process.poll() is not None:
            # Process exited unexpectedly
            health["is_healthy"] = False
            health["error_message"] = f"FFmpeg crashed: {self._read_log_tail()}"
            return health

        # Check that the recording grows (a frozen camera or microphone
        # blocks FFmpeg, but its process stays alive)
        progress = self._current_progress()
        if progress:
            health["file_size_mb"] = progress[1] / (1024 * 1024)
        now = time.monotonic()
        if progress != self._last_progress:
            self._last_progress = progress
            self._last_progress_time = now
        elif now - self._last_progress_time > STALL_TIMEOUT:
            health["is_healthy"] = False
            health["error_message"] = (
                f"Recording frozen: nothing written for {STALL_TIMEOUT:.0f} s"
            )

        return health

    def is_available(self) -> bool:
        """
        Check if FFmpeg and camera are available.
        """
        # Check if FFmpeg is installed
        if not shutil.which("ffmpeg"):
            self.logger.warning("FFmpeg not found in PATH")
            return False

        # Check if camera device exists
        if not validate_camera_device(self.camera_device):
            self.logger.warning(f"Camera not found: {self.camera_device}")
            return False

        return True

    def cleanup(self) -> None:
        """
        Stop capture and clean up resources.

        Safe to call multiple times - idempotent.
        """
        if self._cleaned_up:
            return

        self.logger.info("Cleaning up FFmpeg Capture")

        # Stop any active capture
        if self.is_capturing():
            self.stop_capture()

        self._cleaned_up = True
        self.logger.info("FFmpeg Capture cleanup complete")

    def _cleanup_failed_capture(self) -> None:
        """
        Internal cleanup after failed capture attempt.
        """
        if self._process:
            try:
                self._process.kill()
                self._process.wait(timeout=1.0)
            except:
                pass
            self._process = None

        self._close_log_file()
        self._start_time = None
        self._target_duration = None

    def _close_log_file(self) -> None:
        """Close FFmpeg's log file if open."""
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None

    def _read_log_tail(self, max_chars: int = 500) -> str:
        """Last lines FFmpeg wrote to its log (explains a failure)."""
        if self._output_dir is None:
            return ""
        log_path = self._output_dir / FFMPEG_LOG_NAME
        if not log_path.exists():
            return ""
        text = log_path.read_text(encoding="utf-8", errors="ignore")
        return text[-max_chars:].strip()

    def get_camera_info(self) -> dict:
        """
        Get information about the camera device.

        Returns:
            Dictionary with camera information
        """
        info = {
            "device": self.camera_device,
            "exists": validate_camera_device(self.camera_device),
            "configured_resolution": f"{self.width}x{self.height}",
            "configured_fps": self.fps,
        }

        # Try to get actual camera capabilities using v4l2-ctl
        # This is optional - if v4l2-ctl not installed, just skip
        try:
            if shutil.which("v4l2-ctl"):
                result = subprocess.run(
                    ["v4l2-ctl", "-d", self.camera_device, "--list-formats-ext"],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                if result.returncode == 0:
                    info["capabilities"] = result.stdout
        except:
            pass  # Optional info, don't fail if we can't get it

        return info

    def __enter__(self):
        """
        Enter context manager.

        Usage:
            with FFmpegCapture() as capture:
                capture.start_capture(Path("recording/session_1"))
        """
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """
        Exit context manager - always cleanup.

        Args:
            exc_type: Exception type if exception occurred
            exc_val: Exception value if exception occurred
            exc_tb: Exception traceback if exception occurred

        Returns:
            False - propagates exceptions up the stack
        """
        self.cleanup()
        return False

    def __del__(self):
        """
        Destructor - fallback cleanup if not properly closed.

        WARNING: Use context manager (`with` statement) or
        call cleanup() explicitly instead of relying on __del__.
        """
        if not self._cleaned_up:
            self.logger.warning(
                "FFmpegCapture not properly cleaned up - "
                "use 'with' statement or call cleanup() explicitly",
            )
            self.cleanup()
