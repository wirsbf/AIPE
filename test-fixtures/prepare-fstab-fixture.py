#!/usr/bin/env python3
"""Keep the original entry point for preparing the fstab fixture."""

from pathlib import Path
import runpy


if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).with_name("prepare-linux-fixture.py")), run_name="__main__")
