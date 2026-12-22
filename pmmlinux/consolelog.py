"""Rotating, local console diagnostics for Packet Post."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path

logger = logging.getLogger("packetpost.console")
logger.propagate = False
logger.setLevel(logging.INFO)
log_path = None
log_error = ""


def configure():
    global log_path, log_error
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    path = base / "packet-post" / "console.txt"
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    log_path, log_error = path, ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
    except OSError as exc:
        log_error = str(exc)
    return path


def record(message):
    logger.info("%s", message)


def tail(path, limit=250_000):
    with Path(path).open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        start = max(0, size - limit)
        f.seek(start)
        data = f.read()
    if start and b"\n" in data:
        data = data.split(b"\n", 1)[1]
    return data.decode("utf-8", errors="replace")
