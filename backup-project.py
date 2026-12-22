#!/usr/bin/env python3
"""Snapshot the project before editing. Restore individual files from the printed path."""
from datetime import datetime
from pathlib import Path
import shutil


def main():
    root = Path(__file__).resolve().parent
    now = datetime.now().astimezone()
    destination = root / "backups" / now.strftime("%Y-%m-%d") / now.strftime("%H-%M-%S-%f")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(root, destination, symlinks=True,
                    ignore=shutil.ignore_patterns("backups", ".git", "__pycache__", "*.pyc"))
    print(destination)


if __name__ == "__main__":
    main()
