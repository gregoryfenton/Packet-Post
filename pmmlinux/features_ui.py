"""Daily-use tools for the desktop client."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import math
import platform
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .bpq import Config, parse_list
from . import APP_NAME, MAINTAINER, __version__, consolelog
from .features import (export_mail, format_ics213, format_ics309, format_nts, import_mail,
                       nts_check, print_text, thread_subject)
from .whitepages import (DEFAULT_WP_COMMANDS, DEFAULT_WP_PATTERN, WP_COMMAND_FIELDS,
                         parse_white_pages, validate_wp_settings, wp_command)
from .sevenplus import build_image_preview, decode_7plus, find_group_for_row, group_bulletins

class FieldsDialog(simpledialog.Dialog):
    def __init__(self, parent, title, fields, initial=None, check_field=None):
        self.fields = fields
        self.initial = initial or {}
        self.check_field = check_field
        self.inputs = {}
        self.result = None
        super().__init__(parent, title)

    def body(self, master):
        first = None
        for row, (name, multiline) in enumerate(self.fields):
            ttk.Label(master, text=name).grid(row=row, column=0, sticky="nw", padx=5, pady=3)
            if multiline:
                entry = tk.Text(master, width=54, height=5, wrap="word")
                entry.insert("1.0", self.initial.get(name, ""))
            else:
                entry = ttk.Entry(master, width=52)
                entry.insert(0, self.initial.get(name, ""))
            entry.grid(row=row, column=1, sticky="ew", padx=5, pady=3)
            self.inputs[name] = entry
            first = first or entry
        if self.check_field:
            self.arl = tk.BooleanVar(value=False)
            self.check_label = ttk.Label(master)
            self.check_label.grid(row=len(self.fields), column=1, sticky="w")
            ttk.Checkbutton(master, text="ARL numbered text", variable=self.arl,
                            command=self.update_check).grid(row=len(self.fields)+1, column=1, sticky="w")
            self.inputs[self.check_field].bind("<KeyRelease>", self.update_check)
            self.update_check()
        return first

    def update_check(self, _=None):
        text = self.inputs[self.check_field].get("1.0", "end-1c")
        self.check_label.configure(text="Text check: " + nts_check(text, self.arl.get()))

    def apply(self):
        self.result = {name: (entry.get("1.0", "end-1c") if isinstance(entry, tk.Text) else entry.get()).strip()
                       for name, entry in self.inputs.items()}
        if self.check_field:
            self.result["ARL"] = self.arl.get()


class FeatureMixin:
    def setup_features(self, panes):
        self.search_var = tk.StringVar()
        self.kind_filter = tk.StringVar(value="All types")
        self.unread_filter = tk.BooleanVar(value=False)
        self.flag_filter = tk.BooleanVar(value=False)
        filters = ttk.Frame(self.root, padding=(8, 2))
        filters.pack(fill="x", before=panes)
        ttk.Label(filters, text="Search").pack(side="left")
        ttk.Entry(filters, textvariable=self.search_var, width=25).pack(side="left", padx=5)
        ttk.Combobox(filters, textvariable=self.kind_filter, state="readonly", width=12,
                     values=("All types", "Private", "Bulletin", "Traffic")).pack(side="left", padx=4)
        ttk.Checkbutton(filters, text="Unread", variable=self.unread_filter, command=self.refresh).pack(side="left")
        ttk.Checkbutton(filters, text="Flagged", variable=self.flag_filter, command=self.refresh).pack(side="left")
        ttk.Button(filters, text="Clear", command=self.clear_filters).pack(side="left", padx=5)
        self.search_var.trace_add("write", lambda *_: self.refresh())
        self.kind_filter.trace_add("write", lambda *_: self.refresh())
        menu = tk.Menu(self.root)
        mail = tk.Menu(menu, tearoff=False)
        for label, fn in [("Address book", self.address_book), ("Message templates", self.template_manager),
                          ("Mark read / unread", self.toggle_read),
                          ("Flag selected", self.flag_selected), ("Set priority", self.priority_menu),
                          ("Resolve unconfirmed send", self.resolve_send), ("Print selected", self.print_selected),
                          ("Last mail summary…", self.show_mail_summary),
                          ("Import mail", self.import_dialog), ("Export folder", self.export_dialog),
                          ("Back up database…", self.backup_database), ("Restore database…", self.restore_database),
                          ("Local housekeeping", self.local_housekeeping)]:
            mail.add_command(label=label, command=fn)
        mail.add_separator()
        mail.add_command(label="Purge All Mail…", command=self.purge_all_mail)
        self._mail_menu = mail
        self._purge_menu_index = mail.index("end")
        menu.add_cascade(label="Mail", menu=mail)
        bbs = tk.Menu(menu, tearoff=False)
        for label, fn in [("Bulletin browser", self.bulletins), ("Look up message", self.lookup_message),
                          ("BBS information", self.bbs_info), ("Run BBS housekeeping", self.bbs_housekeeping),
                          ("B2F exchange…", self.b2f_exchange),
                          ("Import B2F journal…", self.import_b2f_journal),
                          ("Session history", self.session_history)]:
            bbs.add_command(label=label, command=fn)
        menu.add_cascade(label="BBS", menu=bbs)
        view = tk.Menu(menu, tearoff=False)
        view.add_command(label="Console log", command=self.console_viewer)
        menu.add_cascade(label="View", menu=view)
        forms = tk.Menu(menu, tearoff=False)
        forms.add_command(label="ICS 309 communications log", command=self.ics309)
        menu.add_cascade(label="Forms", menu=forms)
        prefs = tk.Menu(menu, tearoff=False)
        prefs.add_command(label="Connection settings", command=self.settings)
        prefs.add_command(label="Setup wizard", command=self.first_run_setup)
        prefs.add_command(label="Daily-use preferences", command=self.daily_preferences)
        prefs.add_command(label="B2F and attachment settings", command=self.b2f_settings)
        prefs.add_command(label="BBS profiles", command=self.profiles)
        prefs.add_command(label="White Pages settings", command=self.white_pages_settings)
        prefs.add_command(label="Operator details", command=self.operator_details)
        menu.add_cascade(label="Settings", menu=prefs)
        help_menu = tk.Menu(menu, tearoff=False)
        help_menu.add_command(label="User guide", command=self.user_guide, accelerator="F1")
        help_menu.add_command(label="Test mail connections…", command=self.test_mail_connections)
        help_menu.add_command(label="Export diagnostic report…", command=self.export_diagnostics)
        help_menu.add_command(label=f"About {APP_NAME}", command=self.about)
        menu.add_cascade(label="Help", menu=help_menu)
        self.root.bind_all("<F1>", lambda _: self.user_guide())
        self.root.configure(menu=menu)
        self.next_poll = time.monotonic() + self.config.poll_minutes * 60
        self.background = False
        self.root.after(1000, self.auto_tick)
        self.root.after(500, self.startup_check)

    def startup_check(self):
        if self.closing or self.busy or not self.config.check_at_startup or not self.config.callsign:
            return
        self.background = True
        self.next_poll = time.monotonic() + self.config.poll_minutes * 60
        self.sync()

    def clear_filters(self):
        self.search_var.set("")
        self.kind_filter.set("All types")
        self.unread_filter.set(False)
        self.flag_filter.set(False)
        self.refresh()

    def operator_details(self):
        fields = [(label, False) for label in ("Callsign", "Name", "QTH", "Home BBS", "Locator")]
        initial = {"Callsign": self.config.operator_callsign or self.config.callsign,
                   "Name": self.config.operator_name, "QTH": self.config.operator_qth,
                   "Home BBS": self.config.operator_home_bbs, "Locator": self.config.operator_locator}
        result = FieldsDialog(self.root, "Operator details", fields, initial).result
        if result:
            for label, key in (("Callsign","operator_callsign"),("Name","operator_name"),("QTH","operator_qth"),
                               ("Home BBS","operator_home_bbs"),("Locator","operator_locator")):
                setattr(self.config, key, result[label])
            self.store.save_settings(asdict(self.config))
            self.status.set("Operator details saved")

    def about(self):
        win = tk.Toplevel(self.root)
        win.title(f"About {APP_NAME}")
        win.transient(self.root)
        win.bind("<Escape>", lambda _: win.destroy())
        frame = ttk.Frame(win, padding=18)
        frame.pack(fill="both", expand=True)
        if hasattr(self.root, "packet_post_icon"):
            win.about_icon = self.root.packet_post_icon.subsample(2)
            ttk.Label(frame, image=win.about_icon).pack(pady=(0, 8))
        ttk.Label(frame, text=APP_NAME, font=("TkDefaultFont", 20, "bold")).pack()
        ttk.Label(frame, text=f"Version {__version__} · Linux packet mail client").pack(pady=(2, 12))
        ttk.Label(frame, text=f"Maintainer  ·  {MAINTAINER}").pack(anchor="w", pady=(0, 8))
        details = [("Callsign", self.config.operator_callsign or self.config.callsign),
                   ("Name", self.config.operator_name), ("QTH", self.config.operator_qth),
                   ("Home BBS", self.config.operator_home_bbs), ("Locator", self.config.operator_locator)]
        for label, value in details:
            if value:
                ttk.Label(frame, text=f"{label}  ·  {value}").pack(anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(14, 0))
        def edit():
            win.destroy()
            self.operator_details()
        ttk.Button(buttons, text="Edit operator details", command=edit).pack(side="left")
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right", padx=5)

    def user_guide(self):
        self.text_window(f"{APP_NAME} user guide", """GETTING STARTED
