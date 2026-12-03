"""
Recorder Service

Main service coordinator for the video recording system.
This is the central orchestrator that wires all controllers together.

Architecture:
- Simple state tracking (no over-engineering)
- Direct controller coordination (no event bus abstraction)
- Background upload queue (one at a time, newest first)
- Background cleanup worker (automatic, hourly)
- Silent operation (no audio feedback)

State Flow:
    BOOTING → READY → RECORDING → PROCESSING → READY
                ↑                       ↓           ↑
                |                  (save to storage)|
                +------------ ERROR (with recovery)-+

Button Logic (short and long presses do the same thing):
- READY: Press = start recording
- RECORDING: Press = stop
- PROCESSING: Brief state while saving (2-3 seconds), button disabled
- ERROR: Press = attempt recovery

Upload Queue:
- Runs in background thread
- Processes pending videos (newest first, as storage lists them)
- One upload at a time
- Can run during new recordings
- Auto-retry on failure (wait 5min, retry when idle)
- Silent on success, logs failures
"""

import json
import logging
import logging.handlers
import os
import shutil
import signal
import sys
import threading
import time
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from config.settings import (
    CLEANUP_INTERVAL_SECONDS,
    CONTROL_FILE,
    DIR_RECORDING,
    HEARTBEAT_FILE,
    HEARTBEAT_INTERVAL,
    MAX_SESSION_DURATION,
    MIN_VIDEO_SIZE_BYTES,
    NETWORK_CHECK_INTERVAL,
    RESTART_COUNTER_FILE,
    STORAGE_BASE_PATH,
    YOUTUBE_CLEANUP_ENABLED,
    YOUTUBE_CLEANUP_INTERVAL_SECONDS,
    YOUTUBE_PLAYLIST_ID,
)
from core.network import check_internet_connectivity
from hardware import ButtonController, LEDController, LEDPattern
from recording import (
    CameraManager,
    RecordingSession,
    RecordingState,
    generate_filename,
    parse_chunk_name,
)
from storage import StorageController, VideoFile
from upload import UploadController, UploadStatus

# Pause after a video could not be marked as uploading (e.g. database error)
UPLOAD_SKIP_PAUSE_SECONDS = 30


def _held_parts(failed: List[VideoFile]) -> Callable[[VideoFile], bool]:
    """
    Make a test: is this video a later part of a session whose earlier
    part failed to upload? (Such a video must wait.)
    """
    first_failed: Dict[datetime, int] = {}
    for video in failed:
        chunk = parse_chunk_name(video.filename)
        if chunk:
            start, part = chunk
            first_failed[start] = min(part, first_failed.get(start, part))

    def held(video: VideoFile) -> bool:
        chunk = parse_chunk_name(video.filename)
        if chunk is None:
            return False
        start, part = chunk
        return start in first_failed and part > first_failed[start]

    return held


class SystemState(Enum):
    """System states - simple enum, no complex state machine needed."""

    BOOTING = "booting"
    READY = "ready"
    RECORDING = "recording"
    PROCESSING = "processing"  # Brief state while saving to storage
    ERROR = "error"


