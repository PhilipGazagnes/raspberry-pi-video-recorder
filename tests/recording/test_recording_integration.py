"""
Recording Module Integration Tests

Focused tests following CLAUDE.md: simplicity first, top priorities only.

Tests cover:
1. Mock capture works correctly
2. Camera manager basic operations
3. Recording session lifecycle
4. Factory creates correct implementations
5. Duration tracking and auto-stop
"""

import tempfile
import time
from datetime import datetime
from pathlib import Path

import pytest

# Import constants
from recording import parse_chunk_name
from recording.constants import CHUNK_LIST_NAME, RecordingState

# Import controllers
from recording.controllers.camera_manager import CameraManager
from recording.controllers.recording_session import RecordingSession

# Import factory
from recording.factory import RecordingFactory, create_capture

# Import implementations
from recording.implementations.ffmpeg_capture import FFmpegCapture
from recording.implementations.mock_capture import MockCapture

# Import interfaces
from recording.interfaces.video_capture_interface import (
    CaptureError,
)

# =============================================================================
# TEST FIXTURES
# =============================================================================


@pytest.fixture
def temp_output_dir():
    """Create a temporary directory for test recordings"""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def mock_capture():
    """Create a mock capture instance with fast timing"""
    capture = MockCapture(simulate_timing=False)
    yield capture
    capture.cleanup()


@pytest.fixture
def camera_manager(mock_capture):
    """Create a camera manager with mock capture"""
    manager = CameraManager(capture=mock_capture)
    yield manager
    manager.cleanup()


# =============================================================================
# MOCK CAPTURE TESTS
# =============================================================================


class TestMockCapture:
    """Test mock capture implementation"""

    def test_mock_capture_initialization(self):
        """MockCapture initializes correctly"""
        capture = MockCapture(simulate_timing=False)

        assert capture.is_capturing() is False
        assert capture.is_available() is True
        assert capture.get_capture_duration() == 0.0

        capture.cleanup()

    def test_start_capture(self, mock_capture, temp_output_dir):
        """MockCapture can start capturing"""
        output_file = temp_output_dir / "session"

        result = mock_capture.start_capture(output_file, duration=10)

        assert result is True
        assert mock_capture.is_capturing() is True
        assert mock_capture.get_output_file() == output_file

    def test_stop_capture(self, mock_capture, temp_output_dir):
        """MockCapture can stop capturing"""
        output_file = temp_output_dir / "session"

        # Start then stop
        mock_capture.start_capture(output_file, duration=10)
        result = mock_capture.stop_capture()

        assert result is True
        assert mock_capture.is_capturing() is False
        assert output_file.exists()

    def test_capture_creates_chunk(self, mock_capture, temp_output_dir):
        """MockCapture writes one chunk per capture (fast mode)"""
        session_dir = temp_output_dir / "session"

        mock_capture.start_capture(session_dir, duration=10)
        mock_capture.stop_capture()

        chunks = mock_capture.get_completed_chunks()
        assert chunks == [session_dir / "session_part001.mp4"]
        assert chunks[0].stat().st_size > 0

    def test_get_capture_duration(self, mock_capture, temp_output_dir):
        """MockCapture tracks duration"""
        output_file = temp_output_dir / "session"

        mock_capture.start_capture(output_file, duration=10)

        # Without timing simulation, should return target duration
        duration = mock_capture.get_capture_duration()
        assert duration == 10.0

        mock_capture.stop_capture()

    def test_check_health(self, mock_capture, temp_output_dir):
        """MockCapture health check works"""
        output_file = temp_output_dir / "session"

        # Start capture
        mock_capture.start_capture(output_file, duration=10)

        # Check health
        health = mock_capture.check_health()

        assert "is_healthy" in health
        assert "error_message" in health
        assert "frames_captured" in health
        assert "fps" in health
        assert health["is_healthy"] is True

        mock_capture.stop_capture()

    def test_cannot_start_while_capturing(self, mock_capture, temp_output_dir):
        """MockCapture prevents starting while already capturing"""
        output_file1 = temp_output_dir / "video1.mp4"
        output_file2 = temp_output_dir / "video2.mp4"

        # Start first capture
        mock_capture.start_capture(output_file1, duration=10)

        # Try to start second capture - should fail
        result = mock_capture.start_capture(output_file2, duration=10)

        assert result is False
        assert mock_capture.get_output_file() == output_file1

        mock_capture.stop_capture()

    def test_simulate_start_failure(self, mock_capture, temp_output_dir):
        """MockCapture can simulate start failure"""
        output_file = temp_output_dir / "session"

        # Configure to fail
        mock_capture.simulate_start_failure()

        # Should raise error
        with pytest.raises(CaptureError):
            mock_capture.start_capture(output_file, duration=10)

    def test_reset_test_config(self, mock_capture, temp_output_dir):
        """MockCapture can reset test configuration"""
        output_file = temp_output_dir / "session"

        # Configure to fail
        mock_capture.simulate_start_failure()

        # Reset
        mock_capture.reset_test_config()

        # Should work now
        result = mock_capture.start_capture(output_file, duration=10)
        assert result is True

        mock_capture.stop_capture()


