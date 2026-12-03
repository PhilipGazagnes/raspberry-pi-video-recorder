"""
Settings tests: a value from .env must never crash the service at start.
"""

import pytest

# _env_bool is private on purpose (settings are read as constants); it is
# tested directly because a parsing bug would only show on a Pi at start.
from config.settings import _env_bool


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True),
        ("Yes", True),
        ("1", True),
        ("on", True),
        ("Off", False),
        ("false", False),
        ("NO", False),
        ("0", False),
        ("", True),  # empty: default
        ("maybe", True),  # invalid: default (logged)
    ],
)
def test_env_bool(monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool) -> None:
    monkeypatch.setenv("TEST_FLAG", raw)
    assert _env_bool("TEST_FLAG", True) is expected


def test_env_bool_unset_uses_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_FLAG", raising=False)
    assert _env_bool("TEST_FLAG", False) is False