class RecorderService:
    """
    Main service coordinator.

    Wires together:
    - Hardware controllers (button, LEDs)
    - Recording system (camera, session)
    - Storage and upload
    - State management and error recovery
    - Background workers (upload queue, cleanup)

    Usage:
        service = RecorderService()
        service.run()  # Blocks until shutdown
    """

    def __init__(self):
        """Initialize all controllers and setup callbacks."""
        self.logger = logging.getLogger(__name__)
        self.logger.info("Initializing Recorder Service...")

        # State tracking
        self.state = SystemState.BOOTING
        self.state_start_time = time.time()
        self.running = False
        self.error_count = 0  # Track total errors (red LED activations)

        # Restart counter (persistent across service restarts)
        self.restart_counter_file = Path(RESTART_COUNTER_FILE)
        self.restart_count = self._increment_restart_counter()

        # Heartbeat setup for liveness monitoring
        self.heartbeat_file = Path(HEARTBEAT_FILE)
        self.last_heartbeat = time.time()

        # Remote control file for SSH/script commands
        self.control_file = Path(CONTROL_FILE)

        # Recording session tracking
        self.current_session: Optional[RecordingSession] = None
        self.current_session_dir: Optional[Path] = None
        # Set from start until the last chunk is saved (storage callbacks
        # must not change the state while a recording is in progress)
        self.recording_active = False
        # Why the session must end in ERROR (e.g. a chunk could not be saved)
        self.session_error: Optional[str] = None
        # Set by a worker thread to make the main loop stop the recording
        self.stop_requested = False
        # WHY a lock: the button (main thread) and auto-stop (monitor thread)
        #   can both end the session; only one may take it.
        self.session_lock = threading.Lock()

        # Uploads: the worker reads its work from storage (pending, then
        # failed videos that are due). Setting retry_all_failed makes it
        # retry every failed video now (internet back, service start).
        self.retry_all_failed = threading.Event()
        self.retry_all_failed.set()
        self.forced_retries: Set[Optional[int]] = set()  # video ids due now
        self.upload_backlog = 0  # videos waiting to upload (for metrics)
        self.upload_worker_thread: Optional[threading.Thread] = None
        self.currently_uploading: Optional[VideoFile] = None
        self.upload_lock = threading.Lock()

        # Cleanup worker
        self.cleanup_worker_thread: Optional[threading.Thread] = None
        self.last_cleanup_time = time.time()
        # WHY not right at start: a service restarting in a loop would
        #   spend API quota on every start. First run 10 minutes after start.
        self.last_youtube_cleanup_time = (
            time.time() - YOUTUBE_CLEANUP_INTERVAL_SECONDS + 600
        )

        # Network monitoring worker
        self.network_monitor_thread: Optional[threading.Thread] = None
        self.internet_connected = False  # Track internet connectivity status

        # Initialize hardware controllers
        self.logger.info("Initializing hardware controllers...")
        self.led = LEDController()
        self.button = ButtonController()

        # Initialize recording system
        self.logger.info("Initializing recording system...")
        self.camera = CameraManager()

        # Initialize storage and upload
        self.logger.info("Initializing storage and upload...")
        self.storage = StorageController()
        self.uploader = UploadController(playlist_id=YOUTUBE_PLAYLIST_ID)

        # Wire up callbacks
        self._setup_callbacks()

        # Register signal handlers for graceful shutdown
        signal.signal(signal.SIGTERM, self._signal_handler)
        signal.signal(signal.SIGINT, self._signal_handler)

        self.logger.info("Recorder Service initialized successfully")

    def _setup_callbacks(self):
        """Wire up all controller callbacks for event coordination."""
        # Button callback - handle all button presses
        self.button.register_callback(self._handle_button_press)

        # Storage callbacks - handle disk issues
        self.storage.on_disk_full = self._handle_disk_full
        self.storage.on_low_space = self._handle_low_space
        self.storage.on_storage_error = self._handle_storage_error

        # Recording session callbacks will be set when session starts
        # (on_complete callback)

    def run(self):
        """
        Main service loop.

        Runs until shutdown signal received.
        Monitors recording state, coordinates uploads.
        """
        self.running = True
        self.logger.info("Starting Recorder Service main loop...")

        # Save recordings left over from a crash or a failed save
        self._recover_unsaved_recordings()
        interrupted = self.storage.fail_interrupted_uploads()
        if interrupted:
            self.logger.warning(f"{interrupted} upload(s) cut off by a restart")

        # Start background workers
        self._start_upload_worker()
        self._start_cleanup_worker()
        self._start_network_monitor()

        # Transition from BOOTING to READY
        self._transition_to_ready()

        # Main loop - 10Hz update rate
        try:
            while self.running:
                self._update_loop()
                time.sleep(0.1)
        except KeyboardInterrupt:
            self.logger.info("Keyboard interrupt received")
        finally:
            self._shutdown()

    def _recover_unsaved_recordings(self):
        """
        Save any chunk left in the recording work folder.

        WHY at startup?
        Context: FFmpeg writes chunks into a session folder under the work
          folder, and each one is moved to pending/ when it is saved. A
          chunk still there means the service stopped mid-recording (crash,
          power loss) or its save failed. Saving it now gives it a DB row so
          it gets uploaded; a broken file fails validation and goes to
          corrupted/.
        """
        recording_dir = STORAGE_BASE_PATH / DIR_RECORDING
        if not recording_dir.is_dir():
            return

        # "*.mp4": single-file recordings from before chunking
        leftovers = sorted(recording_dir.glob("*/*.mp4"))
        leftovers += sorted(recording_dir.glob("*.mp4"))
        for leftover in leftovers:
            self.logger.warning(f"Recovering unsaved chunk: {leftover.name}")
            video = self.storage.save_recording(video_path=leftover)
            if video is None:
                self.logger.error(f"Could not recover {leftover.name}")

        for session_dir in recording_dir.iterdir():
            if session_dir.is_dir():
                self._remove_session_dir(session_dir)

    def _update_loop(self):
        """
        Main update loop - called 10 times per second.

        Monitors:
        - Recording session status
        - Upload queue
        - Error conditions
        """
        # Write heartbeat for liveness monitoring
        current_time = time.time()
        if current_time - self.last_heartbeat >= HEARTBEAT_INTERVAL:
            self._write_heartbeat()
            self.last_heartbeat = current_time

        # Check for remote control commands (SSH/script control)
        self._check_control_commands()

        # If recording, check session health
        if self.state == SystemState.RECORDING and self.current_session:
            # RecordingSession handles its own timing and auto-stop.
            # WHY also check the session's state?
            # Context: on auto-stop the session stops the camera, then saves
            #   the last chunk, then tells us. In between, the camera is off
            #   but nothing is wrong. Only a camera that stops while the
            #   session still records is a crash.
            session_state = self.current_session.state
            if self.stop_requested:
                self.stop_requested = False
                self._stop_recording()
            elif session_state == RecordingState.ERROR:
                # The session stopped itself on a critical camera error
                self._handle_recording_error("Camera error (see log)")
            elif session_state == RecordingState.RECORDING and (
                not self.camera.is_recording()
            ):
                self.logger.error("Camera stopped unexpectedly!")
                self._handle_recording_error("Camera stopped unexpectedly")

    def _increment_restart_counter(self) -> int:
        """
        Increment and persist restart counter.

        Reads current count from file, increments it, writes back.
        This survives service restarts to track total restart count.

        Returns:
            New restart count (int)
        """
        try:
            # Read current count (default to 0 if file doesn't exist)
            if self.restart_counter_file.exists():
                current_count = int(self.restart_counter_file.read_text().strip())
            else:
                current_count = 0

            # Increment and save
            new_count = current_count + 1
            self.restart_counter_file.write_text(str(new_count))
            self.logger.info(f"Service restart #{new_count}")
            return new_count

        except Exception as e:
            self.logger.error(f"Failed to update restart counter: {e}")
            return 0  # Default to 0 on error

    def _write_heartbeat(self):
        """
        Write heartbeat for liveness detection.

        Creates a JSON file with current system state that external
        watchdog can monitor. Atomic write prevents partial reads.

        Heartbeat data includes:
        - timestamp: Current time (ISO format)
        - uptime_seconds: Time since service started
        - state: Current system state (booting/ready/recording/etc)
        - recording_active: Whether currently recording
        - upload_queue_size: Videos waiting to upload, pending + failed
          (refreshed between uploads, not during one)
        - currently_uploading: Filename being uploaded (if any)
        - pid: Process ID for monitoring
        - error_count: Total errors since service start
        - restart_count: Total service restarts (persistent)
        - internet_connected: Whether internet is currently available
        """
        try:
            heartbeat = {
                "timestamp": datetime.now().isoformat(),
                "uptime_seconds": time.time() - self.state_start_time,
                "state": self.state.value,
                "recording_active": self.current_session is not None,
                "upload_queue_size": self.upload_backlog,
                "currently_uploading": (
                    self.currently_uploading.filename
                    if self.currently_uploading
                    else None
                ),
                "pid": os.getpid(),
                "error_count": self.error_count,
                "restart_count": self.restart_count,
                "internet_connected": self.internet_connected,
            }

            # Atomic write (write to temp file, then rename)
            # This prevents watchdog from reading partial/corrupted JSON
            tmp_file = self.heartbeat_file.with_suffix(".tmp")
            tmp_file.write_text(json.dumps(heartbeat, indent=2))
            tmp_file.rename(self.heartbeat_file)

        except Exception as e:
            # Never crash on heartbeat failure - just log and continue
            # Heartbeat is for monitoring, not critical functionality
            self.logger.warning(f"Failed to write heartbeat: {e}")

    def _check_control_commands(self):
        """
        Check for and process remote control commands.

        Monitors control file for commands sent via SSH/scripts.
        File-based approach: cheap to check (tmpfs), flexible, simple.

        Supported commands:
        - START: Start recording (like a button press in READY state)
        - STOP: Stop recording (like a button press in RECORDING state)
        - STATUS: Log current state (for debugging)

        WHY file-based control instead of signals or sockets:
        - Simple: echo "START" > /tmp/recorder_control.cmd
        - No parsing overhead (just read small text file)
        - Testable: can manually create file to test
        - tmpfs = RAM-backed, no disk I/O
        - Self-cleaning: file deleted after processing

        Performance impact: Negligible (~1µs Path.exists() check per loop)
        """
        if not self.control_file.exists():
            return  # No command waiting - most common case

        try:
            # Read command from file
            command = self.control_file.read_text().strip().upper()

            # Delete file immediately to prevent re-processing
            self.control_file.unlink()

            self.logger.info(f"Remote command received: {command}")

            # Process command using helper method
            self._process_remote_command(command)

        except Exception as e:
            # Never crash on control command failure
            self.logger.error(f"Failed to process control command: {e}")
            # Try to clean up the file even if processing failed
            try:
                if self.control_file.exists():
                    self.control_file.unlink()
            except Exception:  # noqa: S110
                # Silently ignore cleanup failures - already in error path
                # Main error already logged above
                pass

    def _process_remote_command(self, command: str):
        """
        Process a specific remote command.

        Separated from _check_control_commands to reduce complexity.

        Args:
            command: Command string (START, STOP, STATUS)
        """
        if command == "START":
            if self.state == SystemState.READY:
                self.logger.info("Remote START → starting recording")
                self._start_recording()
            else:
                self.logger.warning(
                    f"Remote START ignored - state is {self.state.value} "
                    "(must be READY)",
                )

        elif command == "STOP":
            if self.state == SystemState.RECORDING:
                self.logger.info("Remote STOP → stopping recording")
                self._stop_recording()
            else:
                self.logger.warning(
                    f"Remote STOP ignored - state is {self.state.value} "
                    "(must be RECORDING)",
                )

        elif command == "STATUS":
            self.logger.info(
                f"Remote STATUS → state: {self.state.value}, "
                f"recording: {self.current_session is not None}, "
                f"upload backlog: {self.upload_backlog}",
            )

        else:
            self.logger.warning(f"Unknown remote command: {command}")

    # =========================================================================
    # STATE TRANSITIONS
    # =========================================================================

    def _transition_to_ready(self):
        """
        Transition to READY state.

        Updates LED to green, enables button.
        Silent operation - no audio.
        """
        self.logger.info("Transitioning to READY state")
        self.state = SystemState.READY
        self.state_start_time = time.time()

        # Update LED status (silent - no audio)
        self.led.set_status(LEDPattern.READY)

        self.logger.info("System READY for recording")

    def _transition_to_recording(self):
        """Start recording session."""
        self.logger.info("Transitioning to RECORDING state")
        self.state = SystemState.RECORDING
        self.state_start_time = time.time()

        # Flash to indicate recording started, then show recording pattern
        self.led.flash_recording_started()

    def _transition_to_processing(self):
        """
        Transition to PROCESSING state (saving to storage).

        This is a BRIEF state (2-3 seconds) while:
        - Stopping FFmpeg
        - Moving file to storage
        - Saving metadata to database
        - Validating video

        Then immediately back to READY.
        """
        self.logger.info("Transitioning to PROCESSING state")
        self.state = SystemState.PROCESSING
        self.state_start_time = time.time()

        # Update LED to orange (brief busy indicator)
        self.led.set_status(LEDPattern.PROCESSING)

    def _transition_to_error(self, error_message: str):
        """
        Transition to ERROR state.

        Args:
            error_message: Description of error for logging
        """
        self.logger.error(f"Transitioning to ERROR state: {error_message}")
        self.error_count += 1  # Increment error counter for metrics
        self.state = SystemState.ERROR
        self.state_start_time = time.time()

        # Update hardware - red LED (silent - no audio)
        self.led.set_status(LEDPattern.ERROR)

    # =========================================================================
    # BUTTON PRESS HANDLING
    # =========================================================================

    def _handle_button_press(self, press_type: str):
        """
        Handle button press based on current state.

        Called by ButtonController when button pressed.

        Args:
            press_type: "short" or "long" (both trigger the same action)
        """
        # WHY ignore the press type?
        # Context: ButtonController stays generic and still reports
        #   short vs long presses. This service has one action per state,
        #   so a long press is just a press (a user holding the button
        #   too long still gets what they expect).
        self.logger.info(f"Button press: {press_type} in state {self.state.value}")

        if self.state == SystemState.READY:
            # Immediate LED feedback (button acknowledged), camera init ~1s
            self.led.flash_starting()
            self._start_recording()
        elif self.state == SystemState.RECORDING:
            self._stop_recording()
        elif self.state == SystemState.PROCESSING:
            # Must wait for storage save to complete (2-3 seconds)
            self.logger.debug("Press ignored in PROCESSING state (busy)")
        elif self.state == SystemState.ERROR:
            self._attempt_recovery()

    # =========================================================================
    # RECORDING OPERATIONS
    # =========================================================================

    def _start_recording(self):
        """
        Start a new recording session.

        Steps:
        1. Check storage space
        2. Create the session folder for the chunks
        3. Create recording session
        4. Start camera
        5. Transition to RECORDING state
        """
        self.logger.info("Starting new recording session")

        # Check storage space
        if not self.storage.check_space():
            self.logger.error("Insufficient storage space!")
            self._handle_disk_full()
            return

        # Check camera is ready
        if not self.camera.is_ready():
            self.logger.error("Camera not ready!")
            self._transition_to_error("Camera not available")
            return

        # FFmpeg writes the chunks into a session folder in the work folder;
        # each closed chunk is moved to pending/ by storage. The folder name
        # is a timestamp with milliseconds, so it is unique.
        recording_dir = STORAGE_BASE_PATH / DIR_RECORDING
        session_dir = generate_filename(recording_dir, extension="mp4").with_suffix("")
        self.current_session_dir = session_dir
        self.session_error = None
        self.stop_requested = False
        self.recording_active = True

        # Create recording session
        self.current_session = RecordingSession(camera_manager=self.camera)

        # Setup session callbacks
        self.current_session.on_chunk_complete = self._save_chunk
        self.current_session.on_complete = self._handle_recording_complete

        # Start recording
        success = self.current_session.start(
            output_dir=session_dir,
            duration=MAX_SESSION_DURATION,
        )

        if not success:
            self.logger.error("Failed to start recording session")
            self.recording_active = False
            self._transition_to_error("Failed to start recording")
            self.current_session = None
            self.current_session_dir = None
            return

        # Success - transition to RECORDING
        self._transition_to_recording()

        self.logger.info(f"Recording started: {session_dir.name}")

    def _save_chunk(self, chunk: Path) -> None:
        """
        Save a closed chunk to storage; the upload worker then uploads it.

        Called by RecordingSession for each chunk, while recording goes on
        (the last chunk is saved when the recording stops).
        """
        # WHY drop a tiny trailing chunk: a stop just after a chunk boundary
        #   leaves a chunk of a second or less. It fails the minimum size
        #   check and would turn a normal stop into an error, for a second
        #   of video. A tiny first chunk is kept: it is the whole recording.
        is_first = chunk.stem.endswith("_part001")
        if not is_first and chunk.stat().st_size < MIN_VIDEO_SIZE_BYTES:
            self.logger.info(f"Dropping tiny last chunk: {chunk.name}")
            chunk.unlink()
            return

        video = self.storage.save_recording(video_path=chunk)
        if video is None:
            self.session_error = self.session_error or "a chunk could not be saved"
            self.logger.error(f"Failed to save chunk: {chunk.name}")
            return
        self.logger.info(f"Chunk saved to storage: {video.filename}")

    def _remove_session_dir(self, session_dir: Path) -> None:
        """
        Delete a session folder once all its chunks are saved.

        Only FFmpeg's chunk list and log are left in it then. A folder that
        still holds a chunk (its save failed) is kept for the next start.
        """
        if any(session_dir.glob("*.mp4")):
            self.logger.warning(f"Keeping {session_dir.name}: unsaved chunks left")
            return
        shutil.rmtree(session_dir, ignore_errors=True)

    def _stop_recording(self):
        """
        Stop current recording session.

        Steps:
        1. Transition to PROCESSING (orange LED)
        2. Stop recording session (the last chunk is saved by _save_chunk)
        3. Remove the session folder
        4. Transition to READY immediately (uploads go on in the background)
        """
        # Take the session and clear the references under the lock, so a
        # button press and auto-stop at the same instant cannot both stop it.
        # The lock is held only for this: session.stop() below may wait for
        # the monitor thread, which may itself be calling this method.
        with self.session_lock:
            session = self.current_session
            session_dir = self.current_session_dir
            self.current_session = None
            self.current_session_dir = None
        if not session:
            self.logger.debug("No active session to stop")
            return

        self.logger.info("Stopping recording session")

        # Transition to PROCESSING first (orange LED while saving)
        self._transition_to_processing()

        # WHY detach on_complete before stopping?
        # Context: session.stop() fires on_complete, which is wired to the
        #   auto-stop handler. On a manual stop that would log a false
        #   "duration limit" stop and re-enter this method for nothing.
        session.on_complete = None
        if session.state != RecordingState.IDLE:  # auto-stop already stopped it
            session.stop()  # waits for an auto-stop already in progress
        session.cleanup()  # Clean up monitoring thread and resources

        if session_dir:
            self._remove_session_dir(session_dir)
        self.recording_active = False

        if self.session_error:
            self._transition_to_error(f"Storage error: {self.session_error}")
            return

        # Immediately back to READY (green LED)
        # Upload happens in background, invisible to user
        self._transition_to_ready()

    def _handle_recording_complete(self):
        """
        Handle automatic recording completion.

        Called by RecordingSession when duration limit reached.
        Same as manual stop.
        """
        self.logger.info("Recording completed automatically (duration limit)")
        self._stop_recording()

    def _handle_recording_error(self, error_message: str):
        """
        Handle recording error.

        Args:
            error_message: Description of error
        """
        self.logger.error(f"Recording error: {error_message}")

        with self.session_lock:
            session = self.current_session
            session_dir = self.current_session_dir
            self.current_session = None
            self.current_session_dir = None

        # Stop session if still active (it may have stopped itself)
        if session:
            session.on_complete = None
            if session.state in (RecordingState.RECORDING, RecordingState.STARTING):
                session.stop()
            session.cleanup()  # Clean up monitoring thread

        # Clean up (chunks already closed were saved by _save_chunk)
        if session_dir:
            self._remove_session_dir(session_dir)
        self.recording_active = False

        # Transition to error state
        self._transition_to_error(error_message)

    # =========================================================================
    # UPLOAD QUEUE OPERATIONS
    # =========================================================================

    def _start_upload_worker(self):
        """Start background upload queue worker thread."""
        self.logger.info("Starting upload queue worker...")
        self.upload_worker_thread = threading.Thread(
            target=self._upload_worker,
            daemon=True,
            name="UploadWorker",
        )
        self.upload_worker_thread.start()

    def _upload_worker(self):
        """
        Background worker that uploads videos, one at a time.

        Each pass picks one video, then looks again (a chunk closed in the
        meantime is not stuck behind a long list):
        - the oldest pending video (part 1 before part 2)
        - else the oldest failed video whose retry is due
        Runs during recordings too. Retries never stop (see next_retry_at).
        """
        self.logger.info("Upload worker thread started")

        while self.running:
            try:
                video = self._next_upload()
                if video is None:
                    # WHY the YouTube cleanup runs here: idle, this thread is
                    #   the only one using the YouTube client (not thread-safe)
                    self._run_youtube_cleanup_if_due()
                    time.sleep(1.0)  # Nothing to do yet
                    continue
                self._process_upload(video)

            except Exception as e:
                self.logger.error(f"Upload worker error: {e}", exc_info=True)
                time.sleep(5)  # Brief pause before retry

        self.logger.info("Upload worker thread stopped")

    def _next_upload(self) -> Optional[VideoFile]:
        """The video to upload next, or None if nothing is due."""
        pending = self.storage.get_pending_uploads()
        failed = self.storage.get_retry_queue()
        self.upload_backlog = len(pending) + len(failed)

        # WHY hold later parts: if part 1 failed, uploading part 2 now
        #   would put the parts on YouTube out of order. Later parts of
        #   that session wait until part 1 is retried and uploaded.
        held = _held_parts(failed)
        pending = [v for v in pending if not held(v)]
        failed = [v for v in failed if not held(v)]
        if pending:
            return pending[0]

        if self.retry_all_failed.is_set():
            # Make every failed video due now, once each
            self.retry_all_failed.clear()
            self.forced_retries = {video.id for video in failed}
        now = datetime.now()
        for video in failed:
            next_retry = video.next_retry_at
            forced = video.id in self.forced_retries
            if forced or next_retry is None or next_retry <= now:
                self.forced_retries.discard(video.id)
                return video
        return None

    def _process_upload(self, video: VideoFile):
        """
        Process a single video upload.

        Coordinates storage, upload status, and LED feedback:
        - Marks upload started in database
        - Activates BLUE LED (blinks during upload)
        - Uploads to YouTube with automatic retry on failure
        - Marks upload success/failed in database
        - Always deactivates BLUE LED in finally block

        Args:
            video: VideoFile to upload

        LED Behavior:
            - BLUE LED blinks continuously while upload is in progress
            - BLUE LED turns off immediately when upload completes (success/failure)
            - Blinking at 0.5s interval (on 0.25s, off 0.25s)
        """
        with self.upload_lock:
            self.currently_uploading = video

        try:
            self.logger.info(f"Starting upload: {video.filename}")

            # Mark upload started and activate BLUE LED
            if not self.storage.mark_upload_started(video):
                # WHY pause: the video stays pending, so the worker would
                #   pick it again at once and upload it in a loop
                self.logger.error(f"Skipping upload of {video.filename} for now")
                time.sleep(UPLOAD_SKIP_PAUSE_SECONDS)
                return
            self.led.set_upload_active(True)

            # Title: the session's start time and the chunk's part number,
            # both read from the chunk's name (a single-file recording from
            # before chunking has no part: use its save time)
            chunk = parse_chunk_name(video.filename)
            started_at, part = chunk if chunk else (video.created_at, None)

            # Upload video
            result = self.uploader.upload_video(
                video_path=str(video.filepath),
                timestamp=started_at.strftime("%Y-%m-%d %H:%M:%S"),
                part=part,
            )

            if result.success:
                video_url = f"https://www.youtube.com/watch?v={result.video_id}"
                self.logger.info(
                    f"Upload successful: {video.filename} → {video_url}",
                )

                # Mark as uploaded in storage
                self.storage.mark_upload_success(video, video_url)

                # Silent on success - no audio feedback

            else:
                # Upload failed
                error_msg = result.error_message or "Unknown error"
                self.logger.error(f"Upload failed: {video.filename} - {error_msg}")

                if result.status == UploadStatus.INVALID_FILE:
                    # Missing, too small, too large: retrying cannot help
                    self.storage.mark_upload_rejected(video, error_msg)
                else:
                    # The worker retries it when due (see next_retry_at)
                    self.storage.mark_upload_failed(video, error_msg)

        except Exception as e:
            self.logger.error(
                f"Upload exception: {video.filename} - {e}",
                exc_info=True,
            )
            self.storage.mark_upload_failed(video, str(e))

        finally:
            # Deactivate BLUE LED when upload completes
            self.led.set_upload_active(False)

            with self.upload_lock:
                self.currently_uploading = None

    # =========================================================================
    # CLEANUP OPERATIONS
    # =========================================================================

    def _start_cleanup_worker(self):
        """Start background cleanup worker thread."""
        self.logger.info("Starting cleanup worker...")
        self.cleanup_worker_thread = threading.Thread(
            target=self._cleanup_worker,
            daemon=True,
            name="CleanupWorker",
        )
        self.cleanup_worker_thread.start()

    def _cleanup_worker(self):
        """
        Background worker for automatic cleanup.

        Runs every hour:
        - Deletes uploaded videos after 7 days
        - Deletes oldest videos if more than 30 uploaded
        - Keeps disk space available
        """
        self.logger.info("Cleanup worker thread started")

        while self.running:
            try:
                # Wait until cleanup interval
                time_since_last = time.time() - self.last_cleanup_time

                if time_since_last >= CLEANUP_INTERVAL_SECONDS:
                    self.logger.info("Running automatic cleanup...")

                    # Run cleanup
                    deleted_count = self.storage.cleanup_old_videos(dry_run=False)

                    if deleted_count > 0:
                        self.logger.info(
                            f"Cleanup complete: deleted {deleted_count} videos",
                        )
                    else:
                        self.logger.debug("Cleanup complete: no videos to delete")

                    self.last_cleanup_time = time.time()

                # Sleep for 1 minute, then check again
                time.sleep(60)

            except Exception as e:
                self.logger.error(f"Cleanup worker error: {e}", exc_info=True)
                time.sleep(60)

        self.logger.info("Cleanup worker thread stopped")

    def _run_youtube_cleanup_if_due(self) -> None:
        """
        Once a day, delete old unliked videos from the YouTube playlist.

        Called by the upload worker when it has nothing to upload. Needs
        the internet; if the playlist cannot be read, tries again a minute
        later.
        """
        if not YOUTUBE_CLEANUP_ENABLED or not self.internet_connected:
            return
        now = time.time()
        if now - self.last_youtube_cleanup_time < YOUTUBE_CLEANUP_INTERVAL_SECONDS:
            return
        if self.uploader.cleanup_unliked_videos() is None:
            # Retry in a minute: pretend the last run was a day minus 60 s ago
            self.last_youtube_cleanup_time = now - YOUTUBE_CLEANUP_INTERVAL_SECONDS + 60
        else:
            self.last_youtube_cleanup_time = now

    # =========================================================================
    # NETWORK MONITORING
    # =========================================================================

    def _start_network_monitor(self):
        """Start background network monitoring thread."""
        self.logger.info("Starting network monitor...")
        self.network_monitor_thread = threading.Thread(
            target=self._network_monitor_worker,
            daemon=True,
            name="NetworkMonitor",
        )
        self.network_monitor_thread.start()

    def _network_monitor_worker(self):
        """
        Background worker for network connectivity monitoring.

        Runs continuously:
        - Checks internet connectivity every NETWORK_CHECK_INTERVAL seconds
        - Updates WHITE LED status based on connectivity
        - Silent operation - just tracks and updates LED
        """
        self.logger.info("Network monitor thread started")
        first_check = True  # the service start already retries failed uploads

        while self.running:
            try:
                # Check internet connectivity
                is_connected = check_internet_connectivity()

                # Internet back: retry every failed upload now, without
                # waiting for each one's backoff delay
                if is_connected and not self.internet_connected and not first_check:
                    self.logger.info("Internet is back, retrying failed uploads")
                    self.retry_all_failed.set()
                first_check = False

                # Store status for metrics
                self.internet_connected = is_connected

                # Update WHITE LED status
                self.led.set_network_status(is_connected)

                # Log state changes for debugging
                if is_connected:
                    self.logger.debug("Internet: available")
                else:
                    self.logger.debug("Internet: unavailable")

                # Sleep for the configured interval
                time.sleep(NETWORK_CHECK_INTERVAL)

            except Exception as e:
                self.logger.error(f"Network monitor error: {e}", exc_info=True)
                time.sleep(NETWORK_CHECK_INTERVAL)

        self.logger.info("Network monitor thread stopped")

    # =========================================================================
    # STORAGE ERROR HANDLERS
    # =========================================================================

    def _handle_disk_full(self):
        """Handle disk full condition."""
        self.logger.error("Disk full!")
        if self.recording_active:
            # WHY not ERROR right away: FFmpeg would keep recording behind a
            #   red LED. The main loop stops the recording, then shows ERROR.
            self.session_error = "disk full"
            self.stop_requested = True
            return
        self._transition_to_error("Disk full")

    def _handle_low_space(self):
        """Handle low disk space warning."""
        self.logger.warning("Low disk space warning")
        # Don't transition to error, just log
        # Cleanup worker will handle it

    def _handle_storage_error(self, error_message: str):
        """
        Handle storage error.

        Args:
            error_message: Description of error
        """
        self.logger.error(f"Storage error: {error_message}")
        if self.recording_active:
            # _save_chunk records the failure; the session ends in ERROR
            return
        self._transition_to_error(f"Storage error: {error_message}")

    # =========================================================================
    # ERROR RECOVERY
    # =========================================================================

    def _attempt_recovery(self):
        """
        Attempt to recover from ERROR state.

        Checks:
        1. Storage space available
        2. Camera available

        If all checks pass, transition to READY.
        """
        self.logger.info("Attempting recovery from ERROR state...")

        # Check storage
        if not self.storage.check_space():
            self.logger.error("Recovery failed: Still no disk space")
            return

        # Check camera
        if not self.camera.is_ready():
            self.logger.error("Recovery failed: Camera still not ready")
            return

        # All checks passed - recover to READY
        self.logger.info("Recovery successful!")
        self._transition_to_ready()

    # =========================================================================
    # SHUTDOWN HANDLING
    # =========================================================================

    def _signal_handler(self, signum, _frame):
        """
        Handle shutdown signals.

        Args:
            signum: Signal number
            _frame: Current stack frame (unused, required by signal API)
        """
        signal_name = signal.Signals(signum).name
        self.logger.info(f"Received signal {signal_name}, shutting down...")
        self.running = False

    def _shutdown(self):
        """
        Graceful shutdown.

        Stops recording, waits for upload to finish, cleans up hardware.
        """
        self.logger.info("Shutting down Recorder Service...")

        # Stop recording if active
        if self.current_session:
            self.logger.info("Stopping active recording session...")
            self.current_session.stop()
            self.current_session.cleanup()  # Clean up monitoring thread
            self.current_session = None

        # Wait for current upload to finish (with timeout)
        if self.currently_uploading:
            self.logger.info(
                f"Waiting for upload to complete: {self.currently_uploading.filename}",
            )
            # Wait up to 30 seconds for upload to finish
            for _ in range(30):
                if not self.currently_uploading:
                    break
                time.sleep(1)

            if self.currently_uploading:
                self.logger.warning(
                    f"Upload still running after timeout: "
                    f"{self.currently_uploading.filename}",
                )

        # Wait for worker threads to stop
        if self.upload_worker_thread and self.upload_worker_thread.is_alive():
            self.logger.info("Waiting for upload worker to stop...")
            self.upload_worker_thread.join(timeout=5.0)

        if self.cleanup_worker_thread and self.cleanup_worker_thread.is_alive():
            self.logger.info("Waiting for cleanup worker to stop...")
            self.cleanup_worker_thread.join(timeout=5.0)

        if self.network_monitor_thread and self.network_monitor_thread.is_alive():
            self.logger.info("Waiting for network monitor to stop...")
            self.network_monitor_thread.join(timeout=5.0)

        # Clean up hardware
        self.logger.info("Cleaning up hardware...")
        self.led.cleanup()
        self.button.cleanup()
        self.camera.cleanup()

        self.logger.info("Recorder Service shutdown complete")


