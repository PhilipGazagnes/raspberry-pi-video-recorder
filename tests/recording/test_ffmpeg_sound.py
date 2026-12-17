"""
Sound fallback tests.

A microphone problem must never cost a recording: FFmpeg is started again with
the picture only. FFmpeg itself is faked, so no camera or microphone is needed.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from recording.implementations import ffmpeg_capture
from recording.implementations.ffmpeg_capture import FFmpegCapture
from recording.interfaces.video_capture_interface import CaptureProcessError

MICROPHONE = "plughw:CARD=Camera,DEV=0"


class FakeFFmpeg:
    """Replaces subprocess.Popen; records each command it is given."""

    def __init__(self, broken_input: str = "", blocked_input: str = "") -> None:
        self.broken_input = broken_input  # FFmpeg dies when it opens this
        self.blocked_input = blocked_input  # FFmpeg runs but records nothing
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **_: object) -> MagicMock:
        self.commands.append(command)
        # poll() returns an exit code if FFmpeg died, None while it runs
        failed = self.broken_input in command
        if not failed and self.blocked_input not in command:
            Path(command[-1].replace("%03d", "001")).write_bytes(b"video")
        process = MagicMock()
        process.poll.return_value = 1 if failed else None
        process.wait.return_value = 0
        return process


def _start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ffmpeg: FakeFFmpeg,
    clock_ok: bool = True,
) -> bool:
    monkeypatch.setattr(ffmpeg_capture.subprocess, "Popen", ffmpeg)
    monkeypatch.setattr(ffmpeg_capture, "CAMERA_WARMUP_TIME", 0)
    monkeypatch.setattr(ffmpeg_capture, "SOUND_START_TIMEOUT", 0.2)
    monkeypatch.setattr(ffmpeg_capture, "validate_camera_device", lambda _: True)
    monkeypatch.setattr(ffmpeg_capture, "is_clock_synchronized", lambda: clock_ok)
    with FFmpegCapture(audio_device=MICROPHONE) as capture:
        return capture.start_capture(tmp_path / "session")


def test_records_sound(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ffmpeg = FakeFFmpeg()
    assert _start(monkeypatch, tmp_path, ffmpeg)
    assert len(ffmpeg.commands) == 1
    assert MICROPHONE in ffmpeg.commands[0]


@pytest.mark.parametrize(
    "ffmpeg",
    [FakeFFmpeg(broken_input=MICROPHONE), FakeFFmpeg(blocked_input=MICROPHONE)],
    ids=["broken", "blocked"],
)
def test_microphone_problem_keeps_the_picture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ffmpeg: FakeFFmpeg,
) -> None:
    assert _start(monkeypatch, tmp_path, ffmpeg)
    assert len(ffmpeg.commands) == 2
    assert "-an" in ffmpeg.commands[1]


def test_unsynchronized_clock_records_without_sound(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """With sound, the clock jump that follows would end the recording."""
    ffmpeg = FakeFFmpeg()
    assert _start(monkeypatch, tmp_path, ffmpeg, clock_ok=False)
    assert len(ffmpeg.commands) == 1
    assert "-an" in ffmpeg.commands[0]


def test_broken_camera_still_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    with pytest.raises(CaptureProcessError):
        _start(monkeypatch, tmp_path, FakeFFmpeg(broken_input="/dev/video0"))


def test_frozen_recording_is_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """FFmpeg is alive, but the chunk stopped growing."""
    monkeypatch.setattr(ffmpeg_capture.subprocess, "Popen", FakeFFmpeg())
    monkeypatch.setattr(ffmpeg_capture, "CAMERA_WARMUP_TIME", 0)
    monkeypatch.setattr(ffmpeg_capture, "validate_camera_device", lambda _: True)
    with FFmpegCapture(audio_device="") as capture:
        capture.start_capture(tmp_path / "session")
        assert capture.check_health()["is_healthy"]
        capture._last_progress_time -= ffmpeg_capture.STALL_TIMEOUT + 1
        assert not capture.check_health()["is_healthy"]
        # It grows again: healthy
        (tmp_path / "session" / "session_part001.mp4").write_bytes(b"more video")
        assert capture.check_health()["is_healthy"]