Open Settings → Connection settings and enter your LinBPQ host, port and callsign.
Use Settings → Operator details to set the information shown in Help → About.

MAIL
New opens the composer. Save a draft or queue a message, then use Send / Receive.
Select a message to read it, reply, forward, flag or move it to Trash.
Search and filters above the list work within the selected folder.

ADDRESS BOOK
Open Mail → Address book to add contacts or import selected White Pages records.
The composer offers saved addresses in its To field.

TOOLS
The BBS menu provides message lookup, bulletins, information and session history.
Daily-use preferences control polling, notifications and subject grouping.
Forms can be inserted in the composer and printed from the local browser.

UNCONFIRMED SENDS
Check the BBS before resolving an unconfirmed message in the Outbox.
Press Escape to cancel a dialog. Press F1 to open this guide.""", printable=False)

    def auto_tick(self):
        if self.closing:
            return
        if self.config.auto_poll and self.config.callsign and time.monotonic() >= self.next_poll and not self.busy:
            self.next_poll = time.monotonic() + self.config.poll_minutes * 60
            self.background = True
            if self.config.auto_send and any(r["state"] == "Queued" for r in self.store.list("Outbox")):
                self.send_queued(receive_after=True, skip_confirmation=True)
            else:
                self.sync()
        self.root.after(1000, self.auto_tick)

    def next_check_text(self):
        if not self.config.auto_poll:
            return ""
        seconds = max(0, math.ceil(self.next_poll - time.monotonic()))
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        countdown = f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
        return f"Next check in {countdown}"

    def notify_new(self, count):
        if not count or not self.config.notifications:
            return
        if shutil.which("notify-send"):
            try:
                subprocess.Popen(["notify-send", APP_NAME, f"Received {count} new message(s)"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                pass
        self.root.bell()

    def daily_preferences(self):
        win = tk.Toplevel(self.root)
        win.title("Daily-use preferences")
        win.transient(self.root)
        win.bind("<Escape>", lambda _: win.destroy())
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        bools = {}
        for key, label in [("check_at_startup", "Check for mail at startup"),
                           ("disconnect_on_complete", "Disconnect after mail check completes"),
                           ("auto_poll", "Automatically check for mail"),
                           ("auto_send", "Send queued mail automatically during checks"),
                           ("show_send_now", "Show Send now in the composer"),
                           ("attachment_pop_enabled", "Retrieve attachments through BPQ POP3"),
                           ("notifications", "Notify when new mail arrives"),
                           ("thread_view", "Group messages by subject")]:
            bools[key] = tk.BooleanVar(value=getattr(self.config, key))
            ttk.Checkbutton(frame, text=label, variable=bools[key]).pack(anchor="w", pady=3)
        entries = {}
        for key, label in [("poll_minutes", "Check interval (minutes)"), ("archive_days", "Archive age (days)"),
                           ("attachment_smtp_port", "BPQ SMTP port"), ("attachment_pop_port", "BPQ POP3 port"),
                           ("attachment_limit_mb", "Attachment limit (MiB)"),
                           ("bulletin_command", "Bulletin list command"), ("info_command", "BBS information command")]:
            row = ttk.Frame(frame)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, width=29).pack(side="left")
            entries[key] = tk.StringVar(value=str(getattr(self.config, key)))
            ttk.Entry(row, textvariable=entries[key], width=16).pack(side="left")
        def save():
            try:
                values = {k: v.get() for k, v in entries.items()}
                for key in ("poll_minutes", "archive_days", "attachment_smtp_port", "attachment_pop_port", "attachment_limit_mb"):
                    values[key] = int(values[key])
                    maximum = 65535 if key.endswith("_port") else 36500 if key != "attachment_limit_mb" else 50
                    if not 1 <= values[key] <= maximum:
                        raise ValueError("Enter a positive interval")
                if any(not values[k].strip() or "\n" in values[k] or "\r" in values[k] for k in ("bulletin_command", "info_command")):
                    raise ValueError("Commands must be single lines")
                for k, v in {**values, **{k: v.get() for k, v in bools.items()}}.items():
                    setattr(self.config, k, v)
                self.store.save_settings(asdict(self.config))
                self.next_poll = time.monotonic() + self.config.poll_minutes * 60
                self.refresh()
                win.destroy()
            except ValueError as exc:
                messagebox.showerror("Preferences", str(exc), parent=win)
        ttk.Button(frame, text="Save", command=save).pack(anchor="e", pady=6)

    def text_window(self, title, text, printable=True):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("700x460")
        win.minsize(320, 180)
        win.bind("<Escape>", lambda _: win.destroy())
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)
        content = ttk.Frame(win)
        content.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        area = tk.Text(content, wrap="word")
        scroll = ttk.Scrollbar(content, orient="vertical", command=area.yview)
        area.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        area.pack(side="left", fill="both", expand=True)
        area.insert("1.0", text)
        area.configure(state="disabled")
        win.actions = ttk.Frame(win, padding=(8, 4, 8, 8))
        win.actions.grid(row=1, column=0, sticky="ew")
        if printable:
            ttk.Button(win.actions, text="Print…", command=lambda: print_text(title, text)).pack(side="right")
        return win

    def console_viewer(self):
        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} console log")
        win.geometry("820x480")
        win.minsize(420, 200)
        win.bind("<Escape>", lambda _: win.destroy())
        path = consolelog.log_path
        ttk.Label(win, text=str(path) if path else "Console log unavailable", padding=6).pack(anchor="w")
        controls = ttk.Frame(win, padding=6)
        controls.pack(side="bottom", fill="x")
        content = ttk.Frame(win)
        content.pack(fill="both", expand=True, padx=6, pady=4)
        area = tk.Text(content, wrap="none", state="disabled")
        scroll = ttk.Scrollbar(content, orient="vertical", command=area.yview)
        area.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        area.pack(fill="both", expand=True)
        follow = tk.BooleanVar(value=True)
        debug = tk.BooleanVar(value=self.config.debug)
        ttk.Checkbutton(controls, text="Follow log", variable=follow).pack(side="left")
        def set_debug():
            self.config.debug = debug.get()
            if self.connection.session:
                self.connection.session.term.debug = debug.get()
            self.store.save_settings(asdict(self.config))
        ttk.Checkbutton(controls, text="Record terminal debug output", variable=debug, command=set_debug).pack(side="left", padx=8)
        def open_editor():
            if not path or consolelog.log_error:
                messagebox.showerror("Console log", consolelog.log_error or "Log unavailable", parent=win)
                return
            opener = shutil.which("xdg-open")
            command = [opener, str(path)] if opener else None
            if not command and shutil.which("gio"):
                command = [shutil.which("gio"), "open", str(path)]
            if not command:
                messagebox.showerror("Console log", "No desktop file opener is available.", parent=win)
                return
            try:
                subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as exc:
                messagebox.showerror("Console log", str(exc), parent=win)
        ttk.Button(controls, text="Open in default editor", command=open_editor).pack(side="right", padx=4)
        ttk.Button(controls, text="Close", command=win.destroy).pack(side="right", padx=4)
        previous = ""
        def refresh_log():
            nonlocal previous
            if not win.winfo_exists():
                return
            try:
                current = consolelog.tail(path) if path and not consolelog.log_error else consolelog.log_error or "Log unavailable"
            except OSError as exc:
                current = str(exc)
            if current != previous:
                position = area.yview()[0]
                area.configure(state="normal")
                if current.startswith(previous):
                    area.insert("end", current[len(previous):])
                else:
                    area.delete("1.0", "end")
                    area.insert("1.0", current)
                area.configure(state="disabled")
                if follow.get():
                    area.see("end")
                else:
                    area.yview_moveto(position)
                previous = current
            self.root.after(1000, refresh_log)
        refresh_log()

    def session_history(self):
        rows = self.store.history()
        self.text_window("Session history", "\n".join(f"{r['date']}  {r['operation']}  {r['result']}" for r in rows) or "No sessions recorded.")

    def address_book(self):
        self.record_manager("Address book", "contacts", [("name", False), ("address", False), ("notes", True)])

    def white_pages_settings(self):
        win = tk.Toplevel(self.root)
        win.title("White Pages settings")
        win.geometry("760x560")
        win.transient(self.root)
        win.bind("<Escape>", lambda _: win.destroy())
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        values = {}
        for row, (key, label) in enumerate((("wp_call_command", "Callsign command"),
                                             ("wp_bbs_command", "Home BBS command"),
                                             ("wp_postal_command", "Postcode command"),
                                             ("wp_pattern", "Response pattern (Python regex)"))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=4)
            values[key] = tk.StringVar(value=getattr(self.config, key))
            ttk.Entry(frame, textvariable=values[key]).grid(row=row, column=1, sticky="ew", padx=5)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="Commands use {query}. The response pattern needs named groups call, home, name, postal and qth.",
                  wraplength=700).grid(row=4, columnspan=2, sticky="w", pady=5)
        ttk.Label(frame, text="Paste raw BBS response here").grid(row=5, columnspan=2, sticky="w")
        sample = tk.Text(frame, height=5, wrap="none")
        sample.grid(row=6, columnspan=2, sticky="nsew", pady=4)
        sample.insert("1.0", "M0ODZ  GB7ODZ.#18.GBR.EURO Greg  Easington Lane, IO94gt\n"
                             "NA7KR  NA7KR.#WOR.OR.USA.NOAM   Salem, OR")
        ttk.Label(frame, text="Parsed preview").grid(row=7, columnspan=2, sticky="w")
        preview = ttk.Treeview(frame, columns=("call", "home", "name", "postal", "qth"), show="headings", height=5)
        for col, label, width in (("call","Callsign",85),("home","Home BBS",180),("name","Name",75),
                                  ("postal","Postcode",75),("qth","QTH",180)):
            preview.heading(col, text=label)
            preview.column(col, width=width)
        preview.grid(row=8, columnspan=2, sticky="nsew", pady=4)
        frame.rowconfigure(8, weight=1)
        status = tk.StringVar()
        ttk.Label(frame, textvariable=status).grid(row=9, columnspan=2, sticky="w")

        def current():
            result = {key: var.get() for key, var in values.items()}
            validate_wp_settings(result["wp_pattern"], {key: result[key] for key in WP_COMMAND_FIELDS.values()})
            return result

        def test():
            try:
                config = current()
                records = parse_white_pages(sample.get("1.0", "end-1c"), config["wp_pattern"])
                preview.delete(*preview.get_children())
                for record in records:
                    preview.insert("", "end", values=tuple(record[k] for k in ("call", "home", "name", "postal", "qth")))
                status.set(f"{len(records)} matching record(s)")
            except (ValueError, re.error) as exc:
                status.set(str(exc))

        def defaults():
            for mode, key in WP_COMMAND_FIELDS.items():
                values[key].set(DEFAULT_WP_COMMANDS[mode])
            values["wp_pattern"].set(DEFAULT_WP_PATTERN)
            test()

        def save():
            try:
                updated = current()
                for key, value in updated.items():
                    setattr(self.config, key, value)
                self.store.save_settings(asdict(self.config))
                self.status.set("White Pages settings saved")
                win.destroy()
            except (ValueError, re.error) as exc:
                messagebox.showerror("White Pages settings", str(exc), parent=win)
        buttons = ttk.Frame(frame)
        buttons.grid(row=10, columnspan=2, sticky="ew", pady=8)
        for label, fn in (("Test parser", test), ("Restore defaults", defaults)):
            ttk.Button(buttons, text=label, command=fn).pack(side="left", padx=3)
        ttk.Button(buttons, text="Save", command=save).pack(side="right", padx=3)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right", padx=3)
        test()

    def template_manager(self):
        self.record_manager("Message templates", "templates", [("name", False), ("body", True)])

    def record_manager(self, title, table, fields):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("530x360")
        win.bind("<Escape>", lambda _: win.destroy())
        tree = ttk.Treeview(win, columns=("name", "detail"), show="headings", selectmode="browse")
        tree.heading("name", text="Name")
        tree.heading("detail", text="Address" if table == "contacts" else "Details")
        tree.pack(fill="both", expand=True, padx=8, pady=8)
        records = {}
        def refresh():
            tree.delete(*tree.get_children())
            records.clear()
            for i, row in enumerate(self.store.records(table)):
                r = dict(row)
                records[str(i)] = r
                tree.insert("", "end", iid=str(i), values=(r["name"], r.get("address", r.get("body", "").split("\n")[0])))
        def edit(existing=False):
            selected = tree.selection()
            initial = records.get(selected[0], {}) if existing and selected else {}
            if existing and not initial:
                return
            result = FieldsDialog(win, title, fields, initial).result
            if result and result.get("name") and (table != "contacts" or result.get("address")):
                try:
                    if table == "contacts":
                        self.store.save_record(table, record_id=initial.get("id"), **result)
                    else:
                        self.store.save_record(table, original_name=initial.get("name"), **result)
                except (ValueError, sqlite3.IntegrityError) as exc:
                    messagebox.showerror(title, str(exc), parent=win)
                    return
                refresh()
        def remove():
            if tree.selection():
                r = records[tree.selection()[0]]
                if self.confirm_action("Remove record", f"Remove {r['name']}?", win):
                    if table == "contacts":
                        self.store.remove_record(table, record_id=r["id"])
                    else:
                        self.store.remove_record(table, r["name"])
                    refresh()
        buttons = ttk.Frame(win, padding=8)
        buttons.pack(fill="x")
        for label, fn in [("Add", edit), ("Edit", lambda: edit(True)), ("Remove", remove)]:
            ttk.Button(buttons, text=label, command=fn).pack(side="left", padx=3)
        if table == "contacts":
            ttk.Button(buttons, text="Import from White Pages…", command=lambda: self.white_pages(win, refresh)).pack(side="right")
        refresh()

    def white_pages(self, parent, on_import):
        win = tk.Toplevel(parent)
        win.title("Import from White Pages")
        win.geometry("740x440")
        win.transient(parent)
        win.bind("<Escape>", lambda _: win.destroy())
        top = ttk.Frame(win, padding=8)
        top.pack(fill="x")
        mode = tk.StringVar(value="Callsign")
        query = tk.StringVar()
        ttk.Combobox(top, textvariable=mode, values=("Callsign", "Home BBS", "ZIP/postcode"),
                     state="readonly", width=15).pack(side="left")
        entry = ttk.Entry(top, textvariable=query, width=26)
        entry.pack(side="left", padx=5)
        ttk.Label(win, text="Enter a value or wildcard, such as G4* or GB7MXM.", padding=(8, 0)).pack(anchor="w")
        tree = ttk.Treeview(win, columns=("call", "home", "name", "postal", "qth"),
                            show="headings", selectmode="extended")
        for key, label, width in (("call","Callsign",85), ("home","Home BBS",180), ("name","Name",90),
                                  ("postal","Postcode",80), ("qth","QTH",180)):
            tree.heading(key, text=label)
            tree.column(key, width=width)
        tree.pack(fill="both", expand=True, padx=8, pady=8)
        status = tk.StringVar(value="Search the connected BBS's White Pages.")
        ttk.Label(win, textvariable=status).pack(anchor="w", padx=8)
        options = ttk.Frame(win, padding=(8, 2))
        options.pack(fill="x")
        buttons = ttk.Frame(win, padding=8)
        buttons.pack(fill="x")
        update = tk.BooleanVar(value=False)
        details = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="Update existing routes", variable=update).pack(side="left")
        ttk.Checkbutton(options, text="Replace existing names and notes", variable=details).pack(side="left", padx=8)
        records = {}

        def search():
            try:
                command = wp_command(mode.get(), query.get(), self.config)
            except ValueError as exc:
                messagebox.showerror("White Pages", str(exc), parent=win)
                return
            if self.busy:
                status.set("A BBS session is already running.")
                return
            if not self.config.callsign:
                self.settings()
                return
            cfg = Config(**asdict(self.config))
            search_button.configure(state="disabled")
            status.set("Looking up White Pages…")
            def work():
                with self.connection.use(cfg) as session:
                    return session.command(command)
            def done(result, error):
                if not win.winfo_exists():
                    return
                search_button.configure(state="normal")
                if error:
                    status.set("Lookup failed: " + error)
                    return
                tree.delete(*tree.get_children())
                records.clear()
                for record in parse_white_pages(result, cfg.wp_pattern):
                    call = record["call"]
                    if call in records:
                        continue
                    records[call] = record
                    tree.insert("", "end", iid=call, values=tuple(record[k] for k in ("call","home","name","postal","qth")))
                tree.selection_set(tree.get_children())
                status.set(f"{len(records)} record(s). Select entries to import." if records
                           else "No readable records returned. Check the pattern or BBS White Pages.")
            self.run(work, done, "White Pages lookup")
        def import_selected():
            chosen = [records[call] for call in tree.selection() if call in records]
            if not chosen:
                status.set("Select records to import first.")
                return
            added, updated, skipped = self.store.import_white_pages(chosen, update.get(), details.get())
            on_import()
            self.status.set(f"White Pages: {added} added, {updated} updated, {skipped} skipped")
            status.set(f"Imported {added}, updated {updated}, skipped {skipped}.")
        search_button = ttk.Button(top, text="Search", command=search)
        search_button.pack(side="left")
        entry.bind("<Return>", lambda _: search())
        ttk.Button(buttons, text="Select all", command=lambda: tree.selection_set(tree.get_children())).pack(side="left", padx=3)
        ttk.Button(buttons, text="Import selected", command=import_selected).pack(side="right", padx=3)
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right", padx=3)
        entry.focus_set()

    def profiles(self):
        win = tk.Toplevel(self.root)
        win.title("BBS profiles")
        win.bind("<Escape>", lambda _: win.destroy())
        names = tk.StringVar()
        combo = ttk.Combobox(win, textvariable=names, values=[r["name"] for r in self.store.records("profiles")])
        combo.pack(fill="x", padx=10, pady=10)
        def refresh():
            combo.configure(values=[r["name"] for r in self.store.records("profiles")])
        def save():
            name = names.get().strip()
            if not name:
                return
            values = asdict(self.config)
            if not values["remember_password"]:
                values["password"] = ""
            existing = any(r["name"] == name for r in self.store.records("profiles"))
            self.store.save_record("profiles", original_name=name if existing else None, name=name, config=json.dumps(values))
            refresh()
        def load():
            if self.busy:
                return
            row = next((r for r in self.store.records("profiles") if r["name"] == names.get()), None)
            if row:
                self.connection.close()
                self.config = Config(**json.loads(row["config"]))
                self.store.save_settings(asdict(self.config))
                self.next_poll = time.monotonic() + self.config.poll_minutes * 60
                self.refresh()
                self.status.set(f"Profile loaded: {names.get()}")
                win.destroy()
        def remove():
            target = names.get().strip()
            if not target:
                return
            if self.confirm_action("Remove profile", f"Remove {target}?", win):
                self.store.remove_record("profiles", target)
                refresh()
        for label, fn in [("Save current as", save), ("Load profile", load), ("Remove", remove)]:
            ttk.Button(win, text=label, command=fn).pack(fill="x", padx=10, pady=3)

    def flag_selected(self):
        r = self.selected()
        if r:
            self.store.update(r["id"], flagged=1-r["flagged"])
            self.refresh()

    def toggle_read(self):
        r = self.selected()
        if r:
            self.store.update(r["id"], unread=1-r["unread"])
            self.refresh()

    def priority_menu(self):
        r = self.selected()
        if r:
            choice = simpledialog.askinteger("Priority", "0 normal, 1 high, 2 urgent", minvalue=0, maxvalue=2, parent=self.root)
            if choice is not None:
                self.store.update(r["id"], priority=choice)
                self.refresh()

    def resolve_send(self):
        r = self.selected()
        if not r or r["folder"] != "Outbox" or r["state"] != "Unconfirmed":
            self.status.set("Select an unconfirmed Outbox message first.")
            return
        choice = messagebox.askyesnocancel("Resolve send", "After checking the BBS, was this message accepted?\nYes marks it sent. No queues it again.", parent=self.root)
        if choice is True:
            self.store.update(r["id"], folder="Sent", state="Sent")
        elif choice is False:
            self.store.update(r["id"], state="Queued")
        self.refresh()

    def print_selected(self):
        r = self.selected()
        if r:
            print_text(r["subject"], f"From: {r['sender']}\nTo: {r['recipient']}\nDate: {r['date']}\n\n{r['body']}")

    def export_dialog(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                                           filetypes=[("JSON", "*.json"), ("CSV", "*.csv"), ("Text", "*.txt")])
        if path:
            try:
                export_mail(self.store.list(self.folder), path, Path(path).suffix.lower().lstrip("."))
                self.status.set("Folder exported")
            except (ValueError, OSError) as exc:
                messagebox.showerror("Export", str(exc))

    def backup_database(self):
        if self.busy:
            return
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".sqlite3",
                                           initialfile="packet-post-backup.sqlite3")
        if path:
            try:
                self.store.backup(path)
                self.status.set("Database backup saved")
            except (OSError, ValueError, sqlite3.Error) as exc:
                messagebox.showerror("Backup database", str(exc), parent=self.root)

    def export_diagnostics(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                                           initialfile="packet-post-diagnostics.json")
        if not path:
            return
        # Omit credentials, addresses and message content from the report.
        history = [{"date": row["date"], "operation": row["operation"],
                    "result": "Completed" if row["result"] in ("Completed", "Completed successfully") else "See session history"}
                   for row in self.store.history()[:50]]
        report = {"version": __version__, "python": platform.python_version(), "system": platform.system(),
                  "architecture": platform.machine(), "terminal_port": self.config.port,
                  "fbb_port": self.config.b2f_port, "automatic_b2f": self.config.b2f_auto_receive,
                  "b2f_configured": bool(self.config.b2f_target), "recent_operations": history}
        try:
            Path(path).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            self.status.set("Diagnostic report exported")
        except OSError as exc:
            messagebox.showerror("Export diagnostics", str(exc), parent=self.root)

    def restore_database(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self.root, title="Select Packet Post backup")
        if not path or not messagebox.askyesno("Restore database", "Replace the current database and close Packet Post? A backup of the current database will be saved alongside it.", parent=self.root):
            return
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            previous = self.store.path.with_name(f"packet-post-before-restore-{stamp}.sqlite3")
            self.store.backup(previous)
            self.store.restore_backup(path)
        except (OSError, ValueError, sqlite3.Error) as exc:
            messagebox.showerror("Restore database", str(exc), parent=self.root)
            return
        messagebox.showinfo("Restore database", f"Restored. Previous database saved to {previous}. Restart Packet Post.", parent=self.root)
        self.close(force=True)

    def import_dialog(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("Mail exports", "*.json *.csv")])
        if path:
            try:
                rows = import_mail(path)
                for row in rows:
                    self.store.add(**row)
                self.folder_var.set("Archive")
                self.change_folder()
                self.status.set(f"Imported {len(rows)} archived message(s)")
            except (ValueError, OSError) as exc:
                messagebox.showerror("Import", str(exc))

    def local_housekeeping(self):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.config.archive_days)).isoformat(timespec="seconds")
        win = tk.Toplevel(self.root)
        win.title("Local housekeeping")
        win.bind("<Escape>", lambda _: win.destroy())
        ttk.Label(win, text=f"Archive Inbox and Sent mail older than {self.config.archive_days} days.", padding=10).pack()
        def archive():
            n = self.store.archive_before(cutoff)
            self.refresh()
            self.status.set(f"Archived {n} message(s)")
            win.destroy()
        def empty():
            if self.confirm_action("Empty Trash", "Permanently delete all local Trash messages?", win):
                n = self.store.empty_trash()
                self.refresh()
                self.status.set(f"Deleted {n} local message(s)")
                win.destroy()
        ttk.Button(win, text="Archive old mail", command=archive).pack(fill="x", padx=10, pady=3)
        ttk.Button(win, text="Empty Trash", command=empty).pack(fill="x", padx=10, pady=3)
        ttk.Button(win, text="Cancel", command=win.destroy).pack(fill="x", padx=10, pady=3)

    def remote_command(self, command, title, callback=None):
        if self.busy:
            return
        if not self.config.callsign:
            self.settings()
            return
        cfg = Config(**asdict(self.config))
        def work():
            with self.connection.use(cfg) as session:
                return session.command(command)
        def done(result, error):
            if error:
                messagebox.showerror(title, error)
            elif callback:
                callback(result)
            else:
                self.text_window(title, result)
        self.run(work, done, title)

    def bbs_info(self):
        self.remote_command(self.config.info_command, "BBS information")

    def bbs_housekeeping(self):
        if messagebox.askyesno("BBS housekeeping", "Run server-wide housekeeping on the BBS?", parent=self.root):
            self.remote_command("DOHOUSEKEEPING", "BBS housekeeping")

    def lookup_message(self):
        number = simpledialog.askinteger("BBS lookup", "Message number", minvalue=1, parent=self.root)
        if number:
            self.read_remote(number)

    def read_remote(self, number):
        if self.busy:
            return
        if not self.config.callsign:
            self.settings()
            return
        cfg = Config(**asdict(self.config))
        def work():
            with self.connection.use(cfg) as session:
                return session.read(number)
        def done(m, error):
            if error:
                messagebox.showerror("Read message", error)
                return
            win = self.text_window(f"#{number} {m['subject']}", f"From: {m['sender']}\nTo: {m['to']}\n{m['date']}\n\n{m['body']}")
            def save_copy():
                self.store.add(folder="Archive", kind=m["kind"], sender=m["sender"], recipient=m["to"],
                               subject=m["subject"], body=m["body"], date=m["date"])
                self.status.set("Local archive copy saved")
                button.configure(state="disabled")
            button = ttk.Button(win.actions, text="Save local copy", command=save_copy)
            button.pack(side="right", padx=8)
        self.run(work, done, "Read BBS message")

    def bulletins(self):
        def show(text):
            try:
                rows = [r for r in parse_list(text) if r["kind"] == "B"]
            except Exception as exc:
                messagebox.showerror("Bulletins", str(exc))
                return
            groups = group_bulletins(rows)
            row_by_num = {r["number"]: r for r in rows}

            win = tk.Toplevel(self.root)
            win.title("Bulletin browser")
            win.geometry("820x500")
            win.bind("<Escape>", lambda _: win.destroy())
            tree = ttk.Treeview(
                win,
                columns=("number", "from", "part", "subject"),
                show="headings",
            )
            for col, label, width in (
                ("number", "Number", 80),
                ("from", "From", 100),
                ("part", "Parts", 110),
                ("subject", "Subject", 480),
            ):
                tree.heading(col, text=label)
                tree.column(col, width=width)
            scroll = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            tree.pack(fill="both", expand=True)

            for r in rows:
                grp = find_group_for_row(rows, r)
                if grp:
                    tag = "7+" if grp.is_sevenplus else "Multi"
                    status = f"{tag} ({len(grp.parts)}/{grp.total})"
                    if grp.missing:
                        status += " !"
                else:
                    status = ""
                tree.insert("", "end", values=(r["number"], r["sender"], status, r["subject"]))

            def read():
                if tree.selection():
                    number = int(tree.item(tree.selection()[0], "values")[0])
                    self.read_remote(number)

            def reassemble():
                if not tree.selection():
                    return
                number = int(tree.item(tree.selection()[0], "values")[0])
                selected_row = row_by_num.get(number)
                if not selected_row:
                    return
                grp = find_group_for_row(rows, selected_row)
                if not grp:
                    messagebox.showinfo(
                        "Reassemble 7+ / Multipart",
                        "Selected bulletin does not look like part of a 7+ or multi-part series.",
                        parent=win,
                    )
                    return
                if grp.missing:
                    missing_str = ", ".join(str(p) for p in grp.missing)
                    if not messagebox.askyesno(
                        "Incomplete series",
                        f"{grp.filename} is missing part(s): {missing_str} of {grp.total}.\n\n"
                        "Download and attempt reassembly anyway?",
                        parent=win,
                    ):
                        return
                if self.busy:
                    return
                if not self.config.callsign:
                    self.settings()
                    return

                ordered_nums = [grp.parts[p]["number"] for p in sorted(grp.parts)]
                cfg = Config(**asdict(self.config))

                def work():
                    fetched = []
                    with self.connection.use(cfg) as session:
                        for num in ordered_nums:
                            fetched.append(session.read(num))
                    bodies = [
                        (m.get("raw_body").decode("latin-1", errors="replace") if isinstance(m.get("raw_body"), (bytes, bytearray)) else m.get("body", ""))
                        for m in fetched
                    ]
                    decoded_name, data, warnings = decode_7plus(bodies)
                    final_name = grp.filename or decoded_name
                    return fetched, final_name, data, warnings

                def done(result, error):
                    if error:
                        messagebox.showerror("Reassemble 7+ / Multipart", error, parent=win)
                        return
                    fetched, final_name, data, warnings = result
                    summary = f"Reassembled {final_name} ({len(data):,} bytes from {len(fetched)} part(s))."
                    if warnings:
                        summary += "\n\nWarnings:\n- " + "\n- ".join(warnings)

                    dlg = tk.Toplevel(win)
                    dlg.title(f"Reassembled: {final_name}")
                    dlg.transient(win)
                    dlg.bind("<Escape>", lambda _: dlg.destroy())
                    ttk.Label(dlg, text=summary, padding=14, wraplength=480).pack(anchor="w")
                    preview = build_image_preview(dlg, final_name, data)
                    if preview is not None:
                        preview.pack(padx=14, pady=(0, 10))
                    btns = ttk.Frame(dlg, padding=(14, 0, 14, 14))
                    btns.pack(fill="x")

                    def save_disk():
                        out_path = filedialog.asksaveasfilename(
                            parent=dlg,
                            initialfile=final_name,
                            title="Save reassembled file",
                        )
                        if out_path:
                            try:
                                Path(out_path).write_bytes(data)
                                self.status.set(f"Saved {Path(out_path).name}")
                                dlg.destroy()
                            except OSError as exc:
                                messagebox.showerror("Save file", str(exc), parent=dlg)

                    def save_archive():
                        first = fetched[0]
                        mail_id = self.store.add(
                            folder="Archive",
                            kind="B",
                            sender=first["sender"],
                            recipient=first["to"],
                            subject=f"[Reassembled] {final_name}",
                            body="\n\n".join(m["body"] for m in fetched),
                            date=first["date"],
                        )
                        self.store.set_attachments(mail_id, [(final_name, data)])
                        self.status.set(f"Saved {final_name} to Archive")
                        dlg.destroy()

                    ttk.Button(btns, text="Save file…", command=save_disk).pack(side="left", padx=(0, 6))
                    ttk.Button(btns, text="Save to Archive", command=save_archive).pack(side="left")
                    ttk.Button(btns, text="Close", command=dlg.destroy).pack(side="right")

                self.run(work, done, f"Reassemble {grp.filename}")

            tree.bind("<Double-1>", lambda _: read())
            bar = ttk.Frame(win, padding=(8, 6))
            bar.pack(fill="x")
            ttk.Button(bar, text="Reassemble 7+ / Multipart…", command=reassemble).pack(side="left")
            ttk.Button(bar, text="Read selected", command=read).pack(side="right")

        self.remote_command(self.config.bulletin_command, "Bulletin browser", show)


    def ics309(self):
        fields = [(n, False) for n in ("Incident", "Operational period", "Station", "Operator")]
        result = FieldsDialog(self.root, "ICS 309 details", fields).result
        if result:
            rows = sorted(self.store.list("Inbox") + self.store.list("Sent") + self.store.list("Archive"),
                          key=lambda r: r["stored_at"])
            text = format_ics309(result["Incident"], result["Operational period"], result["Station"], result["Operator"], rows)
            self.text_window("ICS 309 communications log", text)

    def structured_form(self, parent, content, choice=None):
        choice = choice or simpledialog.askstring("Structured form", "Enter NTS, ICS213 or ICS309", parent=parent)
        if not choice:
            return
        choice = choice.strip().upper()
        if choice == "NTS":
            fields = [(n, n in ("Address", "Text")) for n in ("Number", "Precedence", "Handling", "Origin", "Place", "Time", "Date", "Address", "Text", "Signature")]
            result = FieldsDialog(parent, "NTS radiogram", fields, check_field="Text").result
            text = format_nts(result) if result else ""
        elif choice == "ICS213":
            fields = [(n, n in ("Message", "Reply")) for n in ("Incident", "To", "From", "Subject", "Date/time", "Message", "Approved by", "Reply")]
            result = FieldsDialog(parent, "ICS 213", fields).result
            text = format_ics213(result) if result else ""
        elif choice == "ICS309":
            fields = [(n, False) for n in ("Incident", "Operational period", "Station", "Operator")]
            result = FieldsDialog(parent, "ICS 309", fields).result
            text = format_ics309(result["Incident"], result["Operational period"], result["Station"], result["Operator"],
                                 self.store.list("Inbox") + self.store.list("Sent")) if result else ""
        else:
            messagebox.showerror("Forms", "Choose NTS, ICS213 or ICS309.", parent=parent)
            return
        if text:
            content.insert("end", text)
