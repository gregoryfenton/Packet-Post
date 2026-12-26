"""Bridge an authenticated BPQ terminal connection to the optional B2F helper."""
import base64
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .bpq import BpqError, Session, redact_secret
from . import consolelog


def helper_path(config):
    if config.b2f_helper:
        path = Path(config.b2f_helper).expanduser()
        return str(path) if path.is_file() else shutil.which(config.b2f_helper)
    local = Path(__file__).resolve().parent.parent / "b2f-helper" / "packetpost-b2f"
    return str(local) if local.is_file() else shutil.which("packetpost-b2f")


def read_journal(path):
    data = json.loads(Path(path).read_text())
    for m in data.get("inbound", []):
        m["files"] = [(f["name"], base64.b64decode(f["data"])) for f in m.get("files") or []]
    return data


def recovery_entries(root):
    root = Path(root)
    if not root.exists():
        return []
    entries = []
    for directory in root.iterdir():
        if not directory.is_dir() or not directory.name.startswith("exchange-"):
            continue
        try:
            with (directory / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    meta = json.loads((directory / "meta.json").read_text())
                    if not isinstance(meta, dict) or not isinstance(meta.get("node"), str) or not meta["node"].strip():
                        raise ValueError("Missing recovery node")
                    if not isinstance(meta.get("outgoing"), list) or not all(
                        isinstance(item, dict) and type(item.get("id")) is int and item["id"] > 0
                        and isinstance(item.get("mid"), str) and item["mid"] for item in meta["outgoing"]
                    ):
                        raise ValueError("Invalid outgoing recovery entries")
                    journal = read_journal(directory / "journal.json")
                    if not isinstance(journal.get("status"), dict) or not isinstance(journal.get("inbound"), list):
                        raise ValueError("Invalid recovery journal")
                    for message in journal["inbound"]:
                        if not all(isinstance(message.get(k), str) for k in
                                   ("mid", "kind", "sender", "recipient", "subject", "body", "date")) or not message["mid"]:
                            raise ValueError("Invalid incoming recovery message")
                    entries.append((directory, meta, journal))
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    quarantine_recovery(directory, str(exc))
        except (OSError, BlockingIOError):
            continue
    return entries


def quarantine_recovery(directory, reason):
    directory = Path(directory)
    quarantine = directory.parent / "quarantine"
    quarantine.mkdir(exist_ok=True)
    destination = quarantine / (directory.name + "-" + uuid.uuid4().hex)
    directory.rename(destination)
    (destination / "reason.txt").write_text(reason + "\n")
    return destination


def remove_recovery(directory):
    shutil.rmtree(directory, ignore_errors=True)


@contextmanager
def bbs_connection(config):
    # The FBB listener carries raw bytes. Never reuse the interactive Telnet socket.
    with Session(replace(config, port=config.b2f_port), fbb_login=True) as fresh:
        if config.debug:
            fresh.term.trace("B2F session", f"Connected to FBB port {config.b2f_port}")
        yield fresh.sock, fresh.welcome


def _is_valid_inbound_message(message):
    return (
        isinstance(message, dict)
        and all(
            isinstance(message.get(k), str)
            for k in ("mid", "kind", "sender", "recipient", "subject", "body", "date")
        )
        and bool(message["mid"])
        and isinstance(message.get("files"), list)
    )


def _poll_journal_updates(journal, emitted_inbound, emitted_status, on_inbound, on_status):
    if not journal.exists():
        return
    try:
        snapshot = read_journal(journal)
    except (OSError, ValueError, KeyError, TypeError):
        return
    if on_inbound is not None and isinstance(snapshot.get("inbound"), list):
        for message in snapshot["inbound"]:
            if not _is_valid_inbound_message(message):
                continue
            mid = message["mid"]
            if mid not in emitted_inbound:
                emitted_inbound.add(mid)
                on_inbound(message)
    if on_status is not None and isinstance(snapshot.get("status"), dict):
        for mid, state in snapshot["status"].items():
            if state in ("sent", "deferred", "rejected", "not_sent") and emitted_status.get(mid) != state:
                emitted_status[mid] = state
                on_status(mid, state)


def exchange(config, messages, seen, on_start=lambda: None, recovery_root=None, metadata=None,
             on_inbound=None, on_status=None):
    helper = helper_path(config)
    if not helper:
        raise BpqError("B2F helper missing. Build it with b2f-helper/build.sh or set its path in B2F settings.")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,16}", config.b2f_target):
        raise BpqError("Set the remote BBS callsign in B2F settings first.")
    outgoing = []
    for m in messages:
        outgoing.append({**m, "files": [{"name": name, "data": base64.b64encode(data).decode("ascii")}
                                       for name, data in m["files"]]})
    if recovery_root is None:
        raise BpqError("B2F recovery directory is required")
    root = Path(recovery_root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = Path(tempfile.mkdtemp(prefix="exchange-", dir=root))
    journal = directory / "journal.json"
    (directory / "meta.json").write_text(json.dumps(metadata or {}))
    try:
        with (directory / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with bbs_connection(config) as (sock, banner):
                request = dict(fd=sock.fileno(), call=config.callsign, target=config.b2f_target,
                               locator=config.b2f_locator, journal=str(journal), outbound=outgoing, seen=list(seen),
                               banner=banner, debug=config.debug, raw=True)
                payload = json.dumps(request).encode()
                on_start()
                if on_inbound is None and on_status is None:
                    try:
                        proc = subprocess.run([helper], input=payload, pass_fds=(sock.fileno(), lock.fileno()),
                                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=660)
                        error = "" if proc.returncode == 0 else proc.stderr.decode(errors="replace").strip() or "B2F exchange failed"
                    except subprocess.TimeoutExpired:
                        error = "B2F exchange timed out"
                else:
                    emitted_inbound = set()
                    emitted_status = {}
                    stderr_chunks = []
                    proc = subprocess.Popen(
                        [helper],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        pass_fds=(sock.fileno(), lock.fileno()),
                    )
                    def drain_stderr():
                        try:
                            stderr_chunks.append(proc.stderr.read())
                        except OSError:
                            pass
                    stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
                    stderr_thread.start()
                    try:
                        if proc.stdin is not None:
                            proc.stdin.write(payload)
                            proc.stdin.close()
                        deadline = time.monotonic() + 660
                        error = ""
                        while proc.poll() is None:
                            _poll_journal_updates(journal, emitted_inbound, emitted_status, on_inbound, on_status)
                            if time.monotonic() >= deadline:
                                proc.kill()
                                proc.wait(timeout=5)
                                error = "B2F exchange timed out"
                                break
                            time.sleep(0.2)
                        else:
                            stderr_thread.join(timeout=2)
                            stderr_text = b"".join(stderr_chunks).decode(errors="replace").strip()
                            error = "" if proc.returncode == 0 else stderr_text or "B2F exchange failed"
                        _poll_journal_updates(journal, emitted_inbound, emitted_status, on_inbound, on_status)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait(timeout=5)
                        stderr_thread.join(timeout=2)
                data = read_journal(journal) if journal.exists() else {"status": {}, "inbound": []}
                if config.debug:
                    for line in data.get("trace", []):
                        line = redact_secret(line, config.password)
                        message = f"[PMM B2F] {line}"
                        print(message, file=sys.stderr, flush=True)
                        consolelog.record(message)
                err = redact_secret(data.get("error") or error, config.password)
                data["error"] = err
                if "Invalid Binary Message Format (Invalid Block Type)" in data["error"]:
                    data["error"] += (". The BBS rejected the binary transfer after accepting the proposal. "
                                      "Check whether the Telnet endpoint supports transparent FBB/B2F transfers. "
                                      "Check the BBS before retrying an Unconfirmed message.")
                data["recovery"] = str(directory)
                return data
    except Exception:
        if not journal.exists():
            remove_recovery(directory)
        raise
