"""Desktop interface for PMM Linux."""
import argparse
from dataclasses import asdict
from datetime import datetime
import queue
import re
import secrets
import sqlite3
import string
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk

from .bpq import BpqError, Config, Connection, redact_secret, validate_dialogue
from . import APP_NAME
from .branding import configure_identity
from . import consolelog
from . import attachment_mail
from .sevenplus import (build_image_preview, decode_7plus, encode_7plus, find_group_for_row, group_bulletins, parse_part_info)
from . import b2f
from .features import thread_subject
from .mail_report import MailReport
from .features_ui import FeatureMixin
from .store import Store


DIALOGUE_FIELDS = {
    "Received prompts": [
        ("login_prompt", "Login name prompt"),
        ("password_prompt", "Password prompt"),
        ("title_prompt", "Message title prompt"),
        ("body_prompt", "Message text prompt"),
        ("page_prompt", "Continue listing prompt"),
        ("send_ack", "Send confirmation (named number group)"),
        ("kill_ack", "Delete confirmation ({number})"),
    ],
    "Sent commands": [
        ("list_command", "List my messages"),
        ("read_command", "Read message ({number})"),
        ("send_command", "Send message ({kind}, {to})"),
        ("kill_command", "Delete message ({number})"),
        ("end_message", "End message text"),
    ],
}


def bind_cancel(window):
    def cancel(_):
        window.destroy()
        return "break"
    window.bind("<Escape>", cancel)


def hover_hint(widget, text):
    """Show a small help window while the pointer rests on a control."""
    timer = None
    popup = None

    def hide(_=None):
        nonlocal timer, popup
        if timer is not None:
            widget.after_cancel(timer)
            timer = None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass
            popup = None

    def show():
        nonlocal timer, popup
        timer = None
        popup = tk.Toplevel(widget)
        popup.wm_overrideredirect(True)
        popup.wm_geometry(f"+{widget.winfo_rootx()}+{widget.winfo_rooty() + widget.winfo_height() + 4}")
        ttk.Label(popup, text=text, padding=7, wraplength=360, relief="solid").pack()

    def enter(_):
        nonlocal timer
        hide()
        timer = widget.after(600, show)

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<Destroy>", hide, add="+")
    widget.bind("<<ComboboxSelected>>", hide, add="+")


def stamp():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")


def node_id(cfg):
    host = (cfg.host or "").strip().lower()
    user = (cfg.username or cfg.callsign or "").strip().upper()
    return f"{host}:{cfg.port}/{user}"


def validate_connection_settings(values, b2f_target="", b2f_port=8011):
    d = {k: (v.strip() if k in ("host", "callsign", "username", "bbs_command") and isinstance(v, str) else v)
         for k, v in values.items()}
    d["port"] = int(d["port"])
    d["timeout"] = float(d["timeout"])
    if not 1 <= d["port"] <= 65535 or not 1 <= d["timeout"] <= 300:
        raise ValueError("Check the port and timeout")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,16}", d["callsign"]) or not d["host"]:
        raise ValueError("Enter a host and callsign")
    if any(c in d["password"] for c in "\r\n"):
        raise ValueError("Password must be one line")
    if d["username"] and not re.fullmatch(r"[A-Za-z0-9-]{1,32}", d["username"]):
        raise ValueError("Enter a single login name")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", d["bbs_command"]):
        raise ValueError("Enter a single BBS command")
    if b2f_target and d["port"] == b2f_port:
        raise ValueError("The terminal and raw FBB ports must be different.")
    return d


def validate_message(kind, to, subject, body, end_message="/EX"):
    if kind not in ("P", "B", "T"):
        raise ValueError("Choose a message type")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:@._/#-]{0,79}", to):
        raise ValueError("Enter one BBS destination, for example G0ABC or ALL@GBR")
    if not subject.strip() or len(subject.encode("utf-8")) > 60 or any(c in subject for c in "\r\n\x1a"):
        raise ValueError("Enter a subject of at most 60 bytes")
    if not body.strip() or "\x1a" in body or any(
            l.strip().casefold() == end_message.strip().casefold() for l in body.splitlines()):
        raise ValueError(f"Enter a body without a {end_message} or Ctrl-Z terminator")


def _row_field(row, key, default=""):
    if row is None:
        return default
    try:
        val = row[key]
        return default if val is None else val
    except (KeyError, IndexError, TypeError):
        return default


def _body_for_display(row, use_cp437=True):
    raw = _row_field(row, "raw_body", None)
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(raw)
        if use_cp437:
            return raw_bytes.decode("cp437", errors="replace")
        return raw_bytes.decode("utf-8", errors="replace")
    return _row_field(row, "body", "") or ""


def _safe_temp_filename(name):
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name or "attachment.bin").name)
    return cleaned or "attachment.bin"


def _decode_7plus_rows(rows):
    """Decode 7PLUS parts from ordered mail rows using sevenplus.decode_7plus()."""
    bodies = []
    for r in rows:
        raw = _row_field(r, "raw_body", None)
        if isinstance(raw, (bytes, bytearray, memoryview)):
            bodies.append(bytes(raw).decode("latin-1", errors="replace"))
        else:
            bodies.append(_row_field(r, "body", "") or "")
    filename, data, warnings = decode_7plus(bodies)
    return filename, data, list(warnings)


def _kind_label(kind):
    return {"P": "Private", "B": "Bulletin", "T": "Traffic"}.get((kind or "P").upper(), kind or "P")


def bind_standard_text_shortcuts(root):
    """Enable standard Ctrl-A/C/X/V/Z/Y shortcuts across all Tk/ttk text widgets."""
    try:
        def select_all(event):
            w = event.widget
            try:
                if isinstance(w, tk.Text):
                    w.tag_add("sel", "1.0", "end-1c")
                    w.mark_set("insert", "end-1c")
                    w.see("insert")
                else:
                    w.selection_range(0, "end")
                    w.icursor("end")
            except Exception as exc:
                print(f"[ui] select_all error: {exc}")
            return "break"

        def copy_text(event):
            try:
                event.widget.event_generate("<<Copy>>")
            except Exception as exc:
                print(f"[ui] copy error: {exc}")
            return "break"

        def cut_text(event):
            w = event.widget
            try:
                if str(w.cget("state")) in ("normal", ""):
                    w.event_generate("<<Cut>>")
            except Exception as exc:
                print(f"[ui] cut error: {exc}")
            return "break"

        def paste_text(event):
            w = event.widget
            try:
                if str(w.cget("state")) in ("normal", ""):
                    w.event_generate("<<Paste>>")
            except Exception as exc:
                print(f"[ui] paste error: {exc}")
            return "break"

        def undo_text(event):
            w = event.widget
            try:
                if str(w.cget("state")) in ("normal", ""):
                    w.event_generate("<<Undo>>")
            except Exception:
                pass
            return "break"

        def redo_text(event):
            w = event.widget
            try:
                if str(w.cget("state")) in ("normal", ""):
                    w.event_generate("<<Redo>>")
            except Exception:
                pass
            return "break"

        for cls in ("Text", "Entry", "TEntry", "TCombobox"):
            for key in ("<Control-a>", "<Control-A>"):
                root.bind_class(cls, key, select_all)
            for key in ("<Control-c>", "<Control-C>"):
                root.bind_class(cls, key, copy_text)
            for key in ("<Control-x>", "<Control-X>"):
                root.bind_class(cls, key, cut_text)
            for key in ("<Control-v>", "<Control-V>"):
                root.bind_class(cls, key, paste_text)
            for key in ("<Control-z>", "<Control-Z>"):
                root.bind_class(cls, key, undo_text)
            for key in ("<Control-y>", "<Control-Y>", "<Control-Shift-z>", "<Control-Shift-Z>"):
                root.bind_class(cls, key, redo_text)
    except Exception as exc:
        print(f"[ui] Failed to bind standard text shortcuts: {exc}")


def _disconnect_mail_session(client, config=None, consolelog_mod=None):
    """Disconnect after mail check and ingest complete when enabled in settings."""
    disconnect_enabled = True
    if config is not None:
        if isinstance(config, dict):
            disconnect_enabled = bool(config.get("disconnect_on_complete", True))
        else:
            disconnect_enabled = bool(getattr(config, "disconnect_on_complete", True))
    if not disconnect_enabled or client is None:
        return
    try:
        for attr in ("send_bye", "disconnect", "quit", "close"):
            fn = getattr(client, attr, None)
            if callable(fn):
                fn()
                break
        conn = getattr(client, "conn", None) or getattr(client, "sock", None)
        if conn is not None and hasattr(conn, "close"):
            try:
                conn.close()
            except Exception:
                pass
    except Exception as exc:
        msg = f"[MAIL] Disconnect warning: {exc}"
        if consolelog_mod is not None and hasattr(consolelog_mod, "record"):
            consolelog_mod.record(msg)
        else:
            print(msg)


def _maybe_ingest_wp_bulletin(store, config, msg_or_id, raw_bytes=None):
    """Safely run WP auto-import for incoming WP bulletins without breaking receive."""
    try:
        from .whitepages import DEFAULT_WP_PATTERN, ingest_wp_bulletin
        if getattr(config, "auto_wp_import", True) is False:
            return
        if isinstance(msg_or_id, dict):
            msg = dict(msg_or_id)
        else:
            msg = {}
            if hasattr(store, "get_message"):
                fetched = store.get_message(msg_or_id)
                if isinstance(fetched, dict):
                    msg.update(fetched)
            db = getattr(store, "db", None)
            if db is not None and not (msg.get("to") or msg.get("to_addr") or msg.get("recipient")):
                row = db.execute(
                    "SELECT recipient, body FROM mail WHERE id = ?",
                    (msg_or_id,),
                ).fetchone()
                if row is not None:
                    msg.setdefault("to_addr", row[0])
                    if not msg.get("body"):
                        msg["body"] = row[1]
        if raw_bytes is not None and "raw_body" not in msg:
            msg["raw_body"] = raw_bytes
        wp_pattern = getattr(config, "wp_pattern", DEFAULT_WP_PATTERN) if config is not None else DEFAULT_WP_PATTERN
        ingest_wp_bulletin(store, msg, pattern=wp_pattern)
    except Exception as exc:
        print(f"[WP] Hook error: {exc}")


class ExitOutboxDialog(simpledialog.Dialog):
    def __init__(self, parent, queued, other):
        self.queued, self.other = queued, other
        super().__init__(parent, "Messages in Outbox")

    def body(self, master):
        text = f"{self.queued} queued message(s) remain in the Outbox."
        if self.other:
            text += f"\n{self.other} other message(s) will remain for review."
        ttk.Label(master, text=text, padding=10).pack()

    def buttonbox(self):
        frame = ttk.Frame(self, padding=8)
        ttk.Button(frame, text="Send queued", state="normal" if self.queued else "disabled",
                   command=lambda: self.choose("send")).pack(side="left", padx=4)
        ttk.Button(frame, text="Exit without sending", command=lambda: self.choose("exit")).pack(side="left", padx=4)
        ttk.Button(frame, text="Cancel", command=self.cancel).pack(side="left", padx=4)
        frame.pack()
        self.bind("<Escape>", self.cancel)

    def choose(self, result):
        self.result = result
        self.cancel()


