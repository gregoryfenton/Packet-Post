#!/usr/bin/env bash
set -euo pipefail
project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python3 - "$project_dir" <<'PY'
import os
from pathlib import Path
import shutil
import sys

project = Path(sys.argv[1]).resolve()
data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
applications = data / "applications"
applications.mkdir(parents=True, exist_ok=True)
for directory, extension in (("scalable", "svg"), ("128x128", "png")):
    target = data / "icons" / "hicolor" / directory / "apps"
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(project / "pmmlinux" / "assets" / ("packet-post." + extension),
                    target / ("packet-post." + extension))

# Desktop Entry Exec uses double-quoted arguments and doubles literal percent signs.
launcher = str(project / "run.sh").replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
entry = ("[Desktop Entry]\nType=Application\nName=Packet Post\n"
         "Comment=LinBPQ packet mail client\n"
         f'Exec="{launcher}"\nIcon=packet-post\n'
         "Terminal=false\nCategories=Network;HamRadio;\nStartupWMClass=PacketPost\n")
(applications / "packet-post.desktop").write_text(entry, encoding="utf-8")
print("Installed Packet Post in", applications)
PY
