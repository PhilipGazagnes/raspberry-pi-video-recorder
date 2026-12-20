"""
Recording Session

Manages a single recording session: duration tracking, auto-stop, and
reporting each video chunk as soon as it is closed.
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

from config.settings import MAX_SESSION_DURATION
from recording.constants import RecordingState, format_duration
from recording.controllers.camera_manager import CameraManager

# Camera backstop limit = session limit + this margin (see start())
CAMERA_LIMIT_MARGIN_SECONDS = 30

# WHY stop a little early: the session limit is usually a whole number of
#   chunks (3 h = 18 x 10 min). Stopping exactly on the limit, polling and
#   SIGTERM delays let FFmpeg pass the chunk boundary and open one more
#   chunk of a few frames. Half a second early, the last chunk is complete.
STOP_EARLY_SECONDS = 0.5

# How often the monitor thread checks the camera's health
HEALTH_CHECK_INTERVAL_SECONDS = 5.0


class RecordingSession:
    """
    Manages a single recording session.

    Features:
    - Duration tracking (MAX_SESSION_DURATION by default)
    - Callbacks for state changes, and one per closed chunk
    - Auto-stop at duration limit

    Usage:
        session = RecordingSession(camera_manager)

        # Register callbacks
        session.on_chunk_complete = lambda chunk: print(f"Closed: {chunk}")
        session.on_complete = lambda: print("Recording complete")

        # Start recording
        session.start(Path("recording/session_1"), duration=600)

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
                session.start(Path("recording/session_1"))
                # ... recording happens ...
            # Cleanup guaranteed even if exception occurs

            # Using explicit cleanup (legacy)
            session = RecordingSession(camera)
            try:
                session.start(Path("recording/session_1"))
            finally:
                session.cleanup()
        """
        self.logger = logging.getLogger(__name__)
        self.camera = camera_manager

        # Session state
        self.state = RecordingState.IDLE
        self._output_dir: Optional[Path] = None
        self._start_time: Optional[float] = None
        self._duration_limit: float = MAX_SESSION_DURATION

        # Chunk reporting: how many closed chunks were already reported.
        # The lock stops the monitor thread and stop() from reporting the
        # same chunk twice.
        self._reported_chunks = 0
        self._chunk_lock = threading.Lock()

        # WHY a stop lock: stop() (button, main thread) and auto-stop (monitor
        #   thread) can fire at the same instant. Whoever takes the lock and
        #   still sees RECORDING does the stop; the other one backs off.
        self._stop_lock = threading.Lock()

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
        # Called once per closed chunk, in order (from the monitor thread,
        # or from the thread that calls stop() for the last chunk)
        self.on_chunk_complete: Optional[Callable[[Path], None]] = None

        self._cleaned_up = False

        self.logger.info("Recording Session initialized")

    def start(
        self,
        output_dir: Path,
        duration: float = MAX_SESSION_DURATION,
    ) -> bool:
        """
        Start recording session.

        Args:
            output_dir: Session folder where chunks will be written
            duration: Recording duration in seconds (auto-stop after it)

        Returns:
            True if started successfully, False otherwise

        Example:
            session.start(Path("/recordings/session_1"), duration=600)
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
            f"Starting recording session: {output_dir.name} "
            f"({format_duration(duration)})",
        )

        # Update state
        self.state = RecordingState.STARTING
        self._output_dir = output_dir
        self._duration_limit = duration
        self._completed = False
        self._reported_chunks = 0

        try:
            # WHY give the camera a longer limit than the session?
            # Context: this session's monitor thread stops the recording at
            #   the limit. The camera limit is only a backstop (bounded file
            #   size if the service hangs). It must come later, or the camera
            #   would stop first and look like a crash.
            # WHY take the start time BEFORE starting the camera: FFmpeg's
            #   clock starts at launch, and start_recording() then waits for
            #   the camera warm-up. Timed from after the warm-up, the session
            #   would stop ~1 s past a chunk boundary, leaving a ~1 s extra
            #   chunk (e.g. 4 videos for a 30-min session instead of 3).
            #   So the requested duration includes the warm-up (~1 s).
            # WHY time.monotonic(), not time.time(): the Pi has no clock
            #   battery. NTP may move the wall clock by hours after boot,
            #   which would end a session at once (or never). The monotonic
            #   clock only measures elapsed time and never jumps.
            started_at = time.monotonic()
            success = self.camera.start_recording(
                output_dir,
                duration=duration + CAMERA_LIMIT_MARGIN_SECONDS,
            )

            if not success:
                self.logger.error("Failed to start camera recording")
                self.state = RecordingState.ERROR
                self._trigger_error_callback("Failed to start camera")
                return False

            # Record start time
            self._start_time = started_at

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

        If the monitor thread is already auto-stopping, waits until it has
        finished (last chunk reported) instead of stopping twice.

        Returns:
            True if stopped successfully, False if not recording

        Example:
            session.stop()
        """
        with self._stop_lock:
            auto_stopping = self._is_auto_stopping()
            if not auto_stopping:
                if self.state not in [
                    RecordingState.RECORDING,
                    RecordingState.STARTING,
                ]:
                    self.logger.warning(
                        f"Cannot stop - not recording (state: {self.state.value})",
                    )
                    return False
                self.state = RecordingState.STOPPING

        if auto_stopping:
            self.logger.info("Auto-stop in progress, waiting for it to finish")
            monitor = self._monitor_thread
            if monitor is not None:
                monitor.join()
            return self.state == RecordingState.IDLE

        self.logger.info("Stopping recording session...")

        # Stop monitoring
        self._stop_monitoring()

        try:
            # Stop camera
            success = self.camera.stop_recording()

            if success:
                self.logger.info("Recording session stopped successfully")
                self.state = RecordingState.IDLE

                # The camera closed the last (partial) chunk: report it
                self._report_new_chunks()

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

        return time.monotonic() - self._start_time

    def get_remaining_time(self) -> float:
        """
        Get remaining recording time in seconds.

        Returns:
            Seconds until recording stops, or 0.0 if not recording
        """
        if self.state != RecordingState.RECORDING:
            return 0.0

        elapsed = self.get_elapsed_time()
        remaining = self._duration_limit - STOP_EARLY_SECONDS - elapsed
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
        - Report chunks as soon as they are closed
        - Check remaining time
        - Auto-stop when duration limit reached
        - Monitor camera health
        """
        check_interval = 0.1  # Check every 100ms for responsiveness
        last_health_check = time.monotonic()

        while not self._monitor_stop_event.wait(check_interval):
            if self.state != RecordingState.RECORDING:
                break

            try:
                self._report_new_chunks()

                remaining = self.get_remaining_time()

                # Check for auto-stop
                if remaining <= 0:
                    if not self._claim_stop(RecordingState.STOPPING):
                        break  # stop() got there first
                    self.logger.info("Duration limit reached, auto-stopping")

                    # Stop monitoring thread first
                    # (we're in it, so just signal and exit)
                    self._monitor_stop_event.set()

                    # Stop camera
                    try:
                        self.camera.stop_recording()
                    except Exception as e:
                        self.logger.error(f"Error stopping camera: {e}")

                    # Report the last (partial) chunk BEFORE going IDLE:
                    #   stop() waits for the monitor only while STOPPING
                    self._report_new_chunks()
                    self.state = RecordingState.IDLE

                    # Trigger completion callback
                    if not self._completed:
                        self._completed = True
                        self._trigger_complete_callback()

                    break  # Exit monitoring loop

                # Check camera health every 5 seconds (by timestamp: polls
                # drift, so counting polls would skip checks under load)
                now = time.monotonic()
                if now - last_health_check >= HEALTH_CHECK_INTERVAL_SECONDS:
                    last_health_check = now
                    # force: without it, the first result is returned forever
                    health = self.camera.check_health(force=True)
                    if not health["is_healthy"]:
                        self.logger.error(
                            f"Camera health check failed: {health['error_message']}",
                        )
                        critical = health.get("critical", False)
                        if critical and self._claim_stop(RecordingState.ERROR):
                            self.logger.error("Critical camera error, stopping")
                            # WHY: Don't call stop() from monitor thread - would
                            # deadlock trying to join itself. Instead, follow the
                            # same pattern as auto-stop: signal, stop camera,
                            # trigger callback, and exit.
                            self._monitor_stop_event.set()
                            try:
                                self.camera.stop_recording()
                            except Exception as e:
                                self.logger.error(
                                    f"Error stopping on error: {e}",
                                )
                            self._report_new_chunks()  # keep what was recorded
                            self._trigger_error_callback(health["error_message"])
                            break

            except Exception as e:
                self.logger.error(f"Error in monitoring thread: {e}")

    def _is_auto_stopping(self) -> bool:
        """True if the monitor thread is stopping the session right now."""
        monitor = self._monitor_thread
        return (
            self.state == RecordingState.STOPPING
            and monitor is not None
            and monitor.is_alive()
            and threading.current_thread() is not monitor
        )

    def _claim_stop(self, new_state: RecordingState) -> bool:
        """Monitor thread: take over the stop unless stop() already did."""
        with self._stop_lock:
            if self.state != RecordingState.RECORDING:
                return False
            self.state = new_state
            return True

    def _report_new_chunks(self) -> None:
        """Call on_chunk_complete for each chunk closed since last time."""
        with self._chunk_lock:
            chunks = self.camera.get_completed_chunks()
            for chunk in chunks[self._reported_chunks :]:
                self._reported_chunks += 1
                self.logger.info(
                    f"Chunk {self._reported_chunks} complete: {chunk.name}",
                )
                if self.on_chunk_complete:
                    try:
                        self.on_chunk_complete(chunk)
                    except Exception as e:
                        self.logger.error(f"Error in chunk callback: {e}")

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
            "output_dir": str(self._output_dir) if self._output_dir else None,
            "chunks_completed": self._reported_chunks,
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
            f"Folder: {status['output_dir']}",
            f"Chunks: {status['chunks_completed']}",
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
                session.start(Path("recording/session_1"))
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
