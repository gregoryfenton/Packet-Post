#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
command -v dpkg-deb >/dev/null || { echo 'dpkg-deb is required' >&2; exit 1; }
command -v go >/dev/null || { echo 'Go 1.26 or newer is required' >&2; exit 1; }
./b2f-helper/build.sh
version=$(python3 -c 'from pmmlinux import __version__; print(__version__)')
architecture=$(dpkg --print-architecture)
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
app="$stage/usr/lib/packet-post"
doc="$stage/usr/share/doc/packet-post"
mkdir -p "$stage/DEBIAN" "$app/b2f-helper" "$stage/usr/bin" "$stage/usr/share/applications" "$doc/licenses"
cp -a pmmlinux "$app/"
find "$app" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$app" -type f -name '*.bak*' -delete
install -m 755 b2f-helper/packetpost-b2f "$app/b2f-helper/packetpost-b2f"
install -m 755 b2f-diagnose.py "$app/b2f-diagnose.py"
cat > "$stage/usr/bin/packet-post" <<'EOF'
#!/bin/sh
export PYTHONPATH="/usr/lib/packet-post${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m pmmlinux "$@"
EOF
cat > "$stage/usr/bin/packet-post-diagnose" <<'EOF'
#!/bin/sh
exec python3 /usr/lib/packet-post/b2f-diagnose.py "$@"
EOF
chmod 755 "$stage/usr/bin/packet-post" "$stage/usr/bin/packet-post-diagnose"
for size in scalable 128x128; do
    extension=png
    [[ $size == scalable ]] && extension=svg
    icon_dir="$stage/usr/share/icons/hicolor/$size/apps"
    mkdir -p "$icon_dir"
    install -m 644 "pmmlinux/assets/packet-post.$extension" "$icon_dir/"
done
cat > "$stage/usr/share/applications/packet-post.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Packet Post
Comment=LinBPQ packet mail client
Exec=packet-post
Icon=packet-post
Terminal=false
Categories=Network;HamRadio;
StartupWMClass=PacketPost
EOF
install -m 644 README.md CHANGELOG.md RELEASE.md "$doc/"
mkdir -p "$doc/docs"
install -m 644 docs/packet-post-inbox.png "$doc/docs/"
install -m 644 docs/SETUP.md "$doc/docs/"
install -m 644 LICENSE "$doc/copyright"
[[ -f b2f-helper/vendor/github.com/la5nta/wl2k-go/LICENSE ]] && install -m 644 b2f-helper/vendor/github.com/la5nta/wl2k-go/LICENSE "$doc/licenses/wl2k-go"
[[ -f b2f-helper/vendor/github.com/paulrosania/go-charset/LICENSE ]] && install -m 644 b2f-helper/vendor/github.com/paulrosania/go-charset/LICENSE "$doc/licenses/go-charset"
install -m 644 licenses/Go-LICENSE "$doc/licenses/Go"
cat > "$stage/DEBIAN/control" <<EOF
Package: packet-post
Version: $version
Architecture: $architecture
Maintainer: Greg M0ODZ
Depends: python3 (>= 3.10), python3-tk
Section: hamradio
Priority: optional
Description: Linux desktop mail client for LinBPQ packet BBSes
 Read and send packet mail, including B2F attachments.
EOF
mkdir -p dist
dpkg-deb --build --root-owner-group "$stage" "dist/packet-post_${version}_${architecture}.deb"
