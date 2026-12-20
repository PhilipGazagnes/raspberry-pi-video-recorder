"""
FFmpeg command tests.

Sound is recorded only when a microphone is configured (privacy), and
recordings are cut into chunks by one FFmpeg process. These tests guard both at
the command level, without running FFmpeg or touching camera hardware.
"""

from recording.constants import get_ffmpeg_command

MICROPHONE = "plughw:CARD=Camera,DEV=0"


def _command(audio_device: str = "") -> list[str]:
    return get_ffmpeg_command(
        "/dev/video0",
        "rec/s/s_part%03d.mp4",
        "rec/s/chunks.csv",
        chunk_duration=600,
        max_duration=10830,
        audio_device=audio_device,
    )


def _option(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def test_command_has_a_single_input() -> None:
    """Without a microphone configured, only the camera is opened."""
    command = _command()
    assert command.count("-i") == 1
    assert _option(command, "-i") == "/dev/video0"


def test_command_drops_audio() -> None:
    """'-an' makes FFmpeg drop any audio stream, even from a camera mic."""
    command = _command()
    assert "-an" in command
    assert "-c:a" not in command
    assert "alsa" not in command


def test_command_records_the_configured_microphone() -> None:
    """The microphone is input 0, so a missing one fails before the camera."""
    command = _command(MICROPHONE)
    inputs = [command[i + 1] for i, arg in enumerate(command) if arg == "-i"]
    assert inputs == [MICROPHONE, "/dev/video0"]
    assert "-an" not in command
    assert _option(command, "-c:a") == "aac"
    # Picture from the camera (1), sound from the microphone (0)
    maps = [command[i + 1] for i, arg in enumerate(command) if arg == "-map"]
    assert maps == ["1:v", "0:a"]


def test_sync_options_belong_to_the_camera_input() -> None:
    """They must sit between the two "-i" and never be used without sound."""
    command = _command(MICROPHONE)
    first, second = (i for i, arg in enumerate(command) if arg == "-i")
    assert first < command.index("-timestamps") < second
    assert first < command.index("-isync") < second
    assert "-isync" not in _command()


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
