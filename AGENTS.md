# Project changes

Before editing any project files, run `python3 backup-project.py` from the project root. Record the printed backup path in the final response so changes can be rolled back. Backups are full project snapshots under `backups/YYYY-MM-DD/HH-MM-SS-microseconds/`. The script excludes previous backups, Git metadata and Python caches.

Keep backups local. They may contain private mail diagnostics or operator details.
