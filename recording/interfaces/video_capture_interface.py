"""
Video Capture Interface

Abstract interface for video capture implementations.
Defines the contract that any video capture system must follow.

This demonstrates Dependency Inversion Principle - high-level code
(RecordingSession) depends on this abstraction, not on FFmpeg directly.

Why an interface?
1. Testability: Can use MockCapture instead of real FFmpeg
2. Flexibility: Easy to swap FFmpeg for other capture methods
3. Clear contract: Documents exactly what a capture system must do
"""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional


class VideoCaptureInterface(ABC):
    """
    Abstract base class for video capture systems.

    Any video capture implementation (FFmpeg, GStreamer, OpenCV, etc.)
    must implement all these methods to work with RecordingSession.
    """

    @abstractmethod
    def start_capture(
        self,
        output_dir: Path,
        duration: Optional[float] = None,
    ) -> bool:
        """
        Start capturing video as consecutive chunks.

        This should be NON-BLOCKING - returns immediately after starting.
        Video capture happens in background process/thread.

        Chunks are written into output_dir, named
        "<output_dir name>_part001.mp4", "..._part002.mp4", and so on,
        each CHUNK_DURATION seconds long (the last one may be shorter).

        Args:
            output_dir: Folder for this session's chunks (created if missing)
            duration: Optional max duration in seconds (None = infinite)

        Returns:
            True if capture started successfully, False otherwise

        Raises:
            CaptureError: If camera not available or other critical error

        Example:
            capture.start_capture(Path("recording/session_1"), duration=10800)
        """

    @abstractmethod
    def stop_capture(self) -> bool:
        """
        Stop current video capture.

        Should wait for capture process to finish cleanly, so the last
        (partial) chunk is complete and listed by get_completed_chunks().
        This may block briefly while file is being closed.

        Returns:
            True if stopped successfully, False if no capture was running

        Example:
            capture.stop_capture()  # Waits for file to be finalized
        """

    @abstractmethod
    def is_capturing(self) -> bool:
        """
        Check if currently capturing video.

        Returns:
            True if capture is active, False otherwise

        Example:
            if capture.is_capturing():
                print("Recording in progress")
        """

    @abstractmethod
    def get_capture_duration(self) -> float:
        """
        Get duration of current capture in seconds.

        Returns:
            Seconds since capture started, or 0.0 if not capturing

        Example:
            duration = capture.get_capture_duration()
            print(f"Recorded {duration:.1f} seconds")
        """

    @abstractmethod
    def get_completed_chunks(self) -> List[Path]:
        """
        Get the chunks closed so far in the current (or last) capture.

        A listed chunk is complete and will not change. After
        stop_capture() the list includes the last chunk. It is reset by
        the next start_capture().

        Returns:
            Chunk paths in recording order (empty list if none yet)

        Example:
            for chunk in capture.get_completed_chunks():
                print(f"Ready to upload: {chunk.name}")
        """

    @abstractmethod
    def get_output_file(self) -> Optional[Path]:
        """
        Get path to current output file.

        Returns:
            Path to output file if capturing, None otherwise

        Example:
            if capture.is_capturing():
                print(f"Recording to: {capture.get_output_file()}")
        """

    @abstractmethod
    def check_health(self) -> Dict[str, Any]:
        """
        Check health of capture process.

        Should return information about capture status, any errors,
        frame rate, etc. Used for monitoring during recording.

        Returns:
            Dictionary with health information:
            {
                'is_healthy': bool,
                'error_message': str or None,
                'frames_captured': int,
                'fps': float,
                'file_size_mb': float,
            }

        Example:
            health = capture.check_health()
            if not health['is_healthy']:
                print(f"Capture error: {health['error_message']}")
        """

    @abstractmethod
    def is_available(self) -> bool:
        """
        Check if video capture system is available.

        Should check:
        - Is capture software installed? (FFmpeg, etc.)
        - Is camera device present?
        - Are permissions correct?

        Returns:
            True if capture can be used, False otherwise

        Example:
            if not capture.is_available():
                print("ERROR: FFmpeg not installed")
        """

    @abstractmethod
    def cleanup(self) -> None:
        """
        Clean up resources and stop any active captures.

        Called when shutting down. Should:
        - Stop any active capture
        - Release camera device
        - Clean up temporary files

        This should never raise exceptions.

        Example:
            try:
                # ... use capture ...
            finally:
                capture.cleanup()  # Always cleanup
        """


class CaptureError(Exception):
    """
    Exception raised for video capture errors.

    Examples:
    - Camera not found
    - FFmpeg not installed
    - Disk full
    - Camera already in use
    """


class CameraNotFoundError(CaptureError):
    """Camera device not found or not accessible"""


class CameraBusyError(CaptureError):
    """Camera is already in use by another process"""


class StorageFullError(CaptureError):
    """Not enough disk space for recording"""


class CaptureProcessError(CaptureError):
    """Error in capture process (FFmpeg crashed, etc.)"""
