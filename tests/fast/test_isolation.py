"""Even two executions of the same scenario get distinct state."""

import tempfile
from pathlib import Path

import pytest


@pytest.mark.parametrize("attempt", ["initial", "retry"])
def test_private_home_and_temp_directory(tmp_path: Path, attempt: str) -> None:
    assert Path.home().is_relative_to(tmp_path)
    assert Path(tempfile.gettempdir()).is_relative_to(tmp_path)
    marker = Path.home() / "saved"
    assert not marker.exists()
    marker.write_text(attempt)
