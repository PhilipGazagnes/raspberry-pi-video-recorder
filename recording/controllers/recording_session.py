"""
Recording Session

Manages a single recording session with duration tracking and auto-stop.
Coordinates camera, timing, and callbacks for state changes.

This is the high-level controller that your main service will use.

SOLID Principles:
- Single Responsibility: Only manages recording session lifecycle
- Open/Closed: Easy to add callbacks for different events
- Dependency Inversion: Depends on CameraManager interface
"""

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from config.settings import DEFAULT_RECORDING_DURATION
from recording.constants import RecordingState, format_duration
from recording.controllers.camera_manager import CameraManager


class RecordingSession:
    """
    Manages a single recording session.

    Features:
    - Duration tracking (DEFAULT_RECORDING_DURATION by default)
    - Callbacks for state changes
    - Auto-stop at duration limit

    Usage:
        session = RecordingSession(camera_manager)

        # Register callbacks
        session.on_complete = lambda: print("Recording complete")

        # Start recording
        session.start(output_file, duration=600)

        # Stop when done
        session.stop()
    """

    def __init__(self, camera_manager: CameraManager):
        """
        Initialize recording session.

        Args:
            camera_manager: Camera manager for video capture

        Example:
            # Using context manager (recommended)
            with RecordingSession(camera) as session:
                session.start(Path("video.mp4"))
                # ... recording happens ...
            # Cleanup guaranteed even if exception occurs

            # Using explicit cleanup (legacy)
            session = RecordingSession(camera)
            try:
                session.start(Path("video.mp4"))
            finally:
                session.cleanup()
        """
        self.logger = logging.getLogger(__name__)
        self.camera = camera_manager

        # Session state
        self.state = RecordingState.IDLE
        self._output_file: Optional[Path] = None
        self._start_time: Optional[float] = None
        self._duration_limit: float = DEFAULT_RECORDING_DURATION

        # Completion tracking (so on_complete fires only once)
        self._completed = False

        # Monitoring thread
        self._monitor_thread: Optional[threading.Thread] = None
        self._monitor_stop_event = threading.Event()

        # Callbacks for events
        # These are called when specific events occur
        self.on_start: Optional[Callable[[], None]] = None
        self.on_complete: Optional[Callable[[], None]] = None
        self.on_error: Optional[Callable[[str], None]] = None

        self._cleaned_up = False

        self.logger.info("Recording Session initialized")

    def start(
        self,
        output_file: Path,
        duration: float = DEFAULT_RECORDING_DURATION,
    ) -> bool:
        """
        Start recording session.

        Args:
            output_file: Path where video will be saved
            duration: Recording duration in seconds (auto-stop after it)

        Returns:
            True if started successfully, False otherwise

        Example:
            session.start(Path("/recordings/video.mp4"), duration=600)
        """
        # Check if already recording
        if self.state != RecordingState.IDLE:
            self.logger.error(f"Cannot start - session in state: {self.state.value}")
            return False

        # Validate duration
        if duration <= 0:
            self.logger.error(f"Invalid duration: {duration}s (must be > 0)")
            return False

        self.logger.info(
            f"Starting recording session: {output_file.name} "
            f"({format_duration(duration)})",
        )

        # Update state
        self.state = RecordingState.STARTING
        self._output_file = output_file
        self._duration_limit = duration
        self._completed = False

        try:
            # Start camera recording
            success = self.camera.start_recording(
                output_file,
                duration=None,
            )  # We manage duration

            if not success:
                self.logger.error("Failed to start camera recording")
                self.state = RecordingState.ERROR
                self._trigger_error_callback("Failed to start camera")
                return False

            # Record start time
            self._start_time = time.time()

            # Update state
            self.state = RecordingState.RECORDING

            # Start monitoring thread
            self._start_monitoring()

            # Trigger callback
            self._trigger_start_callback()

            self.logger.info("Recording session started successfully")
            return True

        except Exception as e:
            self.logger.error(f"Error starting session: {e}", exc_info=True)
            self.state = RecordingState.ERROR
            self._trigger_error_callback(str(e))
            return False

    def stop(self) -> bool:
        """
        Stop recording session.

        Returns:
            True if stopped successfully, False if not recording

        Example:
            session.stop()
        """
        if self.state not in [RecordingState.RECORDING, RecordingState.STARTING]:
            self.logger.warning(
                f"Cannot stop - not recording (state: {self.state.value})",
            )
            return False

        self.logger.info("Stopping recording session...")

        # Update state
        self.state = RecordingState.STOPPING

        # Stop monitoring
        self._stop_monitoring()

        try:
            # Stop camera
            success = self.camera.stop_recording()

            if success:
                self.logger.info("Recording session stopped successfully")
                self.state = RecordingState.IDLE

                # Trigger completion callback if not already triggered
                if not self._completed:
                    self._completed = True
                    self._trigger_complete_callback()

                return True
            self.logger.warning("Camera stop returned failure")
            self.state = RecordingState.IDLE
            return False

        except Exception as e:
            self.logger.error(f"Error stopping session: {e}")
            self.state = RecordingState.ERROR
            self._trigger_error_callback(str(e))
            return False

    def get_elapsed_time(self) -> float:
        """
        Get elapsed recording time in seconds.

        Returns:
            Seconds since recording started, or 0.0 if not recording
        """
        if self.state != RecordingState.RECORDING or self._start_time is None:
            return 0.0

        return time.time() - self._start_time

    def get_remaining_time(self) -> float:
        """
        Get remaining recording time in seconds.

        Returns:
            Seconds until recording stops, or 0.0 if not recording
        """
        if self.state != RecordingState.RECORDING:
            return 0.0

        elapsed = self.get_elapsed_time()
        remaining = self._duration_limit - elapsed
        return max(0.0, remaining)

    def get_duration_limit(self) -> float:
        """
        Get the duration limit in seconds (auto-stop happens at this point).

        Returns:
            Duration limit
        """
        return self._duration_limit

    def _start_monitoring(self) -> None:
        """
        Start background monitoring thread.

        Monitors recording progress and triggers auto-stop.
        """
        self._monitor_stop_event.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_worker,
            daemon=True,
            name="RecordingMonitor",
        )
        self._monitor_thread.start()
        self.logger.debug("Monitoring thread started")

    def _stop_monitoring(self) -> None:
        """
        Stop monitoring thread safely.

        Sets stop event and waits for thread to exit. Verifies join
        completed successfully before clearing reference.

        Safe to call from monitor thread - detects and avoids self-join.
        """
        if self._monitor_thread and self._monitor_thread.is_alive():
            # If called from within the monitor thread itself (e.g., from
            # callback), we can't join ourselves. The thread will exit
            # naturally after breaking from its loop.
            if threading.current_thread() == self._monitor_thread:
                self.logger.debug("Monitor cleanup called from within monitor thread")
                self._monitor_thread = None
                return

            self._monitor_stop_event.set()
            self._monitor_thread.join(timeout=2.0)
            # Verify thread actually stopped
            if self._monitor_thread.is_alive():
                self.logger.warning(
                    "Monitoring thread did not stop within timeout (possible "
                    "deadlock or hang)",
                )
            else:
                self.logger.debug("Monitoring thread stopped")
            self._monitor_thread = None

    def _monitor_worker(self) -> None:
        """
        Background thread that monitors recording progress.

        Responsibilities:
        - Check remaining time
        - Auto-stop when duration limit reached
        - Monitor camera health
        """
        check_interval = 0.1  # Check every 100ms for responsiveness

        while not self._monitor_stop_event.wait(check_interval):
            if self.state != RecordingState.RECORDING:
                break

            try:
                remaining = self.get_remaining_time()

                # Check for auto-stop
                if remaining <= 0:
                    self.logger.info("Duration limit reached, auto-stopping")

                    # Stop monitoring thread first
                    # (we're in it, so just signal and exit)
                    self._monitor_stop_event.set()

                    # Update state
                    self.state = RecordingState.STOPPING

                    # Stop camera
                    try:
                        self.camera.stop_recording()
                    except Exception as e:
                        self.logger.error(f"Error stopping camera: {e}")

                    self.state = RecordingState.IDLE

                    # Trigger completion callback
                    if not self._completed:
                        self._completed = True
                        self._trigger_complete_callback()

                    break  # Exit monitoring loop

                # Check camera health every 5 seconds
                elapsed = self.get_elapsed_time()
                # Check every 5 seconds (50 * 0.1s)
                if int(elapsed * 10) % 50 == 0 and elapsed > 0:
                    health = self.camera.check_health()
                    if not health["is_healthy"]:
                        self.logger.error(
                            f"Camera health check failed: {health['error_message']}",
                        )
                        if health.get("critical", False):
                            self.logger.error("Critical camera error, stopping")
                            # WHY: Don't call stop() from monitor thread - would
                            # deadlock trying to join itself. Instead, follow the
                            # same pattern as auto-stop: signal, stop camera,
                            # trigger callback, and exit.
                            self._monitor_stop_event.set()
                            self.state = RecordingState.ERROR
                            try:
                                self.camera.stop_recording()
                            except Exception as e:
                                self.logger.error(
                                    f"Error stopping on error: {e}",
                                )
                            self._trigger_error_callback(health["error_message"])
                            break

            except Exception as e:
                self.logger.error(f"Error in monitoring thread: {e}")

    # =========================================================================
    # CALLBACK TRIGGERS
    # =========================================================================

    def _trigger_start_callback(self) -> None:
        """Trigger on_start callback"""
        if self.on_start:
            try:
                self.on_start()
            except Exception as e:
                self.logger.error(f"Error in start callback: {e}")

    def _trigger_complete_callback(self) -> None:
        """Trigger on_complete callback"""
        if self.on_complete:
            try:
                self.on_complete()
            except Exception as e:
                self.logger.error(f"Error in complete callback: {e}")

    def _trigger_error_callback(self, error_message: str) -> None:
        """Trigger on_error callback"""
        if self.on_error:
            try:
                self.on_error(error_message)
            except Exception as e:
                self.logger.error(f"Error in error callback: {e}")

    # =========================================================================
    # STATUS AND INFO
    # =========================================================================

    def get_status(self) -> Dict[str, Any]:
        """
        Get complete session status.

        Returns:
            Dictionary with status information
        """
        return {
            "state": self.state.value,
            "output_file": str(self._output_file) if self._output_file else None,
            "elapsed_time": self.get_elapsed_time(),
            "remaining_time": self.get_remaining_time(),
            "duration_limit": self._duration_limit,
        }

    def get_session_info(self) -> str:
        """
        Get human-readable session information.

        Returns:
            Formatted string with session details
        """
        if self.state == RecordingState.IDLE:
            return "No active recording session"

        status = self.get_status()

        info = [
            f"State: {status['state']}",
            f"File: {status['output_file']}",
            f"Elapsed: {format_duration(status['elapsed_time'])}",
            f"Remaining: {format_duration(status['remaining_time'])}",
        ]

        return "\n".join(info)

    def cleanup(self) -> None:
        """
        Stop session and clean up resources.

        Always call this when done with session!
        Safe to call multiple times - idempotent.
        """
        if self._cleaned_up:
            return

        self.logger.info("Cleaning up Recording Session")

        # Stop monitoring
        self._stop_monitoring()

        # Stop recording if active
        if self.state in [RecordingState.RECORDING, RecordingState.STARTING]:
            self.stop()

        self._cleaned_up = True
        self.logger.info("Recording Session cleanup complete")

    def __enter__(self):
        """
        Enter context manager.

        Usage:
            with RecordingSession(camera) as session:
                session.start(Path("video.mp4"))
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
                "RecordingSession not properly cleaned up - "
                "use 'with' statement or call cleanup() explicitly",
            )
            self.cleanup()