class App(FeatureMixin):
    def __init__(self, root, store):
        self.root, self.store = root, store
        settings = store.settings()
        # Upgrade the original broad defaults while preserving custom patterns.
        for key, old in (("node_prompt", r"(?:^|\n)[^\n]*[}>]\s*$"),
                         ("bbs_prompt", r"(?:^|\n)[^\n]*>\s*$")):
            if settings.get(key) == old:
                settings[key] = getattr(Config(), key)
        valid_keys = set(Config.__dataclass_fields__)
        stale_keys = [k for k in settings if k not in valid_keys]
        for k in stale_keys:
            settings.pop(k, None)
        self.config = Config(**settings)
        consolelog.configure()
        consolelog.record("Packet Post started")
        self.recover_b2f()
        self.connection = Connection()
        self.results = queue.Queue()
        self._sync_events = queue.Queue()
        self._pending_tree_rows = {}
        self._tree_flush_after_id = None
        self._live_event_handler = None
        self.busy = False
        self.closing = False
        self.folder = "Inbox"
        self.current = None
        self.use_cp437_font = True
        self.cp437_font_family = self._detect_cp437_font()
        self.sort_col = "id"
        self.sort_desc = True
        self._col_labels = {
            "#0": "Thread",
            "kind": "Type",
            "from": "From",
            "to": "To",
            "subject": "Subject",
            "files": "Files",
            "date": "Date",
            "state": "State",
        }
        root.title(f"{APP_NAME} — Packet Mail")
        configure_identity(root)
        bind_standard_text_shortcuts(root)
        root.geometry("980x660")
        root.minsize(700, 450)
        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        for label, action in [("New", self.compose), ("Reply", self.reply), ("Forward", self.forward),
                              ("View thread", self.open_thread_window),
                              ("Send / Receive", self.send_receive), ("Send queued", self.send_queued),
                              ("Settings", self.settings), ("Font", self.choose_body_font)]:
            ttk.Button(bar, text=label, command=action).pack(side="left", padx=3)
        panes = ttk.Panedwindow(root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8)
        folders = ttk.Frame(panes, padding=5)
        panes.add(folders, weight=0)
        self.folder_var = tk.StringVar(value=self.folder)
        self.folder_buttons = {}
        for f in ("Inbox", "Drafts", "Outbox", "Sent", "Archive", "Trash"):
            button = ttk.Radiobutton(folders, text=f, value=f, variable=self.folder_var, command=self.change_folder)
            button.pack(anchor="w", pady=5)
            self.folder_buttons[f] = button
        ttk.Separator(folders).pack(fill="x", pady=8)
        ttk.Button(folders, text="Edit message", command=self.edit).pack(fill="x", pady=3)
        ttk.Button(folders, text="Move to trash", command=self.trash).pack(fill="x", pady=3)
        ttk.Button(folders, text="Restore", command=self.restore).pack(fill="x", pady=3)
        ttk.Button(folders, text="Delete on BBS", command=self.delete_remote).pack(fill="x", pady=3)
        right = ttk.Panedwindow(panes, orient="vertical")
        panes.add(right, weight=1)
        top = ttk.Frame(right)
        right.add(top, weight=1)
        self.tree = ttk.Treeview(top, columns=("kind", "from", "to", "subject", "files", "date", "state"),
                                  show="headings", selectmode="browse")
        for col, label, width in [("kind","Type",75),("from","From",95),("to","To",95),
                                  ("subject","Subject",250),("files","Files",55),("date","Date",135),("state","State",95)]:
            self.tree.heading(col, text=label, command=lambda c=col: self.sort_by(c))
            self.tree.column(col, width=width, minwidth=55)
        scroll = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        bold = tkfont.nametofont("TkDefaultFont").copy()
        bold.configure(weight="bold")
        self.unread_font = bold
        self.tree.tag_configure("unread", font=bold)
        self.tree.heading("#0", text="Thread", command=lambda: self.sort_by("#0"))
        self.tree.column("#0", width=185)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.show)
        self.tree.bind("<Double-1>", lambda _: self.edit() if self.folder in ("Drafts", "Outbox") else self.open_thread_window())
        bottom = ttk.Frame(right, padding=6)
        right.add(bottom, weight=1)
        self.heading = ttk.Label(bottom, text="Select a message", wraplength=760)
        self.heading.pack(anchor="w", pady=5)
        meta_row = ttk.Frame(bottom)
        meta_row.pack(anchor="w", pady=(0, 4))
        self.attachment_button = ttk.Button(meta_row, text="Attachments…", command=self.show_attachments, state="disabled")
        self.attachment_button.pack(side="left")
        self.sevenplus_button = ttk.Button(meta_row, text="Open 7+ file…", command=self.open_7plus_attachments, state="disabled")
        self.sevenplus_button.pack(side="left", padx=(6, 0))
        self.thread_button = ttk.Button(meta_row, text="Thread (1)", command=self.open_thread_window, state="disabled")
        self.thread_button.pack(side="left", padx=(6, 0))
        self.body = tk.Text(bottom, wrap="word", state="disabled", height=12)
        self.body.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="Ready")
        status_bar = ttk.Frame(root, padding=(8, 4))
        status_bar.pack(fill="x")
        self.connection_status = tk.StringVar(value="Disconnected")
        self.outbox_status = tk.StringVar(value="Outbox: 0")
        ttk.Label(status_bar, textvariable=self.connection_status).pack(side="left", padx=(0, 12))
        ttk.Separator(status_bar, orient="vertical").pack(side="left", fill="y", padx=4)
        ttk.Label(status_bar, textvariable=self.outbox_status).pack(side="left", padx=8)
        ttk.Label(status_bar, textvariable=self.status).pack(side="left", padx=8)
        self.next_status = tk.StringVar()
        ttk.Label(status_bar, textvariable=self.next_status).pack(side="right", padx=8)
        self.setup_features(panes)
        self.refresh()
        self.update_indicators()
        root.after(100, self.poll)
        root.protocol("WM_DELETE_WINDOW", self.close)
        if not self.config.callsign:
            root.after(200, self.first_run_setup)

    def first_run_setup(self):
        from .setup_wizard import SetupWizard
        if self.busy:
            return
        dialog = SetupWizard(self.root, self.config)
        if not dialog.result:
            return
        values, test = dialog.result
        self.config = Config(**{**asdict(self.config), **values})
        self.store.save_settings(asdict(self.config))
        if test:
            self.test_mail_connections(after=self.startup_check)
        else:
            self.startup_check()

    def test_mail_connections(self, after=None):
        if self.busy:
            return
        if not self.config.callsign:
            self.settings()
            return
        from .connection_tests import test_connections
        cfg = Config(**asdict(self.config))
        self.connection.close()
        def done(results, error):
            if error:
                messagebox.showerror("Connection tests", error, parent=self.root)
                return
            text = "\n\n".join(f"{'PASS' if ok else 'FAIL'} · {name}\n{detail}" for name, ok, detail in results)
            self.text_window("Connection tests", text, printable=False)
            if after and all(ok for _, ok, _ in results):
                after()
        self.run(lambda: test_connections(cfg), done, "Connection tests")

    def close(self, force=False):
        if self.busy:
            self.status.set("Please wait for the current session to finish.")
            return
        if not force and self.config.offer_send_on_exit:
            rows = self.store.list("Outbox")
            if rows:
                queued = sum(r["state"] == "Queued" for r in rows)
                choice = ExitOutboxDialog(self.root, queued, len(rows) - queued).result
                if choice == "send":
                    self.send_queued(skip_confirmation=True, shutdown_after=True)
                    return
                if choice != "exit":
                    return
        self.closing = True
        self._cancel_pending_flush()
        consolelog.record("Packet Post closed")
        self.connection.close()
        self.store.close()
        self.root.destroy()

    def update_indicators(self):
        if self.closing:
            return
        if not self.busy and self.connection.session and not self.connection.alive():
            self.connection.close()
        connected = self.connection.session is not None
        if self.busy and getattr(self, "active_transport", "") == "B2F":
            self.connection_status.set("B2F · working")
        elif connected:
            elapsed = int(time.monotonic() - self.connection.connected_at)
            name = self.connection.session.bbs_name or self.connection.session.config.host
            self.connection_status.set(f"Connected {name} · {elapsed // 60}:{elapsed % 60:02d}")
        else:
            self.connection_status.set("Connecting / busy" if self.busy else "Disconnected")
        self.next_status.set(self.next_check_text())
        unread = self.store.unread_count()
        self.folder_buttons["Inbox"].configure(text=f"Inbox ({unread})" if unread else "Inbox")
        rows = self.store.list("Outbox")
        queued = sum(r["state"] == "Queued" for r in rows)
        other = len(rows) - queued
        self.outbox_status.set(f"Outbox: {len(rows)}" + (f" ({queued} queued, {other} other)" if rows else ""))
        if hasattr(self, "_mail_menu") and hasattr(self, "_purge_menu_index"):
            self._mail_menu.entryconfigure(self._purge_menu_index, state="disabled" if self.busy else "normal")
        self.root.after(1000, self.update_indicators)

    def change_folder(self):
        self.folder = self.folder_var.get()
        self.current = None
        self.refresh()

    def sort_by(self, col):
        if self.sort_col == col:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = col
            self.sort_desc = col in ("date", "id")
        self.refresh()

    def _update_sort_headings(self):
        for col, base in self._col_labels.items():
            arrow = ""
            if self.sort_col == col:
                arrow = " ▼" if self.sort_desc else " ▲"
            self.tree.heading(col, text=base + arrow)

    def _sort_key(self, row, count, attachments):
        col = self.sort_col
        if col == "#0":
            return (count, (thread_subject(row["subject"]) or "").casefold(), int(row["id"]))
        if col == "kind":
            return ((row["kind"] or "").casefold(), int(row["id"]))
        if col == "from":
            return ((row["sender"] or "").casefold(), int(row["id"]))
        if col == "to":
            return ((row["recipient"] or "").casefold(), int(row["id"]))
        if col == "subject":
            return ((thread_subject(row["subject"]) or row["subject"] or "").casefold(), int(row["id"]))
        if col == "files":
            return (1 if row["id"] in attachments else 0, int(row["id"]))
        if col == "date":
            return ((row["date"] or row["stored_at"] or "").casefold(), int(row["id"]))
        if col == "state":
            rank = (2 if row["unread"] else 0) + (1 if row["flagged"] else 0) + int(row["priority"] or 0)
            return (rank, (row["state"] or "").casefold(), int(row["id"]))
        return (int(row["id"]),)

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.current = None
        self.heading.configure(text="Select a message")
        self.thread_button.configure(text="Thread (1)", state="disabled")
        self.set_body("")
        kind = {"Private": "P", "Bulletin": "B", "Traffic": "T"}.get(self.kind_filter.get(), "")
        summaries = list(self.store.thread_summaries(
            self.folder, self.search_var.get(), kind,
            self.unread_filter.get(), self.flag_filter.get()
        ))
        attachments = self.store.attachment_ids()
        summaries.sort(
            key=lambda item: self._sort_key(item[0], item[1], attachments),
            reverse=self.sort_desc,
        )
        self._update_sort_headings()
        self.tree.configure(show="tree headings" if self.config.thread_view else "headings")
        groups = {}
        if self.config.thread_view:
            for r, count in summaries:
                key = _row_field(r, "thread_id") or thread_subject(r["subject"])
                groups.setdefault(key, []).append((r, count))
        parents = {}
        for r, count in summaries:
            parent = ""
            badge = f"[{count}]" if count > 1 else ""
            if self.config.thread_view:
                key = _row_field(r, "thread_id") or thread_subject(r["subject"])
                if key not in parents:
                    parent = f"thread:{len(parents)}"
                    parents[key] = parent
                    label = thread_subject(r["subject"]) or "(no subject)"
                    total_in_group = len(groups[key])
                    self.tree.insert("", "end", iid=parent, text=f"{label} ({total_in_group})", open=True)
                parent = parents[key]
            state = r["state"] or ("Unread" if r["unread"] else "")
            if r["flagged"]:
                state = "⚑ " + state
            if r["priority"]:
                state = ("Urgent " if r["priority"] == 2 else "High ") + state
            self.tree.insert(
                parent, "end", iid=str(r["id"]), text=badge,
                tags=("unread",) if r["unread"] else (),
                values=(_kind_label(r["kind"]), r["sender"], r["recipient"], r["subject"],
                        "Yes" if r["id"] in attachments else "", r["date"], state),
            )

    @staticmethod
    def _detect_cp437_font():
        candidates = (
            "AcPlus IBM VGA 9x16",
            "AcPlus_IBM_VGA_9x16",
            "Px437 IBM VGA 8",
            "Px437 IBM VGA8",
            "Px437 ATI 8x16",
            "Terminus",
            "DejaVu Sans Mono",
            "Liberation Mono",
        )
        try:
            available = {name.casefold(): name for name in tkfont.families()}
        except tk.TclError:
            return "TkFixedFont"
        for name in candidates:
            if name.casefold() in available:
                return available[name.casefold()]
        return "TkFixedFont"

    def _body_font_spec(self):
        default_size = 13 if "VGA" in getattr(self, "cp437_font_family", "").upper() else 11
        family = getattr(self, "body_font_family", None) or (
            self.cp437_font_family if getattr(self, "use_cp437_font", True) else "TkFixedFont"
        )
        size = int(getattr(self, "body_font_size", default_size) or default_size)
        return family, size

    def _apply_body_font(self):
        try:
            family, size = self._body_font_spec()
            self.body.configure(font=(family, size))
        except Exception as exc:
            print(f"[ui] Failed to apply body font: {exc}")

    def choose_body_font(self):
        try:
            families = sorted({f for f in tkfont.families() if f and not f.startswith("@")}, key=str.casefold)
        except Exception:
            families = ["TkFixedFont"]
        cur_family, cur_size = self._body_font_spec()

        win = tk.Toplevel(self.root if hasattr(self, "root") else None)
        win.title("Message Font")
        win.transient(self.root if hasattr(self, "root") else None)
        win.grab_set()

        ttk.Label(win, text="Font family:").grid(row=0, column=0, sticky="w", padx=10, pady=(10, 4))
        family_var = tk.StringVar(value=cur_family)
        combo = ttk.Combobox(win, textvariable=family_var, values=families, width=38)
        combo.grid(row=0, column=1, padx=10, pady=(10, 4), sticky="ew")

        ttk.Label(win, text="Font size:").grid(row=1, column=0, sticky="w", padx=10, pady=4)
        size_var = tk.IntVar(value=cur_size)
        spin = ttk.Spinbox(win, from_=6, to=36, textvariable=size_var, width=8)
        spin.grid(row=1, column=1, padx=10, pady=4, sticky="w")

        preview = tk.Text(win, height=5, width=52, font=(cur_family, cur_size))
        preview.insert("1.0", "┌───┬───┐  G8MNY @ GB7CIP\n│ A │ B │  0123456789 ABCDEF")
        preview.configure(state="disabled")
        preview.grid(row=2, column=0, columnspan=2, padx=10, pady=8, sticky="nsew")

        def update_preview(*_):
            try:
                sz = max(6, min(36, int(size_var.get())))
                preview.configure(font=(family_var.get() or "TkFixedFont", sz))
            except Exception:
                pass

        family_var.trace_add("write", update_preview)
        size_var.trace_add("write", update_preview)

        def apply_and_close():
            try:
                chosen_family = (family_var.get() or "TkFixedFont").strip()
                chosen_size = max(6, min(36, int(size_var.get())))
                self.body_font_family = chosen_family
                self.body_font_size = chosen_size
                if hasattr(self, "config"):
                    if hasattr(self.config, "body_font_family"):
                        self.config.body_font_family = chosen_family
                    if hasattr(self.config, "body_font_size"):
                        self.config.body_font_size = chosen_size
                if hasattr(self, "save_config") and callable(self.save_config):
                    self.save_config()
                self._apply_body_font()
                if hasattr(self, "show") and getattr(self, "current", None) is not None:
                    self.show()
            except Exception as exc:
                print(f"[ui] Font selection error: {exc}")
            finally:
                win.destroy()

        def reset_vga():
            vga = getattr(self, "cp437_font_family", "TkFixedFont")
            family_var.set(vga)
            size_var.set(13 if "VGA" in vga.upper() else 11)

        btns = ttk.Frame(win)
        btns.grid(row=3, column=0, columnspan=2, pady=(0, 10))
        ttk.Button(btns, text="Reset VGA", command=reset_vga).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        ttk.Button(btns, text="Apply", command=apply_and_close).pack(side="left", padx=4)

    def set_body(self, text):
        self._apply_body_font()
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", text)
        self.body.configure(state="disabled")

    def show(self, _=None):
        selected = self.tree.selection()
        if not selected or not selected[0].isdigit():
            self.current = None
            self.heading.configure(text="Select a message")
            self.attachment_button.configure(state="disabled")
            self.thread_button.configure(text="Thread (1)", state="disabled")
            self.sevenplus_button.configure(state="disabled")
            self.set_body("")
            return
        self.current = int(selected[0])
        r = self.store.get(self.current)
        if not r:
            return
        self.heading.configure(text=f"[{_kind_label(r['kind'])}] {r['subject']}  |  {r['sender']} → {r['recipient']}  |  {r['date']}")
        files = self.store.attachments(r["id"])
        self.attachment_button.configure(text=f"Attachments ({len(files)})…", state="normal" if files else "disabled")
        tid = _row_field(r, "thread_id")
        thread_rows = self.store.thread_messages(tid) if tid else [r]
        t_count = len(thread_rows)
        self.thread_button.configure(text=f"Thread ({t_count})", state="normal" if t_count > 1 or tid else "disabled")
        self.sevenplus_button.configure(state="normal" if self._has_7plus_payload(r) else "disabled")
        self.set_body(_body_for_display(r, use_cp437=getattr(self, "use_cp437_font", True)))
        if r["unread"]:
            self.store.update(r["id"], unread=0)
            self.tree.item(str(r["id"]), tags=())
            state = r["state"] or ""
            if r["flagged"]:
                state = "⚑ " + state
            if r["priority"]:
                state = ("Urgent " if r["priority"] == 2 else "High ") + state
            self.tree.set(str(r["id"]), "state", state)

    def open_thread_window(self):
        r = self.selected()
        if not r:
            return
        tid = _row_field(r, "thread_id")
        rows = self.store.thread_messages(tid) if tid else [r]
        win = tk.Toplevel(self.root)
        win.title(f"Thread — {r['subject'] or '(no subject)'}")
        win.transient(self.root)
        win.geometry("780x540")
        frame = ttk.Frame(win, padding=10)
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="word", padx=8, pady=8)
        try:
            fam, sz = self._body_font_spec()
            text.configure(font=(fam, sz))
        except Exception:
            pass
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        for item in rows:
            parent_bid = _row_field(item, "parent_bid")
            header = (
                f"[{item['folder']}/{_kind_label(item['kind'])}] #{item['id']}  {item['sender']} → {item['recipient']}  ({item['date']})\n"
                f"Subject: {item['subject']}  |  BID: {item['bid'] or '-'}"
                + (f"  |  Reply-To: {parent_bid}" if parent_bid else "")
                + "\n" + ("-" * 72) + "\n"
            )
            text.insert("end", header)
            text.insert("end", _body_for_display(item, use_cp437=getattr(self, "use_cp437_font", True)) + "\n\n")
        text.configure(state="disabled")
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 8))
        bind_cancel(win)

    def selected(self):
        return self.store.get(self.current) if self.current is not None else None

    def _7plus_group_for_row(self, row):
        if row is None:
            return None
        folder_rows = [dict(r) for r in self.store.list(self.folder)]
        grp = find_group_for_row(folder_rows, row)
        if grp is not None:
            return grp
        tid = _row_field(row, "thread_id")
        if tid:
            trows = [dict(r) for r in self.store.thread_messages(tid)]
            grp = find_group_for_row(trows, row)
            if grp is not None:
                return grp
        return None

    def _7plus_candidate_rows(self, row):
        if row is None:
            return []
        grp = self._7plus_group_for_row(row)
        if grp is not None:
            return [grp.parts[p] for p in sorted(grp.parts)]
        tid = _row_field(row, "thread_id")
        rows = list(self.store.thread_messages(tid)) if tid else [row]
        matched = [item for item in rows if self._has_7plus_payload(item)]
        return matched or ([row] if self._has_7plus_payload(row) else [])

    @classmethod
    def _has_7plus_payload(cls, row):
        subj = _row_field(row, "subject", "")
        if parse_part_info(subj) is not None:
            return True
        body = _row_field(row, "body", "")
        raw_body = _row_field(row, "raw_body", "")
        if isinstance(raw_body, (bytes, bytearray)):
            raw_text = raw_body.decode("latin-1", errors="replace")
        else:
            raw_text = str(raw_body or "")
        return ("go_7+." in body) or ("go_7+." in raw_text) or bool(re.search(r"\b7\s*plus\b|\b7plus\b", subj, re.I))

    def _write_7plus_temp_files(self, row):
        import os

        grp = self._7plus_group_for_row(row)
        rows = self._7plus_candidate_rows(row)
        filename, data, warnings = _decode_7plus_rows(rows)
        if not data:
            detail = "; ".join(warnings) if warnings else "no decodable 7+ lines found"
            if grp is not None and grp.missing:
                detail = f"missing parts {grp.missing} of {grp.total}; {detail}"
            raise ValueError(f"Could not decode 7+ payload ({detail}).")
        if grp is not None and not grp.complete:
            missing = ", ".join(str(p) for p in grp.missing)
            warnings.append(f"Missing part(s) {missing} of {grp.total}; output may be incomplete.")
        base_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "pmmlinux-7plus"
        run_dir = base_dir / f"msg-{row['id']}-{secrets.token_hex(4)}"
        run_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(base_dir, 0o700)
            os.chmod(run_dir, 0o700)
        except OSError:
            pass
        target = run_dir / _safe_temp_filename(filename)
        target.write_bytes(data)
        return run_dir, [target], warnings

    @staticmethod
    def _launch_desktop_target(target_path):
        import shutil
        import subprocess

        for cmd in (("xdg-open", str(target_path)), ("gio", "open", str(target_path))):
            exe = shutil.which(cmd[0])
            if exe:
                subprocess.Popen(
                    [exe, *cmd[1:]],
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
        return False

    def open_7plus_attachments(self):
        r = self.selected()
        if not r:
            return
        try:
            run_dir, files, warnings = self._write_7plus_temp_files(r)
        except ValueError as exc:
            messagebox.showwarning("7+ attachment", str(exc), parent=self.root)
            return
        except OSError as exc:
            messagebox.showerror("7+ attachment", f"Could not write temporary file: {exc}", parent=self.root)
            return

        win = tk.Toplevel(self.root)
        win.transient(self.root)
        win.title("7+ decoded attachments")
        ttk.Label(win, text=f"Temporary folder: {run_dir}", padding=(10, 10, 10, 4), wraplength=540).pack(anchor="w")
        if warnings:
            ttk.Label(win, text="Warnings: " + " | ".join(warnings), padding=(10, 0, 10, 6), wraplength=540).pack(anchor="w")
        listing = tk.Listbox(win, width=64, height=min(8, max(3, len(files))), exportselection=False)
        listing.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        for p in files:
            listing.insert("end", f"{p.name} ({p.stat().st_size} bytes)")
        listing.selection_set(0)

        def selected_file():
            sel = listing.curselection()
            return files[sel[0]] if sel else files[0]

        def open_default():
            target = selected_file()
            if not self._launch_desktop_target(target):
                messagebox.showerror("Open attachment", "No desktop opener (xdg-open / gio) found.", parent=win)

        def show_in_explorer():
            if not self._launch_desktop_target(run_dir):
                messagebox.showerror("File explorer", "No file manager opener (xdg-open / gio) found.", parent=win)

        btns = ttk.Frame(win, padding=10)
        btns.pack(fill="x")
        ttk.Button(btns, text="Open in default app", command=open_default).pack(side="left")
        ttk.Button(btns, text="Show in file explorer", command=show_in_explorer).pack(side="left", padx=6)
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
        bind_cancel(win)
        self.status.set(f"Extracted {len(files)} 7+ file(s) to {run_dir}")

    def show_attachments(self):
        if self.current is None:
            return
        files = self.store.attachments(self.current)
        win = tk.Toplevel(self.root)
        win.transient(self.root)
        win.title("Message attachments")
        listing = tk.Listbox(win, width=55, height=min(8, max(3, len(files))), exportselection=False)
        listing.pack(fill="x", padx=10, pady=(10, 6))
        for item in files:
            listing.insert("end", f"{item['name']} ({len(item['data'])} bytes)")
        preview_box = ttk.Frame(win)
        preview_box.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        def on_select(_=None):
            for child in preview_box.winfo_children():
                child.destroy()
            sel = listing.curselection()
            if not sel:
                return
            item = files[sel[0]]
            pv = build_image_preview(preview_box, item["name"], item["data"])
            if pv is not None:
                pv.pack(pady=4)
        listing.bind("<<ListboxSelect>>", on_select)
        if files:
            listing.selection_set(0)
            on_select()
        def save_file():
            selection = listing.curselection()
            if not selection:
                return
            item = files[selection[0]]
            name = item["name"].replace("\\", "/").split("/")[-1]
            path = filedialog.asksaveasfilename(parent=win, initialfile=name, title="Save attachment")
            if path:
                try:
                    Path(path).write_bytes(item["data"])
                except OSError as exc:
                    messagebox.showerror("Save attachment", str(exc), parent=win)
        ttk.Button(win, text="Save selected…", command=save_file).pack(side="left", padx=10, pady=(0, 10))
        ttk.Button(win, text="Close", command=win.destroy).pack(side="right", padx=10, pady=(0, 10))
        bind_cancel(win)

    def run(self, work, done, operation="Mail session"):
        if self.busy:
            self.status.set("A session is already running.")
            return False
        self.busy = True
        self.active_transport = "B2F" if operation == "B2F exchange" else ""
        consolelog.record(f"{operation}: started")
        original_done = done
        def done(result, error):
            operation_error = error or (result.get("error") if operation == "B2F exchange" and isinstance(result, dict) else None)
            if operation == "B2F exchange" and isinstance(result, dict) and not operation_error:
                if any(status != "sent" for status in result.get("status", {}).values()):
                    operation_error = "Some messages were not confirmed sent"
            secret = getattr(getattr(self, "config", None), "password", "")
            safe_error = redact_secret(operation_error, secret) if operation_error else None
            consolelog.record(f"{operation}: failed — {safe_error}" if safe_error else f"{operation}: completed")
            self.store.log(operation, safe_error or "Completed")
            self.status.set(f"{operation} failed" if operation_error else f"{operation} complete")
            original_done(result, error)
        self.status.set(f"{operation} in progress…" if self.connection.session else "Connecting to LinBPQ…")
        self.connection_status.set("B2F · connecting" if self.active_transport == "B2F" else
                                   "Connected · working" if self.connection.session else "Connecting / busy")
        def worker():
            secret = getattr(getattr(self, "config", None), "password", "")
            try:
                self.results.put((done, work(), None))
            except Exception as exc:
                self.results.put((done, None, redact_secret(exc, secret)))
        threading.Thread(target=worker, daemon=True).start()
        return True

    def confirm_action(self, title, text, parent=None):
        return not self.config.confirm_actions or messagebox.askyesno(title, text, parent=parent or self.root)

    _tree_flush_interval_ms = 200

    def _ensure_live_state(self):
        if not hasattr(self, "_sync_events") or self._sync_events is None:
            self._sync_events = queue.Queue()
        if not hasattr(self, "_pending_tree_rows") or self._pending_tree_rows is None:
            self._pending_tree_rows = {}
        if not hasattr(self, "_tree_flush_after_id"):
            self._tree_flush_after_id = None
        if not hasattr(self, "_live_event_handler"):
            self._live_event_handler = None

    def _emit_sync_event(self, event_type, payload):
        """Enqueue a verified/committed worker event for the Tk main thread."""
        self._ensure_live_state()
        self._sync_events.put((event_type, payload))

    def _drain_sync_events(self):
        self._ensure_live_state()
        handler = self._live_event_handler
        while True:
            try:
                event_type, payload = self._sync_events.get_nowait()
            except queue.Empty:
                break
            if handler is not None:
                handler(event_type, payload)

    def _cancel_pending_flush(self):
        self._ensure_live_state()
        after_id = self._tree_flush_after_id
        self._tree_flush_after_id = None
        if after_id is not None and hasattr(self, "root"):
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        self._pending_tree_rows.clear()

    def _refresh_folder_badges(self):
        if hasattr(self, "folder_buttons") and "Inbox" in self.folder_buttons:
            unread = self.store.unread_count()
            self.folder_buttons["Inbox"].configure(text=f"Inbox ({unread})" if unread else "Inbox")
        if hasattr(self, "outbox_status"):
            rows = self.store.list("Outbox")
            queued = sum(r["state"] == "Queued" for r in rows)
            other = len(rows) - queued
            self.outbox_status.set(f"Outbox: {len(rows)}" + (f" ({queued} queued, {other} other)" if rows else ""))

    def _row_matches_active_filters(self, row):
        if row["folder"] != getattr(self, "folder", "Inbox"):
            return False
        if hasattr(self, "kind_filter"):
            kind = {"Private": "P", "Bulletin": "B", "Traffic": "T"}.get(self.kind_filter.get(), "")
            if kind and row["kind"] != kind:
                return False
        if hasattr(self, "unread_filter") and self.unread_filter.get() and not row["unread"]:
            return False
        if hasattr(self, "flag_filter") and self.flag_filter.get() and not row["flagged"]:
            return False
        if hasattr(self, "search_var"):
            query = self.search_var.get().strip().casefold()
            if query:
                haystack = " ".join(
                    str(_row_field(row, k, "")) for k in ("sender", "recipient", "subject", "body", "date")
                ).casefold()
                if query not in haystack:
                    return False
        return True

    def _format_tree_row(self, row, attachments):
        state = row["state"] or ("Unread" if row["unread"] else "")
        if row["flagged"]:
            state = "⚑ " + state
        if row["priority"]:
            state = ("Urgent " if row["priority"] == 2 else "High ") + state
        tags = ("unread",) if row["unread"] else ()
        values = (
            _kind_label(row["kind"]),
            row["sender"],
            row["recipient"],
            row["subject"],
            "Yes" if row["id"] in attachments else "",
            row["date"],
            state,
        )
        return values, tags

    def _queue_tree_upsert(self, mail_id, folder):
        """Coalesce an incremental Treeview insert/update for a committed row."""
        self._ensure_live_state()
        self._refresh_folder_badges()
        if folder != getattr(self, "folder", "Inbox"):
            return
        self._pending_tree_rows[int(mail_id)] = folder
        if self._tree_flush_after_id is None and hasattr(self, "root"):
            self._tree_flush_after_id = self.root.after(self._tree_flush_interval_ms, self._flush_pending_rows)

    def _find_or_create_thread_parent(self, row):
        key = _row_field(row, "thread_id") or thread_subject(row["subject"])
        label = thread_subject(row["subject"]) or "(no subject)"
        for item_id in self.tree.get_children(""):
            if str(item_id) == f"thread:{key}":
                return item_id
        parent = f"thread:{key}"
        pos = 0 if (getattr(self, "sort_col", "id") == "id" and getattr(self, "sort_desc", True)) else "end"
        self.tree.insert("", pos, iid=parent, text=label, open=True)
        return parent

    def _flush_pending_rows(self):
        self._ensure_live_state()
        self._tree_flush_after_id = None
        if getattr(self, "closing", False) or not self._pending_tree_rows:
            return
        pending_ids = list(self._pending_tree_rows.keys())
        self._pending_tree_rows.clear()
        if not hasattr(self, "tree"):
            return
        selection = self.tree.selection()
        focus = self.tree.focus()
        try:
            yview = self.tree.yview()
        except Exception:
            yview = None
        attachments = self.store.attachment_ids()
        thread_view = bool(getattr(getattr(self, "config", None), "thread_view", False))
        insert_pos = 0 if (getattr(self, "sort_col", "id") == "id" and getattr(self, "sort_desc", True)) else "end"
        for mail_id in pending_ids:
            row = self.store.get(mail_id)
            iid = str(mail_id)
            if not row or not self._row_matches_active_filters(row):
                continue
            values, tags = self._format_tree_row(row, attachments)
            if self.tree.exists(iid):
                self.tree.item(iid, tags=tags, values=values)
            else:
                parent = self._find_or_create_thread_parent(row) if thread_view else ""
                self.tree.insert(parent, insert_pos, iid=iid, text="", tags=tags, values=values)
        if selection:
            valid = [s for s in selection if self.tree.exists(s)]
            if valid:
                self.tree.selection_set(valid)
        if focus and self.tree.exists(focus):
            self.tree.focus(focus)
        if yview is not None:
            try:
                self.tree.yview_moveto(yview[0])
            except Exception:
                pass

    def _reconcile_view(self):
        """Cancel pending coalesced updates, drain remaining events, and reconcile cleanly."""
        self._cancel_pending_flush()
        self._drain_sync_events()
        self._cancel_pending_flush()
        if not hasattr(self, "tree"):
            return
        selection = self.tree.selection()
        focus = self.tree.focus()
        current_id = getattr(self, "current", None)
        try:
            yview = self.tree.yview()
        except Exception:
            yview = None
        self.refresh()
        if selection:
            valid = [s for s in selection if self.tree.exists(s)]
            if valid:
                self.tree.selection_set(valid)
                if current_id is not None and self.tree.exists(str(current_id)):
                    self.current = current_id
        if focus and self.tree.exists(focus):
            self.tree.focus(focus)
        if yview is not None:
            try:
                self.tree.yview_moveto(yview[0])
            except Exception:
                pass
        self._refresh_folder_badges()

    def poll(self):
        self._drain_sync_events()
        try:
            while True:
                done, result, error = self.results.get_nowait()
                self.busy = False
                try:
                    done(result, error)
                except Exception as exc:
                    consolelog.record(f"Poll callback error: {exc}")
                    self.status.set(f"Error: {exc}")
                if self.closing:
                    return
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def settings(self):
        win = tk.Toplevel(self.root)
        bind_cancel(win)
        win.title("LinBPQ connection")
        win.transient(self.root)
        values, entries = {}, {}
        for i, (key, label) in enumerate([("host","Host"),("port","TCP port"),("callsign","Callsign"),
                                         ("username","Login name (optional)"),("bbs_command","BBS command"),
                                         ("password","Password"),("node_prompt","Node prompt pattern"),
                                         ("bbs_prompt","BBS prompt pattern"),("timeout","Timeout in seconds")]):
            ttk.Label(win, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=4)
            v = tk.StringVar(value=str(getattr(self.config, key)))
            values[key] = v
            entries[key] = ttk.Entry(win, textvariable=v, width=42, show="*" if key == "password" else "")
            entries[key].grid(row=i, column=1, padx=8, pady=4)
        via = tk.BooleanVar(value=self.config.via_node)
        debug = tk.BooleanVar(value=self.config.debug)
        remember = tk.BooleanVar(value=self.config.remember_password)
        confirm = tk.BooleanVar(value=self.config.confirm_actions)
        offer_exit = tk.BooleanVar(value=self.config.offer_send_on_exit)
        visible = tk.BooleanVar(value=False)
        hints = tk.BooleanVar(value=self.config.hover_help)
        advanced = {key: getattr(self.config, key) for fields in DIALOGUE_FIELDS.values() for key, _ in fields}
        def show_password():
            entries["password"].configure(show="" if visible.get() else "*")
        ttk.Checkbutton(win, text="Show password", variable=visible, command=show_password).grid(row=9, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(win, text="Remember password on this computer (plaintext in local database)", variable=remember).grid(row=10, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(win, text="Enter BBS through node command", variable=via).grid(row=11, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(win, text="Record terminal debug output", variable=debug).grid(row=12, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(win, text="Show compose hover help", variable=hints).grid(row=13, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(win, text="Ask for confirmation before actions", variable=confirm).grid(row=14, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(win, text="Offer to send Outbox messages on shutdown", variable=offer_exit).grid(row=15, columnspan=2, sticky="w", padx=8)
        ttk.Button(win, text="Advanced BBS dialogue…",
                   command=lambda: self.dialogue_settings(win, advanced)).grid(row=16, column=1, sticky="w", padx=8, pady=6)
        def save():
            try:
                d = validate_connection_settings(
                    {k: v.get() for k, v in values.items()},
                    b2f_target=self.config.b2f_target,
                    b2f_port=self.config.b2f_port,
                )
                validate_dialogue({**d, **advanced})
                self.config = Config(**{**asdict(self.config), **d, **advanced, "via_node": via.get(),
                                        "debug": debug.get(), "remember_password": remember.get(),
                                        "hover_help": hints.get(), "confirm_actions": confirm.get(),
                                        "offer_send_on_exit": offer_exit.get()})
                self.store.save_settings(asdict(self.config))
                win.destroy()
            except (ValueError, re.error) as exc:
                messagebox.showerror("Settings", str(exc), parent=win)
        ttk.Button(win, text="Save", command=save).grid(row=17, column=1, sticky="e", padx=8, pady=8)

    def dialogue_settings(self, parent, advanced):
        win = tk.Toplevel(parent)
        bind_cancel(win)
        win.title("Advanced BBS dialogue")
        win.transient(parent)
        win.grab_set()
        tabs = ttk.Notebook(win)
        tabs.pack(fill="both", expand=True, padx=10, pady=10)
        values = {}
        for tab_name, fields in DIALOGUE_FIELDS.items():
            tab = ttk.Frame(tabs, padding=8)
            tabs.add(tab, text=tab_name)
            tab.columnconfigure(0, weight=1)
            for row, (key, label) in enumerate(fields):
                ttk.Label(tab, text=label).grid(row=row * 2, column=0, sticky="w", pady=(4, 0))
                values[key] = tk.StringVar(value=advanced[key])
                ttk.Entry(tab, textvariable=values[key], width=64).grid(row=row * 2 + 1, column=0, sticky="ew")
        ttk.Label(win, text="Received prompts use Python regular expressions. Commands use the placeholders shown.",
                  wraplength=500, padding=(10, 0)).pack(anchor="w")
        buttons = ttk.Frame(win, padding=10)
        buttons.pack(fill="x")
        def defaults():
            config = Config()
            for key, var in values.items():
                var.set(getattr(config, key))
        def apply():
            updated = {key: var.get() for key, var in values.items()}
            try:
                validate_dialogue({**asdict(self.config), **updated})
            except (ValueError, re.error) as exc:
                messagebox.showerror("BBS dialogue", str(exc), parent=win)
                return
            advanced.update(updated)
            win.destroy()
        ttk.Button(buttons, text="Restore defaults", command=defaults).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Apply", command=apply).pack(side="right", padx=5)

    def sync(self, sent_count=0):
        if self.busy:
            return
        if not self.config.callsign:
            self.settings()
            return
        self.begin_mail_report()
        self._ensure_live_state()
        cfg = Config(**asdict(self.config))
        node = node_id(cfg)
        known_rows = [dict(r) for folder in ("Inbox", "Trash", "Archive", "Sent")
                      for r in self.store.list(folder) if r["node"].casefold() == node.casefold()]
        known = {r["number"]: r for r in known_rows if r["number"] is not None}
        known_by_bid = {r["bid"].strip().upper(): r for r in known_rows if (r["bid"] or "").strip()}
        prev_last_num = self.store.get_last_num(node)
        seen = self.store.seen_pop(node) if cfg.attachment_pop_enabled else set()
        committed_terminal = set()
        committed_pop = set()
        live_counts = {"text": 0, "pop": 0, "skipped": 0}

        def commit_terminal_msg(number, m):
            key = (number, m.get("bid", ""))
            if key in committed_terminal:
                return
            committed_terminal.add(key)
            existing = self.store.find_bid(node, m["bid"]) if m.get("bid") else None
            if existing:
                if existing["number"] is None:
                    self.store.update(existing["id"], number=number)
                    self._queue_tree_upsert(existing["id"], existing["folder"])
                return
            mail_id = self.store.add(
                folder="Inbox", node=node, number=number, bid=m["bid"],
                kind=m["kind"], sender=m["sender"], recipient=m["to"],
                subject=m["subject"], body=m["body"], date=m["date"], unread=1,
            )
            raw_bytes = m.get("raw_bytes")
            if raw_bytes is None and isinstance(m.get("body"), str):
                raw_bytes = m["body"].encode("latin-1", errors="replace")
            self.store.set_raw_body(mail_id, raw_bytes)
            _maybe_ingest_wp_bulletin(self.store, getattr(self, "config", None), mail_id, raw_bytes)
            self.mail_report.text_received += 1
            live_counts["text"] += 1
            self.status.set(
                f"Receiving… (text: {live_counts['text']}, POP3: {live_counts['pop']}, skipped: {live_counts['skipped']})"
            )
            self._queue_tree_upsert(mail_id, "Inbox")

        def commit_pop_msg(uid, m):
            if uid in committed_pop:
                return
            committed_pop.add(uid)
            if m.get("files"):
                self.mail_report.attachment_received += 1
                existing = self.store.find_bid(node, uid)
                mail_id = existing["id"] if existing else self.store.add(
                    folder="Inbox", node=node, bid=uid, kind="P", sender=m["sender"], recipient=m["recipient"],
                    subject=m["subject"], body=m["body"], date=m["date"], unread=1,
                )
                folder = existing["folder"] if existing else "Inbox"
                if existing:
                    self.store.update(mail_id, body=m["body"])
                self.store.set_attachments(mail_id, m["files"])
                raw_bytes = m.get("raw_bytes")
                if raw_bytes is None and isinstance(m.get("body"), str):
                    raw_bytes = m["body"].encode("latin-1", errors="replace")
                self.store.set_raw_body(mail_id, raw_bytes)
                _maybe_ingest_wp_bulletin(self.store, getattr(self, "config", None), mail_id, raw_bytes)
                live_counts["pop"] += 1
                self.status.set(
                    f"Receiving… (text: {live_counts['text']}, POP3: {live_counts['pop']}, skipped: {live_counts['skipped']})"
                )
                self._queue_tree_upsert(mail_id, folder)
            self.store.mark_pop(node, uid)

        def on_sync_event(event_type, payload):
            if event_type == "terminal_msg":
                number, msg = payload
                commit_terminal_msg(number, msg)
            elif event_type == "terminal_skip":
                live_counts["skipped"] += 1
                self.status.set(
                    f"Receiving… (text: {live_counts['text']}, POP3: {live_counts['pop']}, skipped: {live_counts['skipped']})"
                )
            elif event_type == "pop3_msg":
                uid, msg = payload
                commit_pop_msg(uid, msg)
            elif event_type == "terminal_last_num":
                self.store.set_last_num(node, payload)

        self._live_event_handler = on_sync_event

        def work():
            items, errors, skipped = [], [], 0
            active_session = None
            try:
                with self.connection.use(cfg) as s:
                    active_session = s
                    rows = list(s.mine())
                    listed_nums = [r.get("number") for r in rows if isinstance(r.get("number"), int)]
                    listed_max = max(listed_nums, default=0)
                    rollover_hint = bool(listed_nums) and listed_max < prev_last_num and not (set(known) & set(listed_nums))
                    since_num = 0 if rollover_hint else prev_last_num
                    for fetch_name, fn in (("bulletins", getattr(s, "bulletins", None)),
                                           ("traffic", getattr(s, "traffic", None))):
                        if callable(fn):
                            try:
                                if fetch_name == "bulletins":
                                    try:
                                        rows.extend(fn(since_number=since_num))
                                    except TypeError:
                                        rows.extend(fn())
                                else:
                                    rows.extend(fn())
                            except BpqError as exc:
                                errors.append(f"{fetch_name}: {exc}")
                    seen_numbers = set()
                    max_num = 0 if rollover_hint else prev_last_num
                    for row in rows:
                        num = row["number"]
                        if num in seen_numbers:
                            continue
                        seen_numbers.add(num)
                        if num > max_num:
                            max_num = num
                        old = None if rollover_hint else known.get(num)
                        if old and (
                            (old["subject"] or "").strip() == (row["subject"] or "").strip()
                            and (old["sender"] or "").split("@", 1)[0].strip().casefold() == (row["sender"] or "").split("@", 1)[0].strip().casefold()
                            and (old["kind"] or "").strip().upper()[:1] == (row["kind"] or "").strip().upper()[:1]
                        ):
                            skipped += 1
                            self._emit_sync_event("terminal_skip", num)
                            continue
                        try:
                            msg = s.read(num)
                            bid_u = (msg.get("bid") or "").strip().upper()
                            if (old and bid_u and (old["bid"] or "").strip().upper() == bid_u) or (bid_u and bid_u in known_by_bid):
                                skipped += 1
                                self._emit_sync_event("terminal_skip", num)
                                continue
                            if bid_u:
                                known_by_bid[bid_u] = msg
                            items.append((num, msg))
                            self._emit_sync_event("terminal_msg", (num, msg))
                        except BpqError as exc:
                            errors.append(f"#{num}: {exc}")
                    self._emit_sync_event("terminal_last_num", max_num)
            finally:
                _disconnect_mail_session(active_session, cfg, consolelog)
            pop_items = []
            if cfg.attachment_pop_enabled:
                pop_errors = []
                try:
                    pop_items = attachment_mail.fetch_mail(
                        cfg,
                        seen,
                        errors=pop_errors,
                        on_message=lambda uid, parsed: self._emit_sync_event("pop3_msg", (uid, parsed)),
                    )
                    errors.extend(f"POP3 attachments: {msg}" for msg in pop_errors)
                except Exception as exc:
                    errors.append(f"POP3 attachments: {exc}")
            return items, errors, skipped, pop_items, max_num

        def done(result, error):
            background = self.background
            self.background = False
            try:
                self._drain_sync_events()
                if error:
                    self.status.set("Receive failed")
                    self.finish_mail_report(error)
                    if not background:
                        messagebox.showerror("Receive", error)
                    return
                items, errors, skipped, pop_items, _max_num = result
                self.mail_report.skipped += skipped
                self.mail_report.errors.extend(errors)
                self.sync_summary = f"Sent {sent_count} · Text received {len(items)} · Skipped {skipped}"
                for number, m in items:
                    commit_terminal_msg(number, m)
                for uid, m in pop_items:
                    commit_pop_msg(uid, m)
            finally:
                self._live_event_handler = None
                self._reconcile_view()
            self.status.set(self.sync_summary + (f" · {len(errors)} errors" if errors else ""))
            self.notify_new(len(items))
            self.store.log("Sync summary", f"{sent_count} sent, {len(items)} received, {skipped} skipped, {len(errors)} errors"
                           + ("\n" + "\n".join(errors) if errors else ""))
            if errors and not background:
                messagebox.showwarning("Receive", "\n".join(errors))
            if cfg.b2f_target and b2f.helper_path(cfg):
                if not background and not self.config.b2f_receive_decided:
                    choice = messagebox.askyesno("Receive attachments automatically",
                        "Use B2F during mail checks to receive complete messages and attachments?\n\n"
                        "LinBPQ may mark messages forwarded or remove personal messages from its mailbox. "
                        "You can change this in B2F settings.", parent=self.root)
                    self.config.b2f_auto_receive = choice
                    self.config.b2f_receive_decided = True
                    self.store.save_settings(asdict(self.config))
                if self.config.b2f_auto_receive:
                    self.start_b2f([], automatic=True)
                    return
            self.finish_mail_report()
        self.run(work, done, "Receive")

    def compose(self, recipient="", subject="", body="", kind="P", edit_id=None, files=None,
                parent_bid="", thread_id=""):
        win = tk.Toplevel(self.root)
        win.title("Compose packet message")
        win.geometry("760x520")
        win.minsize(500, 320)
        win.transient(self.root)
        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)
        types = {
            "Private (P) — personal mail": "P",
            "Bulletin (B) — public information": "B",
            "Traffic (T) — formal message traffic": "T",
        }
        typ = tk.StringVar(value=next((label for label, code in types.items() if code == kind), next(iter(types))))
        ttk.Label(frame, text="Type").grid(row=0, column=0, sticky="w")
        type_choice = ttk.Combobox(frame, textvariable=typ, values=tuple(types), state="readonly", width=42)
        type_choice.grid(row=0, column=1, sticky="ew", padx=(12, 0), pady=4)
        if self.config.hover_help:
            hover_hint(type_choice, "Private mail is addressed to a recipient. Bulletins are distributed publicly. Traffic is used for formal message handling.")
        dest, title = tk.StringVar(value=recipient), tk.StringVar(value=subject)
        ttk.Label(frame, text="To").grid(row=1, column=0, sticky="w", pady=4)
        addresses = [r["address"] for r in self.store.records("contacts")]
        recipient_entry = ttk.Combobox(frame, textvariable=dest, values=addresses)
        recipient_entry.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=4)
        ttk.Label(frame, text="Subject").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=title).grid(row=2, column=1, sticky="ew", padx=(12, 0), pady=4)
        frame.columnconfigure(1, weight=1)
        body_frame = ttk.Frame(frame)
        body_frame.grid(row=4, column=0, columnspan=2, sticky="nsew", pady=(10, 8))
        content = tk.Text(body_frame, wrap="word", width=1, height=1, undo=True)
        body_scroll = ttk.Scrollbar(body_frame, orient="vertical", command=content.yview)
        content.configure(yscrollcommand=body_scroll.set)
        body_scroll.pack(side="right", fill="y")
        content.pack(side="left", fill="both", expand=True)
        content.insert("1.0", body)
        templates = {
            "ICS 213": "TO:\nFROM:\nSUBJECT:\nDATE/TIME:\n\nMESSAGE:\n\n\nSIGNATURE:\n",
            "NTS radiogram": "NUMBER:  PRECEDENCE:  HANDLING INSTRUCTIONS:\nSTATION OF ORIGIN:  CHECK:  PLACE OF ORIGIN:\nTIME FILED:  DATE:\n\nADDRESS:\n\nTEXT:\n\nSIGNATURE:\n",
        }
        template = tk.StringVar(value="Insert form…")
        forms = {
            "ICS 213 — incident message form": templates["ICS 213"],
            "NTS radiogram — formal traffic form": templates["NTS radiogram"],
        }
        forms.update({r["name"]: r["body"] for r in self.store.records("templates")})
        ttk.Label(frame, text="Form").grid(row=3, column=0, sticky="w")
        form_row = ttk.Frame(frame)
        form_row.grid(row=3, column=1, sticky="ew", padx=(12, 0), pady=4)
        form_row.columnconfigure(0, weight=1)
        chooser = ttk.Combobox(form_row, textvariable=template, values=tuple(forms), state="readonly", width=12)
        chooser.grid(row=0, column=0, sticky="ew")
        builder = ttk.Menubutton(form_row, text="Form builder")
        builder_menu = tk.Menu(builder, tearoff=False)
        for label in ("NTS", "ICS213", "ICS309"):
            builder_menu.add_command(label=label, command=lambda name=label: self.structured_form(win, content, name))
        builder.configure(menu=builder_menu)
        builder.grid(row=0, column=1, padx=(8, 0))
        if self.config.hover_help:
            hover_hint(chooser, "Insert an editable text form into the message. ICS 213 is an incident message form. NTS is a radiogram for formal traffic.")
        frame.rowconfigure(4, weight=1)
        if files is None and edit_id is not None:
            files = [(r["name"], r["data"]) for r in self.store.attachments(edit_id)]
        files = list(files or [])
        attachment_row = ttk.Frame(frame)
        attachment_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        file_label = tk.StringVar()
        def update_files():
            file_label.set(", ".join(name for name, _ in files) or "No attachments")
        def attach():
            for filename in filedialog.askopenfilenames(parent=win, title="Attach files"):
                path = Path(filename)
                try:
                    limit = self.config.attachment_limit_mb * 1024 * 1024
                    remaining = limit - sum(len(data) for _, data in files)
                    with path.open("rb") as stream:
                        data = stream.read(remaining + 1)
                    if len(data) > remaining:
                        raise ValueError("Total attachments exceed the configured size limit.")
                    attachment_mail.validate_files([(path.name, data)], self.config.attachment_limit_mb)
                    files.append((path.name, data))
                except (OSError, ValueError) as exc:
                    messagebox.showerror("Attach file", str(exc), parent=win)
            update_files()
        def remove_file():
            if not files:
                return
            dialog = tk.Toplevel(win)
            dialog.title("Remove attachment")
            listing = tk.Listbox(dialog, exportselection=False)
            listing.pack(fill="both", expand=True, padx=8, pady=8)
            for name, _ in files:
                listing.insert("end", name)
            def remove():
                if listing.curselection():
                    files.pop(listing.curselection()[0])
                    update_files()
                    dialog.destroy()
            ttk.Button(dialog, text="Remove", command=remove).pack(pady=6)
            bind_cancel(dialog)
        ttk.Button(attachment_row, text="Attach file…", command=attach).pack(side="left")
        ttk.Button(attachment_row, text="Remove…", command=remove_file).pack(side="left", padx=5)
        ttk.Label(attachment_row, textvariable=file_label).pack(side="left", padx=5)
        update_files()
        ttk.Separator(frame).grid(row=6, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        actions = ttk.Frame(frame)
        actions.grid(row=7, column=0, columnspan=2, sticky="ew")
        actions.columnconfigure(1, weight=1)
        def insert_form(_):
            if not content.get("1.0", "end-1c").strip() or self.confirm_action(
                    "Insert form", "Append this form to the message?", parent=win):
                content.insert("end", forms[template.get()])
            template.set("Insert form…")
        chooser.bind("<<ComboboxSelected>>", insert_form)
        def save(draft=False, send_now=False):
            to, sub, msg = dest.get().strip(), title.get().strip(), content.get("1.0", "end-1c")
            if send_now and self.busy:
                messagebox.showinfo("Send now", "A session is already running. Please try again when it finishes.", parent=win)
                return
            if send_now and not self.config.callsign:
                messagebox.showinfo("Send now", "Set your callsign in connection settings first.", parent=win)
                self.settings()
                return
            if not draft:
                try:
                    validate_message(types[typ.get()], to, sub, msg, self.config.end_message)
                except ValueError as exc:
                    messagebox.showerror("Message", str(exc), parent=win)
                    return
            if send_now and not self.confirm_action("Send now", "Transmit this message to the BBS now?", parent=win):
                return
            folder = "Drafts" if draft else "Outbox"
            fields = dict(folder=folder, kind=types[typ.get()], recipient=to, subject=sub, body=msg,
                          sender=self.config.callsign, date=stamp(), state="" if draft else "Queued",
                          parent_bid=(parent_bid or "").strip().upper())
            if thread_id:
                fields["thread_id"] = thread_id
            if edit_id is None:
                message_id = self.store.add(**fields)
            else:
                self.store.update(edit_id, **fields)
                message_id = edit_id
            self.store.set_attachments(message_id, files)
            win.destroy()
            if send_now:
                self.send_immediately(message_id)
                return
            self.folder_var.set(folder)
            self.change_folder()
            self.status.set("Draft saved" if draft else "Message queued")
        def queue_7plus():
            if len(files) != 1:
                messagebox.showerror("Queue as 7+ parts", "Attach exactly one file to split and queue as 7PLUS messages.", parent=win)
                return
            to = dest.get().strip()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:@._/#-]{0,79}", to):
                messagebox.showerror("Queue as 7+ parts", "Enter one BBS destination (e.g. PIC@WW or G0ABC).", parent=win)
                return
            fname, fdata = files[0]
            try:
                parts = encode_7plus(fname, fdata)
            except ValueError as exc:
                messagebox.showerror("Queue as 7+ parts", str(exc), parent=win)
                return
            if not self.confirm_action("Queue as 7+ parts", f"Split {fname} ({len(fdata):,} bytes) into {len(parts)} queued {types[typ.get()]} message(s) to {to}?", parent=win):
                return
            for subj, part_body in parts:
                self.store.add(folder="Outbox", kind=types[typ.get()], recipient=to, subject=subj,
                               body=part_body, sender=self.config.callsign, date=stamp(), state="Queued",
                               parent_bid=(parent_bid or "").strip().upper(), thread_id=thread_id)
            win.destroy()
            self.folder_var.set("Outbox")
            self.change_folder()
            self.status.set(f"Queued {len(parts)} 7+ part(s) for {fname}")

        ttk.Button(actions, text="Save draft", command=lambda: save(True)).grid(row=0, column=0, sticky="w")
        ttk.Button(actions, text="Queue as 7+ parts…", command=queue_7plus).grid(row=0, column=1, sticky="e", padx=(0, 8))
        ttk.Button(actions, text="Queue message", command=save).grid(row=0, column=2, padx=(0, 8))
        if self.config.show_send_now:
            ttk.Button(actions, text="Send now", command=lambda: save(send_now=True)).grid(row=0, column=3)
        bind_cancel(win)
        (content if recipient else recipient_entry).focus_set()

    def reply(self):
        r = self.selected()
        if r:
            subject = r["subject"] if r["subject"].lower().startswith("re:") else "Re: " + r["subject"]
            self.compose(
                r["sender"],
                subject[:60],
                "\n\n" + "\n".join("> " + l for l in _body_for_display(r, use_cp437=getattr(self, "use_cp437_font", True)).splitlines()),
                parent_bid=(r["bid"] or "").strip().upper(),
                thread_id=_row_field(r, "thread_id"),
            )

    def forward(self):
        r = self.selected()
        if r:
            self.compose("", ("Fwd: " + r["subject"])[:60],
                         f"From: {r['sender']}\nTo: {r['recipient']}\nSubject: {r['subject']}\n\n{r['body']}",
                         files=[(f["name"], f["data"]) for f in self.store.attachments(r["id"])],
                         thread_id=_row_field(r, "thread_id"))

    def edit(self):
        r = self.selected()
        if r and r["folder"] in ("Drafts", "Outbox"):
            if r["state"] == "Sending" or self.busy:
                return
            if r["state"] == "Unconfirmed" and not self.confirm_action("Check BBS first", "This message may already have been sent. Have you checked the BBS?"):
                return
            self.compose(r["recipient"], r["subject"], _body_for_display(r, use_cp437=getattr(self, "use_cp437_font", True)), r["kind"], r["id"],
                         parent_bid=_row_field(r, "parent_bid"), thread_id=_row_field(r, "thread_id"))

    def trash(self):
        r = self.selected()
        if r and not self.busy:
            self.store.trash(r["id"])
            self.refresh()

    def restore(self):
        r = self.selected()
        if r and not self.busy:
            self.store.restore(r["id"])
            self.refresh()

    def purge_all_mail(self):
        if self.busy:
            self.status.set("Please wait for the current session to finish.")
            return
        total_mail = self.store.db.execute("SELECT count(*) FROM mail").fetchone()[0]
        if not messagebox.askyesno(
            "Purge All Mail",
            f"Permanently delete ALL {total_mail} local message(s), attachments, and mail summaries?\n\n"
            "Settings, contacts, templates, and profiles will be preserved.\n"
            "Messages on the BBS are not affected.",
            parent=self.root,
        ):
            return
        backup_choice = messagebox.askyesnocancel(
            "Back up before purging?",
            "Save a database backup before purging all mail?",
            parent=self.root,
        )
        if backup_choice is None:
            return
        if backup_choice:
            path = filedialog.asksaveasfilename(
                parent=self.root,
                defaultextension=".sqlite3",
                initialfile="packet-post-before-purge.sqlite3",
            )
            if not path:
                return
            try:
                self.store.backup(path)
            except (OSError, ValueError, sqlite3.Error) as exc:
                messagebox.showerror("Backup database", str(exc), parent=self.root)
                return
        include_seen = messagebox.askyesno(
            "Clear POP3 seen tracking?",
            "Also clear POP3 seen-message tracking so previously fetched messages can be downloaded again?",
            parent=self.root,
        )
        try:
            counts = self.store.purge_all_mail(include_seen=include_seen)
        except sqlite3.Error as exc:
            consolelog.record(f"Purge all mail failed: {exc}")
            self.status.set(f"Purge failed: {exc}")
            messagebox.showerror("Purge All Mail", str(exc), parent=self.root)
            return
        self.current = None
        self.refresh()
        if hasattr(self, "folder_buttons") and "Inbox" in self.folder_buttons:
            self.folder_buttons["Inbox"].configure(text="Inbox")
        if hasattr(self, "outbox_status"):
            self.outbox_status.set("Outbox: 0")
        summary = (
            f"Deleted {counts['mail']} message(s), {counts['attachments']} attachment(s), "
            f"{counts['mail_reports']} report(s)"
            + (f", {counts['pop_seen']} POP3 seen record(s)" if include_seen else "")
        )
        consolelog.record(f"Purge all mail: {summary}")
        self.store.log("Purge all mail", summary)
        self.status.set(summary)

    def delete_remote(self):
        r = self.selected()
        if self.busy or not r or r["folder"] != "Inbox" or r["number"] is None:
            return
        cfg = Config(**asdict(self.config))
        node = node_id(cfg)
        if r["node"] != node:
            messagebox.showerror("Delete on BBS", "Select the connection that received this message first.")
            return
        if not self.confirm_action("Delete on BBS", f"Kill BBS message #{r['number']}? The local copy will go to Trash."):
            return
        id, number, bid = r["id"], r["number"], r["bid"]
        def work():
            with self.connection.use(cfg) as s:
                # Message numbers can be reused after a BBS database reset.
                current = s.read(number)
                if current["bid"] != bid:
                    raise BpqError("BBS message identity changed; deletion stopped")
                s.kill(number)
        def done(result, error):
            if error:
                messagebox.showerror("Delete on BBS", error)
                self.status.set("Deletion not confirmed")
            else:
                self.store.trash(id)
                self.refresh()
                self.status.set("BBS message killed")
        self.run(work, done)

    def send_receive(self):
        if self.busy:
            return
        if any(r["state"] == "Queued" for r in self.store.list("Outbox")):
            self.send_queued(receive_after=True)
        else:
            if any(r["state"] == "Unconfirmed" for r in self.store.list("Outbox")):
                self.status.set("Unconfirmed messages need checking and requeuing.")
            self.sync()

    def begin_mail_report(self, rows=()):
        if getattr(self, "mail_report", None) is None:
            self.mail_report = MailReport()
        self.mail_report.outgoing.update(row["id"] for row in rows)

    def finish_mail_report(self, error=None):
        report = getattr(self, "mail_report", None)
        if report is None:
            return
        if error:
            report.errors.append(str(error))
        self.store.save_mail_report(report.to_dict())
        self.store.log("Mail summary", report.summary(self.store.get))
        self.mail_report = None

    def show_mail_summary(self):
        saved = self.store.latest_mail_report()
        if saved:
            date, details = saved
            self.text_window("Last mail summary", f"{date}\n\n{MailReport.from_dict(details).summary(self.store.get)}", printable=False)
            return
        entry = next((r for r in self.store.history() if r["operation"] == "Mail summary"), None)
        self.text_window("Last mail summary", f"{entry['date']}\n\n{entry['result']}" if entry else "No mail operations recorded yet.", printable=False)

    def send_immediately(self, message_id):
        """Send only the selected composed message, retaining a recoverable local copy."""
        if self.busy:
            return
        row = self.store.get(message_id)
        if not row or row["folder"] != "Outbox" or row["state"] != "Queued":
            return
        self.pending = [dict(row)]
        self.begin_mail_report([row])
        self.receive_after = self.shutdown_after = self.background = False
        self.sent_count = 0
        self.b2f_confirmed = False
        self.send_next(Config(**asdict(self.config)))

    def send_queued(self, receive_after=False, skip_confirmation=False, shutdown_after=False):
        if self.busy:
            return
        if not self.config.callsign:
            self.settings()
            return
        rows = [r for r in self.store.list("Outbox") if r["state"] == "Queued"]
        if not rows:
            self.status.set("No queued messages. Check any unconfirmed messages before requeuing.")
            return
        if not skip_confirmation and not self.confirm_action("Send messages", f"Transmit {len(rows)} queued message(s) to the BBS?"):
            return
        # Send one at a time so each result is recorded before the next attempt.
        self.begin_mail_report(rows)
        self.pending = [dict(r) for r in reversed(rows)]
        self.receive_after = receive_after
        self.shutdown_after = shutdown_after
        self.sent_count = 0
        self.b2f_confirmed = False
        self.send_next(Config(**asdict(self.config)))

    def import_b2f_messages(self, node, messages):
        received = 0
        for m in messages:
            files = m.get("files") or []
            mid_val = m.get("mid") or ""
            sender = m.get("sender") or ""
            recipient = m.get("recipient") or ""
            subject = m.get("subject") or ""
            body = m.get("body") or ""
            date = m.get("date") or ""
            kind = m.get("kind") or "P"
            existing = self.store.find_b2f_bid(node, mid_val) if mid_val else None
            if not existing:
                candidates = [
                    r for folder in ("Inbox", "Archive", "Trash") for r in self.store.list(folder)
                    if r["node"].casefold() == node.casefold()
                    and r["subject"] == subject
                    and r["sender"].casefold() == sender.casefold()
                ]
                existing = candidates[0] if candidates else None
            if existing:
                patch = {"b2f_complete": 1}
                if body:
                    patch["body"] = body
                self.store.update(existing["id"], **patch)
                if files:
                    self.store.set_attachments(existing["id"], files)
                consolelog.record(f"B2F import: linked {len(files)} file(s) to existing #{existing['id']} ({mid_val})")
                continue
            mid = self.store.add(
                folder="Inbox", node=node, bid=mid_val, kind=kind,
                sender=sender, recipient=recipient, subject=subject,
                body=body, date=date, unread=1,
            )
            if files:
                self.store.set_attachments(mid, files)
            self.store.update(mid, b2f_complete=1)
            raw_bytes = m.get("raw_bytes")
            if raw_bytes is None and isinstance(body, str):
                raw_bytes = body.encode("latin-1", errors="replace")
            if hasattr(self.store, "set_raw_body"):
                self.store.set_raw_body(mid, raw_bytes)
            _maybe_ingest_wp_bulletin(
                self.store,
                getattr(self, "config", None),
                {"id": mid, "to": recipient, "recipient": recipient, "body": body, "raw_bytes": raw_bytes},
                raw_bytes,
            )
            consolelog.record(f"B2F import: added #{mid} with {len(files)} file(s) ({mid_val})")
            received += 1
        return received

    def import_b2f_journal(self):
        path = filedialog.askopenfilename(parent=self.root, title="Import B2F diagnostic journal",
                                          filetypes=(("JSON journals", "*.json"), ("All files", "*")))
        if not path:
            return
        try:
            journal = b2f.read_journal(path)
            messages = journal["inbound"]
            if not isinstance(messages, list) or not all(
                isinstance(m, dict) and all(isinstance(m.get(k), str) for k in
                    ("mid", "kind", "sender", "recipient", "subject", "body", "date"))
                and m["mid"] and isinstance(m.get("files"), list) for m in messages
            ):
                raise ValueError("Invalid B2F journal messages")
            if not messages:
                raise ValueError("This journal contains no received messages")
            node = node_id(self.config)
            if not messagebox.askyesno("Import B2F journal", f"Import {len(messages)} received message(s) into the current BBS profile? Existing matching messages will be updated.", parent=self.root):
                return
            self.import_b2f_messages(node, messages)
            self.refresh()
            self.status.set(f"Imported {len(messages)} B2F message(s) from journal")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror("Import B2F journal", str(exc), parent=self.root)

    def recover_b2f(self):
        root = self.store.path.parent / "b2f-recovery"
        for directory, meta, journal in b2f.recovery_entries(root):
            try:
                pending = []
                problems = []
                for item in meta["outgoing"]:
                    row = self.store.get(item["id"])
                    status = journal["status"].get(item["mid"])
                    if not row or row["bid"] != item["mid"] or status not in ("sent", "not_sent", "deferred"):
                        problems.append(f"Cannot reconcile {item['mid']}")
                        continue
                    if row["state"] in ("Sending", "Unconfirmed"):
                        pending.append((row["id"], status))
                    elif not ((status == "sent" and row["folder"] == "Sent") or
                              (status != "sent" and row["folder"] == "Outbox" and row["state"] == "Queued")):
                        problems.append(f"Unexpected state for {item['mid']}")
                self.import_b2f_messages(meta["node"], journal["inbound"])
                for mail_id, status in pending:
                    if status == "sent":
                        self.store.update(mail_id, folder="Sent", state="Sent", date=stamp())
                    else:
                        self.store.update(mail_id, state="Queued")
                if problems:
                    b2f.quarantine_recovery(directory, "\n".join(problems))
                else:
                    b2f.remove_recovery(directory)
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
                b2f.quarantine_recovery(directory, str(exc))

    def b2f_settings(self):
        win = tk.Toplevel(self.root)
        win.title("B2F and attachment settings")
        win.transient(self.root)
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        values = {}
        for row, (key, label) in enumerate((("b2f_target", "Remote BBS callsign"),
                                            ("b2f_port", "FBB port"),
                                            ("b2f_locator", "Maidenhead locator (optional)"),
                                            ("b2f_helper", "Helper path (optional)"))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=4)
            values[key] = tk.StringVar(value=getattr(self.config, key))
            ttk.Entry(frame, textvariable=values[key], width=35).grid(row=row, column=1, sticky="ew", padx=8)
        transport = tk.StringVar(value=self.config.attachment_transport)
        auto_receive = tk.BooleanVar(value=self.config.b2f_auto_receive)
        ttk.Label(frame, text="Send attachments using").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Combobox(frame, textvariable=transport, values=("b2f", "smtp"), state="readonly").grid(row=4, column=1, sticky="ew", padx=8)
        ttk.Label(frame, text="B2F uses a separate raw FBB connection to the same host. Build the helper with b2f-helper/build.sh.",
                  wraplength=460).grid(row=5, columnspan=2, sticky="w", pady=8)
        ttk.Checkbutton(frame, text="Receive complete messages via B2F during mail checks",
                        variable=auto_receive).grid(row=6, columnspan=2, sticky="w")
        ttk.Label(frame, text="B2F may mark messages forwarded or remove personal mail from the BBS.",
                  wraplength=460).grid(row=7, columnspan=2, sticky="w", pady=4)
        def save():
            target = values["b2f_target"].get().strip().upper()
            if target and not re.fullmatch(r"[A-Z0-9-]{1,16}", target):
                messagebox.showerror("B2F settings", "Enter a BBS callsign.", parent=win)
                return
            try:
                port = int(values["b2f_port"].get())
                if not 1 <= port <= 65535:
                    raise ValueError
            except ValueError:
                messagebox.showerror("B2F settings", "Enter an FBB port between 1 and 65535.", parent=win)
                return
            if target and port == self.config.port:
                messagebox.showerror("B2F settings", "The terminal and raw FBB ports must be different.", parent=win)
                return
            for key, value in values.items():
                setattr(self.config, key, value.get().strip())
            self.config.b2f_port = port
            self.config.b2f_target = target
            self.config.attachment_transport = transport.get()
            self.config.b2f_auto_receive = auto_receive.get()
            self.config.b2f_receive_decided = True
            self.store.save_settings(asdict(self.config))
            win.destroy()
        buttons = ttk.Frame(frame)
        buttons.grid(row=8, columnspan=2, sticky="e")
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        ttk.Button(buttons, text="Save", command=save).pack(side="left")
        bind_cancel(win)

    def b2f_exchange(self):
        if self.busy:
            return
        rows = [dict(r) for r in self.store.list("Outbox") if r["state"] == "Queued"]
        self.b2f_confirmed = False
        self.start_b2f(rows)

    def start_b2f(self, rows, after=None, automatic=False):
        if self.busy:
            return
        cfg = Config(**asdict(self.config))
        if not cfg.callsign or not cfg.b2f_target or not b2f.helper_path(cfg):
            messagebox.showinfo("B2F exchange", "Configure the BBS callsign and build the helper under Settings → B2F and attachment settings.")
            self.finish_mail_report("B2F is not configured")
            return
        if not automatic and not getattr(self, "b2f_confirmed", False):
            if not messagebox.askyesno("B2F exchange", f"Exchange {len(rows)} queued message(s) with {cfg.b2f_target}?\n\n"
                    "This also receives available B2F mail. LinBPQ may mark messages forwarded or remove personal messages from its mailbox.", parent=self.root):
                self.status.set("B2F exchange cancelled")
                self.finish_mail_report("B2F exchange cancelled")
                return
            self.b2f_confirmed = True
        self.begin_mail_report(rows)
        self._ensure_live_state()
        node = node_id(cfg)
        seen = self.store.known_bids(node)
        outgoing = []
        row_by_mid = {}
        for row in rows:
            mid = row["bid"] or "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(12))
            self.store.update(row["id"], state="Sending", bid=mid, node=node)
            item = dict(mid=mid, sender=row["sender"] or cfg.callsign, recipient=row["recipient"],
                        subject=row["subject"], body=row["body"], kind=row["kind"],
                        files=[(f["name"], f["data"]) for f in self.store.attachments(row["id"])])
            outgoing.append(item)
            row_by_mid[mid] = row
        recovery_root = self.store.path.parent / "b2f-recovery"
        metadata = {"node": node, "outgoing": [{"id": r["id"], "mid": m["mid"]} for r, m in zip(rows, outgoing)]}
        started = False
        committed_inbound = set()
        committed_status = {}
        b2f_counts = {"received": 0, "sent": 0}

        def mark_started():
            nonlocal started
            started = True

        def commit_b2f_inbound(message):
            mid = message.get("mid", "")
            if not mid or mid in committed_inbound:
                return
            committed_inbound.add(mid)
            added = self.import_b2f_messages(node, [message])
            b2f_counts["received"] += added
            existing = self.store.find_b2f_bid(node, mid)
            if existing:
                self._queue_tree_upsert(existing["id"], existing["folder"])
            self.status.set(f"B2F exchanging… (sent: {b2f_counts['sent']}/{len(rows)}, received: {b2f_counts['received']})")

        def commit_b2f_status(mid, state):
            row = row_by_mid.get(mid)
            if not row or committed_status.get(mid) == state:
                return
            committed_status[mid] = state
            if state == "sent":
                self.store.update(row["id"], folder="Sent", state="Sent", date=stamp())
                self.sent_count = getattr(self, "sent_count", 0) + 1
                b2f_counts["sent"] += 1
                self._queue_tree_upsert(row["id"], "Sent")
            else:
                if state == "deferred":
                    self.mail_report.deferred.add(row["id"])
                target_state = "Queued" if state in ("not_sent", "deferred") else "Unconfirmed"
                self.store.update(row["id"], state=target_state)
                self._queue_tree_upsert(row["id"], row["folder"])
            self.status.set(f"B2F exchanging… (sent: {b2f_counts['sent']}/{len(rows)}, received: {b2f_counts['received']})")

        def on_b2f_event(event_type, payload):
            if event_type == "b2f_inbound":
                commit_b2f_inbound(payload)
            elif event_type == "b2f_status":
                mid, state = payload
                commit_b2f_status(mid, state)

        self._live_event_handler = on_b2f_event

        def work():
            return b2f.exchange(
                cfg,
                outgoing,
                seen,
                mark_started,
                recovery_root,
                metadata,
                on_inbound=lambda m: self._emit_sync_event("b2f_inbound", m),
                on_status=lambda mid, st: self._emit_sync_event("b2f_status", (mid, st)),
            )

        def done(result, error):
            result = result or {"status": {}, "inbound": []}
            statuses = result.get("status", {})
            all_sent = True
            received = 0
            try:
                self._drain_sync_events()
                for row, item in zip(rows, outgoing):
                    state = statuses.get(item["mid"], "unknown" if started else "not_sent")
                    if state != "sent":
                        all_sent = False
                    commit_b2f_status(item["mid"], state)
                for m in result.get("inbound", []):
                    commit_b2f_inbound(m)
                received = b2f_counts["received"]
                self.mail_report.b2f_received += len(result.get("inbound", []))
                if result.get("recovery"):
                    if any(statuses.get(item["mid"]) not in ("sent", "not_sent", "deferred") for item in outgoing):
                        b2f.quarantine_recovery(result["recovery"], "Outgoing delivery remains unconfirmed")
                    else:
                        b2f.remove_recovery(result["recovery"])
            finally:
                self._live_event_handler = None
                self._reconcile_view()
            self.b2f_confirmed = False
            problem = error or result.get("error", "")
            if problem or not all_sent:
                self.finish_mail_report(problem or "Some messages were deferred or not confirmed")
                self.status.set("B2F exchange incomplete; check Outbox")
                if automatic:
                    self.status.set(f"Automatic B2F receive failed · {problem or 'Exchange incomplete'}")
                    self.store.log("Automatic B2F receive", problem or "Exchange incomplete")
                else:
                    messagebox.showwarning("B2F exchange", (problem or "Some messages were deferred or rejected.") +
                                           "\nCheck unconfirmed messages on the BBS before retrying.", parent=self.root)
                return
            if automatic:
                self.status.set(f"{getattr(self, 'sync_summary', 'Mail check complete')} · B2F received {received}")
            else:
                self.status.set(f"B2F exchange complete · Received {received}")
            self.notify_new(received)
            if after:
                after()
            else:
                self.finish_mail_report()
        self.run(work, done, "B2F exchange")

    def send_next(self, cfg):
        if not self.pending:
            self.refresh()
            self.status.set("Send complete")
            if self.shutdown_after:
                self.finish_mail_report()
                self.close(force=True)
                return
            if self.receive_after:
                self.sync(sent_count=self.sent_count)
            else:
                self.finish_mail_report()
            return
        r = self.pending.pop(0)
        files = [(f["name"], f["data"]) for f in self.store.attachments(r["id"])]
        if files and cfg.attachment_transport == "b2f":
            if self.background:
                self.background = False
                self.status.set("B2F attachments remain queued for a manual exchange")
                self.finish_mail_report("Attachment send left queued for manual B2F exchange")
                return
            self.start_b2f([r], after=lambda: self.send_next(cfg))
            return
        self.store.update(r["id"], state="Sending")
        attempted = False
        def mark_attempted():
            nonlocal attempted
            attempted = True
        def work():
            nonlocal attempted
            if files:
                attachment_mail.send_mail(cfg, r["kind"], r["recipient"], r["subject"], r["body"], files, mark_attempted)
                return None, ""
            with self.connection.use(cfg) as s:
                attempted = True
                return s.send(r["kind"], r["recipient"], r["subject"], r["body"])
        def done(result, error):
            if error:
                self.store.update(r["id"], state="Unconfirmed" if attempted else "Queued")
                self.finish_mail_report(error)
                self.refresh()
                background = self.background
                self.background = False
                if attempted:
                    self.status.set("Send stopped; check the BBS before retrying")
                    if not background:
                        messagebox.showwarning("Send unconfirmed", error + "\nCheck the BBS before retrying. Remaining messages stay queued.")
                else:
                    self.status.set("Connection failed; message remains queued")
                    if not background:
                        messagebox.showerror("Connection failed", error + "\nNo message was sent. The message remains queued.")
                return
            number, _ = result
            self.store.update(r["id"], folder="Sent", state="Sent", number=number, date=stamp())
            self.sent_count += 1
            self.status.set(f"Sending… (sent: {self.sent_count}, remaining: {len(self.pending)})")
            self._queue_tree_upsert(r["id"], "Sent")
            self.send_next(cfg)
        self.run(work, done, "Send")


def main():
    parser = argparse.ArgumentParser(description=f"{APP_NAME} — Linux packet mail client for LinBPQ")
    parser.add_argument("--database", help="Use a different local mail database")
    args = parser.parse_args()
    root = tk.Tk(className="PacketPost")
    store = Store(args.database)
    App(root, store)
    root.mainloop()


if __name__ == "__main__":
    main()
