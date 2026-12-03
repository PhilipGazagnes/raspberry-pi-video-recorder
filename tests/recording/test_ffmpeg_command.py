"""
FFmpeg command tests.

Recordings must be video only (privacy: a microphone picks up private
conversations), and are cut into chunks by one FFmpeg process. These tests
guard both at the command level, without running FFmpeg or touching camera
hardware.
"""

from recording.constants import get_ffmpeg_command


def _command() -> list[str]:
    return get_ffmpeg_command(
        "/dev/video0",
        "rec/s/s_part%03d.mp4",
        "rec/s/chunks.csv",
        chunk_duration=600,
        max_duration=10830,
    )


def _option(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def test_command_has_a_single_input() -> None:
    """Only the camera is opened: no microphone input is ever added."""
    command = _command()
    assert command.count("-i") == 1
    assert _option(command, "-i") == "/dev/video0"


def test_command_drops_audio() -> None:
    """'-an' makes FFmpeg drop any audio stream, even from a camera mic."""
    command = _command()
    assert "-an" in command
    assert "-c:a" not in command
    assert "pulse" not in command
    assert "alsa" not in command


def test_output_pattern_is_last() -> None:
    """FFmpeg reads options before the output path, so it must come last."""
    assert _command()[-1] == "rec/s/s_part%03d.mp4"


def test_command_cuts_chunks_on_keyframes() -> None:
    """Chunks are cut every chunk_duration on a forced keyframe."""
    command = _command()
    # The last "-f" is the output format (the first one is the camera input)
    assert command[len(command) - command[::-1].index("-f")] == "segment"
    assert _option(command, "-segment_time") == "600"
    assert _option(command, "-force_key_frames") == "expr:gte(t,n_forced*600)"
    assert _option(command, "-segment_list") == "rec/s/chunks.csv"
    assert _option(command, "-t") == "10830"


def test_no_time_limit_without_max_duration() -> None:
    command = get_ffmpeg_command("/dev/video0", "p_%03d.mp4", "c.csv")
    assert "-t" not in command
