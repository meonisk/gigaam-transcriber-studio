"""Entry point for the GigaAM CLI transcription tool."""

import sys
from pathlib import Path

# Allow `python main.py ...` without `pip install -e .` by exposing src/.
_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# Force UTF-8 on Windows console so Rich doesn't choke on cyrillic / arrows.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

from gigaam_transcriber.ui.cli import app


if __name__ == "__main__":
    app()
