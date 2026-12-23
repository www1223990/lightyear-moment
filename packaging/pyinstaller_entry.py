"""PyInstaller entry point for the lightyear-moment single-file executable."""
from __future__ import annotations

import sys

from lightyear_moment.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))