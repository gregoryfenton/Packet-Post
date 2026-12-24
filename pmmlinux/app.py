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

from .bpq import BpqError, Config, Connection, validate_dialogue
from . import APP_NAME
from .branding import configure_identity
from . import consolelog
from . import attachment_mail
from .sevenplus import build_image_preview, encode_7plus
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
    return f"{cfg.host}:{cfg.port}/{(cfg.username or cfg.callsign).upper()}"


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
        self.config = Config(**settings)
        self.recover_b2f()
        self.connection = Connection()
        consolelog.configure()
        consolelog.record("Packet Post started")
        self.results = queue.Queue()
        self.busy = False
        self.closing = False
        self.folder = "Inbox"
        self.current = None
        root.title(f"{APP_NAME} — Packet Mail")
        configure_identity(root)
        root.geometry("980x660")
        root.minsize(700, 450)
        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        for label, action in [("New", self.compose), ("Reply", self.reply), ("Forward", self.forward),
                              ("Send / Receive", self.send_receive), ("Send queued", self.send_queued),
                              ("Settings", self.settings)]:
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
        self.tree = ttk.Treeview(top, columns=("from", "to", "subject", "files", "date", "state"), show="headings", selectmode="browse")
        for col, label, width in [("from","From",95),("to","To",95),("subject","Subject",270),("files","Files",55),("date","Date",135),("state","State",95)]:
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=55)
        scroll = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        bold = tkfont.nametofont("TkDefaultFont").copy()
        bold.configure(weight="bold")
        self.unread_font = bold
        self.tree.tag_configure("unread", font=bold)
        self.tree.heading("#0", text="Thread")
        self.tree.column("#0", width=170)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.show)
        self.tree.bind("<Double-1>", lambda _: self.edit() if self.folder in ("Drafts", "Outbox") else None)
        bottom = ttk.Frame(right, padding=6)
        right.add(bottom, weight=1)
        self.heading = ttk.Label(bottom, text="Select a message", wraplength=760)
        self.heading.pack(anchor="w", pady=5)
        self.attachment_button = ttk.Button(bottom, text="Attachments…", command=self.show_attachments, state="disabled")
        self.attachment_button.pack(anchor="w", pady=(0, 4))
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
        self.root.after(1000, self.update_indicators)

    def change_folder(self):
        self.folder = self.folder_var.get()
        self.current = None
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.current = None
        self.heading.configure(text="Select a message")
        self.set_body("")
        kind = {"Private": "P", "Bulletin": "B", "Traffic": "T"}.get(self.kind_filter.get(), "")
        rows = self.store.search(self.folder, self.search_var.get(), kind,
                                 self.unread_filter.get(), self.flag_filter.get())
        attachments = self.store.attachment_ids()
        self.tree.configure(show="tree headings" if self.config.thread_view else "headings")
        groups = {}
        if self.config.thread_view:
            for r in rows:
                groups.setdefault(thread_subject(r["subject"]), []).append(r)
        parents = {}
        for r in rows:
            parent = ""
            if self.config.thread_view:
                key = thread_subject(r["subject"])
                if key not in parents:
                    parent = f"thread:{len(parents)}"
                    parents[key] = parent
                    self.tree.insert("", "end", iid=parent, text=f"{key or '(no subject)'} ({len(groups[key])})", open=True)
                parent = parents[key]
            state = r["state"] or ("Unread" if r["unread"] else "")
            if r["flagged"]:
                state = "⚑ " + state
            if r["priority"]:
                state = ("Urgent " if r["priority"] == 2 else "High ") + state
            self.tree.insert(parent, "end", iid=str(r["id"]), tags=("unread",) if r["unread"] else (),
                             values=(r["sender"], r["recipient"], r["subject"], "Yes" if r["id"] in attachments else "", r["date"], state))

    def set_body(self, text):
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
            self.set_body("")
            return
        self.current = int(selected[0])
        r = self.store.get(self.current)
        if not r:
            return
        self.heading.configure(text=f"{r['subject']}  |  {r['sender']} → {r['recipient']}  |  {r['date']}")
        files = self.store.attachments(r["id"])
        self.attachment_button.configure(text=f"Attachments ({len(files)})…", state="normal" if files else "disabled")
        self.set_body(r["body"])
        if r["unread"]:
            self.store.update(r["id"], unread=0)
            self.tree.item(str(r["id"]), tags=())
            self.tree.set(str(r["id"]), "state", r["state"])

    def selected(self):
        return self.store.get(self.current) if self.current is not None else None

    def show_attachments(self):
        if self.current is None:
            return
        files = self.store.attachments(self.current)
        win = tk.Toplevel(self.root)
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
            consolelog.record(f"{operation}: failed — {operation_error}" if operation_error else f"{operation}: completed")
            self.store.log(operation, operation_error or "Completed")
            self.status.set(f"{operation} failed" if operation_error else f"{operation} complete")
            original_done(result, error)
        self.status.set(f"{operation} in progress…" if self.connection.session else "Connecting to LinBPQ…")
        self.connection_status.set("B2F · connecting" if self.active_transport == "B2F" else
                                   "Connected · working" if self.connection.session else "Connecting / busy")
        def worker():
            try:
                self.results.put((done, work(), None))
            except Exception as exc:
                self.results.put((done, None, str(exc)))
        threading.Thread(target=worker, daemon=True).start()
        return True

    def confirm_action(self, title, text, parent=None):
        return not self.config.confirm_actions or messagebox.askyesno(title, text, parent=parent or self.root)

    def poll(self):
        try:
            while True:
                done, result, error = self.results.get_nowait()
                self.busy = False
                done(result, error)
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
                d = {k: v.get() for k, v in values.items()}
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
        cfg = Config(**asdict(self.config))
        node = node_id(cfg)
        known = {r["number"]: dict(r) for folder in ("Inbox", "Trash", "Archive") for r in self.store.list(folder)
                 if r["node"] == node and r["number"] is not None}
        seen = self.store.seen_pop(node) if cfg.attachment_pop_enabled else set()
        def work():
            items, errors, skipped = [], [], 0
            with self.connection.use(cfg) as s:
                for row in s.mine():
                    old = known.get(row["number"])
                    if old and old["subject"] == row["subject"] and old["sender"] == row["sender"] and old["date"].startswith(row["date"]):
                        skipped += 1
                        continue
                    try:
                        msg = s.read(row["number"])
                        if old and old["bid"] == msg["bid"]:
                            skipped += 1
                            continue
                        items.append((row["number"], msg))
                    except BpqError as exc:
                        errors.append(f"#{row['number']}: {exc}")
            pop_items = []
            if cfg.attachment_pop_enabled:
                try:
                    pop_items = attachment_mail.fetch_mail(cfg, seen)
                except Exception as exc:
                    errors.append(f"POP3 attachments: {exc}")
            return items, errors, skipped, pop_items
        def done(result, error):
            background = self.background
            self.background = False
            if error:
                self.status.set("Receive failed")
                self.finish_mail_report(error)
                if not background:
                    messagebox.showerror("Receive", error)
                return
            items, errors, skipped, pop_items = result
            self.mail_report.skipped += skipped
            self.mail_report.errors.extend(errors)
            self.sync_summary = f"Sent {sent_count} · Text received {len(items)} · Skipped {skipped}"
            for number, m in items:
                existing = self.store.find_bid(node, m["bid"]) if m["bid"] else None
                if existing:
                    if existing["number"] is None:
                        self.store.update(existing["id"], number=number)
                    continue
                self.store.add(folder="Inbox", node=node, number=number, bid=m["bid"],
                               kind=m["kind"], sender=m["sender"], recipient=m["to"],
                               subject=m["subject"], body=m["body"], date=m["date"], unread=1)
                self.mail_report.text_received += 1
            for uid, m in pop_items:
                if m["files"]:
                    self.mail_report.attachment_received += 1
                    existing = self.store.find_bid(node, uid)
                    mail_id = existing["id"] if existing else self.store.add(
                        folder="Inbox", node=node, bid=uid, kind="P", sender=m["sender"], recipient=m["recipient"],
                        subject=m["subject"], body=m["body"], date=m["date"], unread=1)
                    if existing:
                        self.store.update(mail_id, body=m["body"])
                    self.store.set_attachments(mail_id, m["files"])
                self.store.mark_pop(node, uid)
            self.refresh()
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

    def compose(self, recipient="", subject="", body="", kind="P", edit_id=None, files=None):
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
                          sender=self.config.callsign, date=stamp(), state="" if draft else "Queued")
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
                               body=part_body, sender=self.config.callsign, date=stamp(), state="Queued")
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
            self.compose(r["sender"], subject[:60], "\n\n" + "\n".join("> " + l for l in r["body"].splitlines()))

    def forward(self):
        r = self.selected()
        if r:
            self.compose("", ("Fwd: " + r["subject"])[:60],
                         f"From: {r['sender']}\nTo: {r['recipient']}\nSubject: {r['subject']}\n\n{r['body']}",
                         files=[(f["name"], f["data"]) for f in self.store.attachments(r["id"])])

    def edit(self):
        r = self.selected()
        if r and r["folder"] in ("Drafts", "Outbox"):
            if r["state"] == "Sending" or self.busy:
                return
            if r["state"] == "Unconfirmed" and not self.confirm_action("Check BBS first", "This message may already have been sent. Have you checked the BBS?"):
                return
            self.compose(r["recipient"], r["subject"], r["body"], r["kind"], r["id"])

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
            existing = self.store.find_b2f_bid(node, m["mid"])
            if existing:
                # A terminal download may contain only LinBPQ's attachment notice.
                self.store.update(existing["id"], body=m["body"], b2f_complete=1)
                if m["files"]:
                    self.store.set_attachments(existing["id"], m["files"])
                continue
            mid = self.store.add(folder="Inbox", node=node, bid=m["mid"], kind=m["kind"], sender=m["sender"],
                                 recipient=m["recipient"], subject=m["subject"], body=m["body"], date=m["date"], unread=1)
            self.store.set_attachments(mid, m["files"])
            self.store.update(mid, b2f_complete=1)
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
        node = node_id(cfg)
        seen = self.store.known_bids(node)
        outgoing = []
        for row in rows:
            mid = row["bid"] or "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(12))
            self.store.update(row["id"], state="Sending", bid=mid, node=node)
            outgoing.append(dict(mid=mid, sender=row["sender"] or cfg.callsign, recipient=row["recipient"],
                                 subject=row["subject"], body=row["body"], kind=row["kind"],
                                 files=[(f["name"], f["data"]) for f in self.store.attachments(row["id"])]))
        recovery_root = self.store.path.parent / "b2f-recovery"
        metadata = {"node": node, "outgoing": [{"id": r["id"], "mid": m["mid"]} for r, m in zip(rows, outgoing)]}
        started = False
        def mark_started():
            nonlocal started
            started = True
        def work():
            return b2f.exchange(cfg, outgoing, seen, mark_started, recovery_root, metadata)
        def done(result, error):
            result = result or {"status": {}, "inbound": []}
            statuses = result.get("status", {})
            all_sent = True
            for row, item in zip(rows, outgoing):
                state = statuses.get(item["mid"], "unknown" if started else "not_sent")
                if state == "sent":
                    self.store.update(row["id"], folder="Sent", state="Sent", date=stamp())
                    self.sent_count = getattr(self, "sent_count", 0) + 1
                else:
                    all_sent = False
                    if state == "deferred":
                        self.mail_report.deferred.add(row["id"])
                    self.store.update(row["id"], state="Queued" if state in ("not_sent", "deferred") else "Unconfirmed")
            received = self.import_b2f_messages(node, result.get("inbound", []))
            self.mail_report.b2f_received += len(result.get("inbound", []))
            if result.get("recovery"):
                if any(statuses.get(item["mid"]) not in ("sent", "not_sent", "deferred") for item in outgoing):
                    b2f.quarantine_recovery(result["recovery"], "Outgoing delivery remains unconfirmed")
                else:
                    b2f.remove_recovery(result["recovery"])
            self.refresh()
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
        if self.store.attachments(r["id"]) and cfg.attachment_transport == "b2f":
            if self.background:
                self.background = False
                self.status.set("B2F attachments remain queued for a manual exchange")
                self.finish_mail_report("Attachment send left queued for manual B2F exchange")
                return
            self.start_b2f([r], after=lambda: self.send_next(cfg))
            return
        self.store.update(r["id"], state="Sending")
        files = [(f["name"], f["data"]) for f in self.store.attachments(r["id"])]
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
