#!/usr/bin/env python3
"""Capture Packet Post with a temporary example mailbox on an X11 desktop."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import tkinter as tk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pmmlinux.app import App
from pmmlinux.store import Store


def main():
    output = Path(__file__).resolve().parents[1] / "docs" / "packet-post-inbox.png"
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        os.environ["XDG_STATE_HOME"] = directory
        store = Store(Path(directory) / "demo.sqlite3")
        store.save_settings({"callsign": "N0TEST", "check_at_startup": False})
        messages = [
            ("G0DEMO", "Field day arrangements", "Meet at the club station on Saturday at 10:00.", True),
            ("M0DEMO", "Packet link report", "The link is working well. Thanks for the report.", False),
            ("G4DEMO", "Club bulletin", "The next club meeting is on Thursday.", False),
        ]
        for sender, subject, body, attached in reversed(messages):
            mail_id = store.add(folder="Inbox", sender=sender, recipient="N0TEST", subject=subject,
                                body=body, date="22-Dec 13:00Z", unread=1)
            if attached:
                store.set_attachments(mail_id, [("field-day.txt", b"Example field day notes")])
        root = tk.Tk()
        app = App(root, store)
        root.update()
        first = app.tree.get_children()[0]
        app.tree.selection_set(first)
        app.tree.focus(first)
        root.update()
        subprocess.run(["import", "-window", root.wm_frame(), str(output)], check=True)
        app.close(force=True)
    print(output)


if __name__ == "__main__":
    main()
