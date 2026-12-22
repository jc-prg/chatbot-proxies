import re
from pathlib import Path

from app import __version__


def test_version_format():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)


def test_copies_match_root_version():
    # root VERSION is only visible when the whole repo is mounted; skip inside the server-only container
    root = Path(__file__).resolve().parents[2] / "VERSION"
    if root.is_file():
        assert root.read_text().strip() == __version__
