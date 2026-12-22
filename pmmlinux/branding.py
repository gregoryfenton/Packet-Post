"""Packet Post desktop identity."""
from pathlib import Path
import tkinter as tk

from . import APP_NAME

ASSETS = Path(__file__).with_name("assets")


def configure_identity(root):
    root.tk.call("tk", "appname", APP_NAME)
    icon = tk.PhotoImage(master=root, file=str(ASSETS / "packet-post.png"))
    root.packet_post_icon = icon
    root.iconphoto(True, icon)
