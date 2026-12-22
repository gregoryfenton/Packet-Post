"""First-run setup for a LinBPQ connection."""
import re
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk


class SetupWizard(simpledialog.Dialog):
    def __init__(self, parent, config):
        self.config = config
        self.page = 0
        self.result = None
        super().__init__(parent, "Set up Packet Post")

    def body(self, master):
        self.fields = {}
        self.pages = []
        for title in ("1 of 2 · Connect to your node", "2 of 2 · Mail preferences"):
            page = ttk.Frame(master, padding=12)
            page.grid(row=0, column=0, sticky="nsew")
            ttk.Label(page, text=title, font=("TkDefaultFont", 12, "bold")).grid(row=0, columnspan=2, sticky="w", pady=8)
            self.pages.append(page)
        for row, (key, label) in enumerate((("host", "Host"), ("port", "Terminal port"),
                ("callsign", "Your callsign"), ("username", "Login name (optional)"),
                ("password", "Password")), 1):
            self.field(self.pages[0], row, key, label)
        self.field(self.pages[1], 1, "b2f_target", "Remote BBS callsign (optional)")
        self.field(self.pages[1], 2, "b2f_port", "FBB port")
        self.remember = tk.BooleanVar(value=self.config.remember_password)
        self.auto = tk.BooleanVar(value=self.config.b2f_auto_receive)
        self.test = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.pages[0], text="Remember password on this computer", variable=self.remember).grid(row=6, columnspan=2, sticky="w")
        ttk.Checkbutton(self.pages[1], text="Receive attachments via B2F during mail checks", variable=self.auto).grid(row=3, columnspan=2, sticky="w")
        ttk.Label(self.pages[1], text="B2F may mark messages forwarded or remove personal mail from the BBS.", wraplength=390).grid(row=4, columnspan=2, sticky="w", pady=6)
        ttk.Checkbutton(self.pages[1], text="Test configured connections after setup", variable=self.test).grid(row=5, columnspan=2, sticky="w")
        self.pages[1].grid_remove()
        return None

    def field(self, page, row, key, label):
        ttk.Label(page, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=4)
        value = tk.StringVar(value=str(getattr(self.config, key)))
        self.fields[key] = value
        ttk.Entry(page, textvariable=value, show="*" if key == "password" else "", width=30).grid(row=row, column=1, sticky="ew", padx=4)

    def buttonbox(self):
        box = ttk.Frame(self, padding=8)
        self.back = ttk.Button(box, text="Back", command=self.previous, state="disabled")
        self.back.pack(side="left", padx=4)
        self.next = ttk.Button(box, text="Next", command=self.advance)
        self.next.pack(side="left", padx=4)
        ttk.Button(box, text="Cancel", command=self.cancel).pack(side="left", padx=4)
        box.pack()
        self.bind("<Escape>", self.cancel)

    def previous(self):
        self.pages[1].grid_remove()
        self.pages[0].grid()
        self.page = 0
        self.back.configure(state="disabled")
        self.next.configure(text="Next")

    def advance(self):
        values = {k: v.get().strip() if k != "password" else v.get() for k, v in self.fields.items()}
        try:
            for key in ("port", "b2f_port"):
                values[key] = int(values[key])
                if not 1 <= values[key] <= 65535:
                    raise ValueError("Ports must be between 1 and 65535.")
            if not values["host"] or not re.fullmatch(r"[A-Za-z0-9-]{1,16}", values["callsign"]):
                raise ValueError("Enter a host and callsign.")
            if values["username"] and not re.fullmatch(r"[A-Za-z0-9-]{1,32}", values["username"]):
                raise ValueError("Enter a single login name.")
            if values["b2f_target"] and not re.fullmatch(r"[A-Za-z0-9-]{1,16}", values["b2f_target"]):
                raise ValueError("Enter a valid BBS callsign.")
            if self.page and self.auto.get() and not values["b2f_target"]:
                raise ValueError("Enter a BBS callsign for automatic B2F reception.")
            if self.page and values["b2f_target"] and values["port"] == values["b2f_port"]:
                raise ValueError("The terminal and raw FBB ports must be different.")
        except ValueError as exc:
            messagebox.showerror("Setup", str(exc) or "Enter valid port numbers.", parent=self)
            return
        if not self.page:
            self.pages[0].grid_remove()
            self.pages[1].grid()
            self.page = 1
            self.back.configure(state="normal")
            self.next.configure(text="Finish")
            return
        values.update(remember_password=self.remember.get(), b2f_auto_receive=self.auto.get(),
                      b2f_receive_decided=True, b2f_target=values["b2f_target"].upper())
        self.result = values, self.test.get()
        self.cancel()