# =============================================================================
# CAMERA MANAGER TESTS
# =============================================================================


class TestCameraManager:
    """Test camera manager"""

    def test_camera_manager_initialization(self, mock_capture):
        """CameraManager initializes correctly"""
        manager = CameraManager(capture=mock_capture)

        assert manager.is_ready() is True
        assert manager.is_recording() is False

        manager.cleanup()

    def test_start_recording(self, camera_manager, temp_output_dir):
        """CameraManager can start recording"""
        output_file = temp_output_dir / "session"

        result = camera_manager.start_recording(output_file, duration=600)

        assert result is True
        assert camera_manager.is_recording() is True

    def test_stop_recording(self, camera_manager, temp_output_dir):
        """CameraManager can stop recording"""
        output_file = temp_output_dir / "session"

        # Start then stop
        camera_manager.start_recording(output_file, duration=600)
        result = camera_manager.stop_recording()

        assert result is True
        assert camera_manager.is_recording() is False

    def test_get_status(self, camera_manager, temp_output_dir):
        """CameraManager provides status"""
        output_file = temp_output_dir / "session"

        camera_manager.start_recording(output_file, duration=600)

        status = camera_manager.get_status()

        assert status is not None
        assert "is_recording" in status
        assert status["is_recording"] is True

    def test_check_health(self, camera_manager, temp_output_dir):
        """CameraManager health check works"""
        output_file = temp_output_dir / "session"

        camera_manager.start_recording(output_file, duration=600)

        health = camera_manager.check_health()

        assert health is not None
        assert "is_healthy" in health


# =============================================================================
# RECORDING SESSION TESTS
# =============================================================================


class TestRecordingSession:
    """Test recording session"""

    def test_recording_session_initialization(self, camera_manager):
        """RecordingSession initializes correctly"""
        session = RecordingSession(camera_manager)

        assert session.state == RecordingState.IDLE
        assert session.get_elapsed_time() == 0.0
        assert session.get_remaining_time() == 0.0

    def test_start_session(self, camera_manager, temp_output_dir):
        """RecordingSession can start"""
        session = RecordingSession(camera_manager)
        output_file = temp_output_dir / "session"

        result = session.start(output_file, duration=600)

        assert result is True
        assert session.state == RecordingState.RECORDING

    def test_stop_session(self, camera_manager, temp_output_dir):
        """RecordingSession can stop"""
        session = RecordingSession(camera_manager)
        output_file = temp_output_dir / "session"

        # Start then stop
        session.start(output_file, duration=600)
        result = session.stop()

        assert result is True
        # Session goes back to IDLE after stopping
        assert session.state == RecordingState.IDLE

    def test_callbacks(self, camera_manager, temp_output_dir):
        """RecordingSession callbacks are triggered"""
        session = RecordingSession(camera_manager)
        output_file = temp_output_dir / "session"

        # Track callback invocations
        callbacks_called = {"start": False, "complete": False}

        def on_start():
            callbacks_called["start"] = True

        def on_complete():
            callbacks_called["complete"] = True

        # Register callbacks
        session.on_start = on_start
        session.on_complete = on_complete

        # Start and stop
        session.start(output_file, duration=600)
        session.stop()

        # Callbacks should have been called
        assert callbacks_called["start"] is True
        assert callbacks_called["complete"] is True

    def test_get_status(self, camera_manager, temp_output_dir):
        """RecordingSession provides status information"""
        session = RecordingSession(camera_manager)
        output_file = temp_output_dir / "session"

        session.start(output_file, duration=600)

        status = session.get_status()

        assert status is not None
        assert "state" in status
        assert "elapsed_time" in status
        assert "remaining_time" in status
        assert status["state"] == RecordingState.RECORDING.value


# =============================================================================
# CHUNK TESTS
# =============================================================================


