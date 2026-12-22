#!/usr/bin/env python3
"""Send one real B2F mail through LinBPQ's FBB port with a complete wire dump."""
import argparse
import base64
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import socket
import subprocess
import sys
import tempfile
import time

from pmmlinux.bpq import Config


def show(stage, message):
    print(f"{time.strftime('%H:%M:%S')} [{stage}] {message}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8011, help="raw FBB port (default 8011)")
    parser.add_argument("--callsign", required=True, help="your packet callsign")
    parser.add_argument("--username", help="FBB login name, defaults to callsign")
    parser.add_argument("--target", required=True, help="remote BBS callsign")
    parser.add_argument("--to", required=True, help="message recipient")
    parser.add_argument("--subject", default="Packet Post B2F diagnostic")
    parser.add_argument("--body", default="B2F attachment diagnostic test. 73")
    parser.add_argument("--attachment", type=Path, help="file to attach; default is a generated binary test file")
    parser.add_argument("--locator", default="")
    parser.add_argument("--direct-bbs", action="store_true", help="skip the node BBS command")
    parser.add_argument("--bbs-command", default="BBS")
    parser.add_argument("--helper", type=Path, default=Path(__file__).resolve().parent / "b2f-helper/packetpost-b2f")
    parser.add_argument("--timeout", type=float, default=60, help="connection and idle timeout in seconds")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.timeout <= 0:
        parser.error("invalid port or timeout")
    if not args.helper.is_file():
        parser.error("B2F helper not found; run ./b2f-helper/build.sh first")
    if args.attachment:
        attachment = args.attachment.read_bytes()
        filename = args.attachment.name
    else:
        filename, attachment = "b2f-test.bin", bytes(range(256))
    show("NOTICE", "This sends real mail. Transfer output includes message and attachment bytes.")
    password = getpass.getpass("FBB password: ")
    cfg = Config()
    directory = Path(tempfile.mkdtemp(prefix="packetpost-b2f-diagnostic-"))
    journal = directory / "journal.json"
    mid = "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(12))
    show("SETUP", f"{args.host}:{args.port}, callsign {args.callsign}, BBS {args.target}, MID {mid}")
    show("MESSAGE", f"To: {args.to}\nSubject: {args.subject}\nBody:\n{args.body}\nAttachment: {filename} ({len(attachment)} bytes)")
    show("FILES", f"Recovery journal: {journal}")

    def receive_until(sock, pattern, stage):
        data = bytearray()
        deadline = time.monotonic() + args.timeout
        next_update = time.monotonic() + 5
        show("WAIT", f"Waiting for {stage} response (up to {args.timeout:g}s)")
        while time.monotonic() < deadline:
            sock.settimeout(max(0.01, min(deadline, next_update) - time.monotonic()))
            try:
                chunk = sock.recv(1)
            except socket.timeout:
                if time.monotonic() >= deadline:
                    break
                show("WAIT", f"{stage}: {len(data)} response bytes received")
                next_update = time.monotonic() + 5
                continue
            if not chunk:
                raise RuntimeError(f"Connection closed during {stage}")
            data.extend(chunk)
            if len(data) > 65536:
                raise RuntimeError(f"Excessive response during {stage}")
            # Remove Telnet option negotiations from the display and answer them.
            if data[-1:] == b"\xff":
                verb = sock.recv(1)
                if verb in (b"\xfb", b"\xfc", b"\xfd", b"\xfe"):
                    option = sock.recv(1)
                    if verb in (b"\xfb", b"\xfd"):
                        sock.sendall(b"\xff" + (b"\xfe" if verb == b"\xfb" else b"\xfc") + option)
                del data[-1:]
                continue
            text = data.decode("utf-8", errors="replace").replace("\r", "\n").replace("\x00", "")
            if re.search(pattern, text, re.I):
                safe = text.replace(password, "[redacted]") if password else text
                show("RX " + stage, "\n" + safe)
                return text
        partial = data.decode("utf-8", errors="replace")
        show("RX " + stage, "Partial response: " + (partial.replace(password, "[redacted]") if password else partial))
        raise TimeoutError(f"Timed out during {stage}")

    with socket.create_connection((args.host, args.port), args.timeout) as remote:
        show("CONNECT", f"Connected to {remote.getpeername()}")
        username = args.username or args.callsign
        if any(c in username + password + args.bbs_command for c in "\r\n"):
            raise ValueError("Login and command must be single lines")
        show("TX LOGIN", username)
        remote.sendall(username.encode() + b"\r")
        time.sleep(0.25)
        show("TX LOGIN", "[password hidden]")
        remote.sendall(password.encode() + b"\r")
        if not args.direct_bbs:
            # FBBPORT can be silent at the node prompt after login.
            time.sleep(0.25)
            show("TX NODE", args.bbs_command)
            remote.sendall(args.bbs_command.encode() + b"\r")
        banner = receive_until(remote, cfg.bbs_prompt, "BBS")
        show("B2F", "Starting helper. Every subsequent wire chunk is shown in hex and escaped bytes.")
        parent, child = socket.socketpair()
        request = dict(fd=child.fileno(), raw=True, call=args.callsign, target=args.target,
                       locator=args.locator, banner=banner, debug=True, journal=str(journal), seen=[],
                       outbound=[dict(mid=mid, sender=args.callsign, recipient=args.to, subject=args.subject,
                                      body=args.body, kind="P", files=[dict(name=filename, data=base64.b64encode(attachment).decode())])])
        try:
            proc = subprocess.Popen([str(args.helper.resolve())], stdin=subprocess.PIPE, pass_fds=(child.fileno(),))
            child.close()
            proc.stdin.write(json.dumps(request).encode())
            proc.stdin.close()
            remote.settimeout(args.timeout)
            parent.settimeout(args.timeout)
            with selectors.DefaultSelector() as selector:
                selector.register(parent, selectors.EVENT_READ, (remote, "TX B2F"))
                selector.register(remote, selectors.EVENT_READ, (parent, "RX B2F"))
                while selector.get_map():
                    events = selector.select(args.timeout)
                    if not events:
                        raise TimeoutError("B2F transfer idle timeout")
                    for key, _ in events:
                        destination, stage = key.data
                        data = key.fileobj.recv(4096)
                        if not data:
                            selector.unregister(key.fileobj)
                            try:
                                destination.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass
                            # The helper has finished once its socket reaches EOF.
                            if key.fileobj is parent:
                                if remote in selector.get_map():
                                    selector.unregister(remote)
                                break
                            continue
                        show(stage, f"{len(data)} bytes\nHEX {data.hex(' ')}\nBYTES {data!r}")
                        destination.sendall(data)
            code = proc.wait(timeout=args.timeout)
        finally:
            parent.close()
            child.close()
            if 'proc' in locals() and proc.poll() is None:
                proc.terminate()
                proc.wait()
            if journal.exists():
                show("JOURNAL", journal.read_text())
        show("RESULT", f"Helper exit code {code}")
        show("CHECK", "Verify the message on the BBS before retrying if the result is uncertain.")
        return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        show("ERROR", str(exc))
        sys.exit(1)
