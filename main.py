"""Entry point for the GigaAM CLI transcription tool."""

import sys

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