class TestChunks:
    """A session is cut into chunks; each is reported once, in order"""

    def test_mock_closes_chunks_over_time(self, temp_output_dir):
        """With real timing, a chunk closes every chunk_duration"""
        capture = MockCapture(simulate_timing=True, chunk_duration=0.3)
        session_dir = temp_output_dir / "session"

        capture.start_capture(session_dir)
        time.sleep(0.75)  # chunks close at 0.3 s and 0.6 s
        closed_while_recording = capture.get_completed_chunks()
        capture.stop_capture()

        assert len(closed_while_recording) == 2
        chunks = capture.get_completed_chunks()
        assert [c.name for c in chunks] == [
            "session_part001.mp4",
            "session_part002.mp4",
            "session_part003.mp4",  # the partial chunk closed by stop
        ]

    def test_ffmpeg_reads_chunk_list(self, temp_output_dir):
        """FFmpegCapture lists the chunks FFmpeg wrote to its CSV"""
        session_dir = temp_output_dir / "session"
        session_dir.mkdir()
        (session_dir / CHUNK_LIST_NAME).write_text(
            "session_part001.mp4,0.000000,600.000000\n"
            "session_part002.mp4,600.000000,900.500000\n",
        )
        capture = FFmpegCapture()
        capture._output_dir = session_dir  # as after start_capture()

        assert capture.get_completed_chunks() == [
            session_dir / "session_part001.mp4",
            session_dir / "session_part002.mp4",
        ]

    def test_ffmpeg_ignores_half_written_line(self, temp_output_dir):
        """A line FFmpeg is still writing (no newline yet) is not a chunk"""
        (temp_output_dir / CHUNK_LIST_NAME).write_text(
            "session_part001.mp4,0.000000,600.000000\nsession_part002.m",
        )
        capture = FFmpegCapture()
        capture._output_dir = temp_output_dir

        assert capture.get_completed_chunks() == [
            temp_output_dir / "session_part001.mp4",
        ]

    def test_ffmpeg_no_chunks_before_first_close(self, temp_output_dir):
        """No chunk list yet (first chunk still open): no chunks"""
        capture = FFmpegCapture()
        assert capture.get_completed_chunks() == []
        capture._output_dir = temp_output_dir
        assert capture.get_completed_chunks() == []

    def test_session_reports_each_chunk_once(self, temp_output_dir):
        """on_chunk_complete fires once per chunk, the last one on stop"""
        capture = MockCapture(simulate_timing=True, chunk_duration=0.3)
        session = RecordingSession(CameraManager(capture=capture))
        reported = []
        session.on_chunk_complete = reported.append

        session.start(temp_output_dir / "session", duration=60)
        time.sleep(0.75)  # chunks close at 0.3 s and 0.6 s
        assert len(reported) == 2  # reported while recording
        session.stop()
        session.cleanup()

        assert [c.name for c in reported] == [
            "session_part001.mp4",
            "session_part002.mp4",
            "session_part003.mp4",
        ]

    def test_auto_stop_reports_last_chunk_before_complete(self, temp_output_dir):
        """At the duration limit, the last chunk is reported, then complete"""
        capture = MockCapture(simulate_timing=True, chunk_duration=0.2)
        session = RecordingSession(CameraManager(capture=capture))
        events = []
        session.on_chunk_complete = lambda chunk: events.append(chunk.name)
        session.on_complete = lambda: events.append("complete")

        # 1.0 s limit: stops at 0.5 s (STOP_EARLY_SECONDS before it)
        session.start(temp_output_dir / "session", duration=1.0)
        time.sleep(1.5)
        session.cleanup()

        assert events[-1] == "complete"
        chunk_events = events[:-1]
        assert len(chunk_events) >= 3
        assert chunk_events == sorted(set(chunk_events))  # once each, in order
        assert session.state == RecordingState.IDLE


def test_parse_chunk_name() -> None:
    """A chunk's name gives its session start and part number"""
    parsed = parse_chunk_name("recording_2026-12-03_160714_990_part002.mp4")
    # Naive datetime on purpose: file names use the Pi's local time
    started = datetime(2026, 12, 3, 16, 7, 14, 990000)  # noqa: DTZ001
    assert parsed == (started, 2)
    # Not a chunk (single-file recording from before chunking)
    assert parse_chunk_name("recording_2026-12-03_160714_990.mp4") is None


# =============================================================================
# FACTORY TESTS
# =============================================================================


class TestRecordingFactory:
    """Test recording factory"""

    def test_factory_creates_mock(self):
        """Factory creates mock capture"""
        capture = RecordingFactory.create_capture(mode="mock", simulate_timing=False)

        assert isinstance(capture, MockCapture)
        assert capture.is_available() is True

        capture.cleanup()

    def test_factory_convenience_function(self):
        """Convenience create_capture function works"""
        capture = create_capture(force_mock=True, fast_mode=True)

        assert isinstance(capture, MockCapture)
        assert capture.is_available() is True

        capture.cleanup()


# =============================================================================
# INTEGRATION TESTS
# =============================================================================


class TestIntegration:
    """Integration tests for recording module"""

    def test_full_recording_workflow(self, temp_output_dir):
        """Full workflow: factory → camera → session → record"""
        # Create capture via factory
        capture = create_capture(force_mock=True, fast_mode=True)

        # Create camera manager
        camera = CameraManager(capture=capture)

        # Create session
        session = RecordingSession(camera)

        # Start recording
        output_file = temp_output_dir / "session"
        result = session.start(output_file, duration=600)

        assert result is True
        assert session.state == RecordingState.RECORDING

        # Stop recording
        session.stop()

        assert session.state == RecordingState.IDLE
        assert output_file.exists()

        # Cleanup
        camera.cleanup()
        capture.cleanup()

    def test_session_without_explicit_camera(self, mock_capture, temp_output_dir):
        """Session works with camera manager created from factory"""
        # Create camera manager without explicit capture
        # (would auto-create in real usage, but we inject mock here)
        camera = CameraManager(capture=mock_capture)
        session = RecordingSession(camera)

        output_file = temp_output_dir / "session"
        result = session.start(output_file, duration=600)

        assert result is True
        assert session.state == RecordingState.RECORDING

        session.stop()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
