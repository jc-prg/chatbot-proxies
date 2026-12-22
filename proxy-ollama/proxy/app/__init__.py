from pathlib import Path

# single source: /VERSION in the repository root, copied here by scripts/set-version.sh
__version__ = (Path(__file__).parent / "VERSION").read_text().strip()
