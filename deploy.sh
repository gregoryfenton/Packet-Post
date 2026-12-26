#!/usr/bin/env bash
set -euo pipefail

host=${PACKET_POST_DEPLOY_HOST:-}
user=root
port=22
destination=/opt/linbpq/pmmlinux
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

usage() {
    cat <<'HELP'
Usage: ./deploy.sh --host HOST [--user USER] [--port PORT] [--dest PATH]

Copies PMM Linux to a remote machine over SSH and installs missing Python
and Tk prerequisites. Set PACKET_POST_DEPLOY_HOST to supply a default host.
The default user is root and destination is /opt/linbpq/pmmlinux.
Existing project files at the destination are updated.
The application is not started automatically.
HELP
}

while (($#)); do
    case "$1" in
        --host|--user|--port|--dest)
            (($# >= 2)) || { usage >&2; exit 2; }
            case "$1" in
                --host) host=$2 ;;
                --user) user=$2 ;;
                --port) port=$2 ;;
                --dest) destination=$2 ;;
            esac
            shift 2 ;;
        --help|-h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

[[ $host =~ ^[a-zA-Z0-9][a-zA-Z0-9.:-]*$ ]] || { echo "Invalid host" >&2; exit 2; }
[[ $user =~ ^[a-zA-Z0-9_][a-zA-Z0-9_-]*$ ]] || { echo "Invalid user" >&2; exit 2; }
[[ $port =~ ^[0-9]{1,5}$ ]] && ((10#$port >= 1 && 10#$port <= 65535)) || { echo "Invalid port" >&2; exit 2; }
[[ $destination =~ ^/[a-zA-Z0-9_./-]+$ && $destination != / && $destination != */../* && $destination != */.. ]] || {
    echo "Destination must be an absolute path without spaces or .." >&2; exit 2;
}
command -v ssh >/dev/null || { echo "ssh is required locally" >&2; exit 1; }
command -v tar >/dev/null || { echo "tar is required locally" >&2; exit 1; }
[[ -f $source_dir/pmmlinux/app.py ]] || { echo "Project files missing" >&2; exit 1; }

ssh_command=(ssh -p "$port" "$user@$host")
interactive_ssh=(ssh -t -p "$port" "$user@$host")
echo "Checking prerequisites on $user@$host..."
if "${ssh_command[@]}" 'bash -s' <<'REMOTE'
set -euo pipefail
command -v python3 >/dev/null &&
    python3 -c 'import sys, tkinter, sqlite3; assert sys.version_info >= (3, 10)' >/dev/null 2>&1 ||
    exit 42
echo "Python, Tk and SQLite are available."
REMOTE
then
    :
else
    status=$?
    ((status == 42)) || { echo "Remote prerequisite check failed." >&2; exit "$status"; }
    remote_uid=$("${ssh_command[@]}" 'id -u')
    elevate=""
    if [[ $remote_uid != 0 ]]; then
        elevate="sudo "
    fi
    echo "Installing Python and Tk prerequisites (sudo may ask for your password)..."
    "${interactive_ssh[@]}" "${elevate}sh -c 'set -e
        if command -v apt-get >/dev/null; then
            apt-get update
            apt-get install -y python3 python3-tk
        elif command -v dnf >/dev/null; then
            dnf install -y python3 python3-tkinter
        elif command -v yum >/dev/null; then
            yum install -y python3 python3-tkinter
        else
            echo Unsupported package manager >&2
            exit 1
        fi
        python3 -c \"import sys, tkinter, sqlite3; assert sys.version_info >= (3, 10)\"'"
fi

echo "Copying project to $destination..."
# Stage the archive so sudo can use the terminal for its password prompt.
archive=$("${ssh_command[@]}" 'mktemp')
[[ $archive =~ ^/[a-zA-Z0-9_./-]+$ ]] || { echo "Invalid remote temporary path" >&2; exit 1; }
cleanup_archive() {
    "${ssh_command[@]}" "unlink '$archive'" >/dev/null 2>&1 || true
}
trap cleanup_archive EXIT
helper_exclude=(--exclude='b2f-helper/packetpost-b2f')
if [[ -x $source_dir/b2f-helper/packetpost-b2f && $(uname -s) == Linux ]]; then
    remote_arch=$("${ssh_command[@]}" 'uname -m')
    if [[ $remote_arch == "$(uname -m)" ]]; then
        helper_exclude=()
        echo "Including the locally built B2F helper."
    fi
fi
tar -C "$source_dir" --exclude='__pycache__' --exclude='*.pyc' --exclude='*.bak*' \
    "${helper_exclude[@]}" -cf - pmmlinux tests b2f-helper licenses docs scripts pyproject.toml README.md CHANGELOG.md RELEASE.md LICENSE AGENTS.md backup-project.py build-deb.sh b2f-diagnose.py deploy.sh run.sh install-desktop.sh .gitignore |
    "${ssh_command[@]}" "cat > '$archive'"
if "${ssh_command[@]}" "mkdir -p -- '$destination' 2>/dev/null && test -w '$destination'"; then
    "${ssh_command[@]}" "tar -xf '$archive' -C '$destination'"
else
    echo "Creating or updating destination (sudo may ask for your password)..."
    "${interactive_ssh[@]}" "sudo mkdir -p -- '$destination' && sudo tar -xf '$archive' -C '$destination'"
fi

echo "Verifying installed application..."
"${ssh_command[@]}" "cd '$destination' && python3 -m pmmlinux --help >/dev/null"
echo "Deployment complete."
if ((${#helper_exclude[@]})); then
    echo "B2F helper not copied. Build it on the target with ./b2f-helper/build.sh if needed."
fi
echo "On the remote machine, run: cd '$destination' && ./run.sh"
echo "The desktop application requires a graphical session."