def setup_logging():
    """
    Setup logging with rotation.

    Logs to both console and file with rotation:
    - Daily rotation
    - Keep 7 days of logs
    - Max 10MB per file
    """
    # Create logger
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)

    # Console handler (stdout)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_format = logging.Formatter(
        "%(message)s | %(name)s | %(levelname)s",
    )
    console_handler.setFormatter(console_format)
    logger.addHandler(console_handler)  # File handler with rotation
    # Rotates daily, keeps 7 days
    # Define format once for both try and except blocks
    file_format = logging.Formatter(
        "%(message)s | %(name)s | %(levelname)s",
    )

    log_file = "/var/log/recorder/service.log"
    try:
        file_handler = logging.handlers.TimedRotatingFileHandler(
            log_file,
            when="midnight",
            interval=1,
            backupCount=7,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(file_format)
        logger.addHandler(file_handler)
    except (PermissionError, FileNotFoundError):
        # Fallback to local logs directory if /var/log not writable
        # Create logs directory if it doesn't exist
        from pathlib import Path

        logs_dir = Path("logs")
        logs_dir.mkdir(exist_ok=True)

        fallback_log = logs_dir / "recorder-service.log"
        logger.warning(
            f"Cannot write to {log_file}, using fallback: {fallback_log}",
        )
        logger.info(
            "To fix: sudo mkdir -p /var/log/recorder && "
            "sudo chown $(whoami) /var/log/recorder",
        )

        file_handler = logging.handlers.TimedRotatingFileHandler(
            str(fallback_log),
            when="midnight",
            interval=1,
            backupCount=7,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(file_format)
        logger.addHandler(file_handler)


def main():
    """
    Main entry point for the service.

    Sets up logging and runs the service.
    """
    # Setup logging
    setup_logging()

    logger = logging.getLogger(__name__)
    logger.info("=" * 60)
    logger.info("Raspberry Pi Video Recorder Service Starting")
    logger.info("=" * 60)

    # Create and run service
    try:
        service = RecorderService()
        service.run()
    except Exception as e:
        logger.critical(f"Fatal error in main: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
