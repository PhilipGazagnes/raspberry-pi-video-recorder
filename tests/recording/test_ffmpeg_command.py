"""
FFmpeg command tests.

Recordings must be video only (privacy: a microphone picks up private
conversations). These tests guard that rule at the command level, without
running FFmpeg or touching camera hardware.
"""

from recording.constants import get_ffmpeg_command


def _command() -> list[str]:
    return get_ffmpeg_command("/dev/video0", "recordings/out.mp4")


def test_command_has_a_single_input() -> None:
    """Only the camera is opened: no microphone input is ever added."""
    command = _command()
    assert command.count("-i") == 1
    assert command[command.index("-i") + 1] == "/dev/video0"


def test_command_drops_audio() -> None:
    """'-an' makes FFmpeg drop any audio stream, even from a camera mic."""
    command = _command()
    assert "-an" in command
    assert "-c:a" not in command
    assert "pulse" not in command
    assert "alsa" not in command


def test_output_file_is_last() -> None:
    """FFmpeg reads options before the output path, so it must come last."""
    assert _command()[-1] == "recordings/out.mp4"
