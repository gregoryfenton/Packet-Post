"""Interactive LinBPQ BBS sessions over a TCP terminal connection."""
import codecs
from contextlib import contextmanager
from dataclasses import dataclass, replace
import re
import select
import socket
import sys
import time
from .whitepages import DEFAULT_WP_PATTERN
from . import consolelog


class BpqError(RuntimeError):
    pass


def redact_secret(text, secret):
    """Case-insensitively redact a secret value from log or error text."""
    if text is None:
        return ""
    value = str(text)
    if not secret:
        return value
    return re.sub(re.escape(secret), "[redacted]", value, flags=re.I)


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8010
    callsign: str = ""
    username: str = ""
    password: str = ""
    remember_password: bool = False
    hover_help: bool = True
    confirm_actions: bool = True
    offer_send_on_exit: bool = True
    operator_callsign: str = ""
    operator_name: str = ""
    operator_qth: str = ""
    operator_home_bbs: str = ""
    operator_locator: str = ""
    auto_poll: bool = False
    check_at_startup: bool = True
    disconnect_on_complete: bool = True
    poll_minutes: int = 15
    auto_send: bool = False
    show_send_now: bool = True
    attachment_smtp_port: int = 25
    attachment_pop_port: int = 110
    attachment_limit_mb: int = 5
    attachment_pop_enabled: bool = False
    attachment_transport: str = "b2f"
    b2f_target: str = ""
    b2f_port: int = 8011
    b2f_locator: str = ""
    b2f_helper: str = ""
    b2f_auto_receive: bool = False
    b2f_receive_decided: bool = False
    notifications: bool = True
    thread_view: bool = False
    archive_days: int = 90
    bulletin_command: str = "LB"
    bulletin_since_command: str = "LB {number}-"
    info_command: str = "I"
    wp_call_command: str = "I {query}"
    wp_bbs_command: str = "I@ {query}"
    wp_postal_command: str = "IZ {query}"
    wp_pattern: str = DEFAULT_WP_PATTERN
    via_node: bool = True
    bbs_command: str = "BBS"
    node_prompt: str = r"(?:^|\n)(?:[A-Za-z0-9-]+:)?[A-Za-z0-9-]+[}>]\s*$"
    bbs_prompt: str = r"(?:^|\n)de [A-Za-z0-9-]+>\s*$"
    login_prompt: str = r"(?:callsign(?:/user)?|user(?:name)?)\s*:\s*$"
    password_prompt: str = r"password\s*:\s*$"
    title_prompt: str = r"Enter Title \(only\):\s*$"
    body_prompt: str = r"Enter Message Text[^\n]*\s*$"
    page_prompt: str = r"<A>bort,.*Continue\.\.>"
    send_ack: str = r"Message:\s*(?P<number>\d+)\s+Bid:"
    kill_ack: str = r"Message #{number} Killed"
    list_command: str = "LM"
    read_command: str = "R {number}"
    send_command: str = "S{kind} {to}"
    kill_command: str = "K {number}"
    end_message: str = "/EX"
    timeout: float = 20
    debug: bool = False


def validate_dialogue(values):
    """Validate editable regular expressions and command templates."""
    patterns = (
        "node_prompt", "bbs_prompt", "login_prompt", "password_prompt",
        "title_prompt", "body_prompt", "page_prompt", "send_ack", "kill_ack",
    )
    for key in patterns:
        if not values[key]:
            raise ValueError(f"{key} cannot be empty")
        re.compile(values[key].replace("{number}", "123") if key == "kill_ack" else values[key])
    if "number" not in re.compile(values["send_ack"]).groupindex:
        raise ValueError("Send confirmation must contain a named group (?P<number>...)")
    for key in ("list_command", "read_command", "send_command", "kill_command", "end_message"):
        if not values[key] or any(c in values[key] for c in "\r\n"):
            raise ValueError(f"{key} must be a single nonempty line")
    try:
        values["read_command"].format(number=123)
        values["send_command"].format(kind="P", to="G1ABC")
        values["kill_command"].format(number=123)
    except (KeyError, IndexError, ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid command placeholder: {exc}") from exc


class Terminal:
    """Decode basic Telnet negotiation and normalise packet line endings."""

    def __init__(self, sock, timeout, debug=False, password=""):
        self.sock = sock
        self.timeout = timeout
        self.state = "data"
        self.verb = 0
        self.buffer = ""
        self.after_cr = False
        self.decoder = codecs.getincrementaldecoder("latin-1")(errors="replace")
        self.debug = debug
        self.password = password
        self.authenticated = False
        self.login_response = False

    def trace(self, direction, text):
        if not self.debug:
            return
        text = redact_secret(text, self.password)
        text = "".join(c if c in "\n\t" or c.isprintable() else "?" for c in text)
        for line in text.rstrip("\n").split("\n"):
            message = f"[PMM {direction}] {line}"
            print(message, file=sys.stderr, flush=True)
            consolelog.record(message)

    def feed(self, data):
        out = bytearray()
        for b in data:
            if self.state == "iac":
                if b == 255:
                    out.append(b)
                    self.state = "data"
                elif b in (251, 252, 253, 254):
                    self.verb = b
                    self.state = "option"
                elif b == 250:
                    self.state = "sub"
                else:
                    self.state = "data"
            elif self.state == "option":
                if self.verb in (251, 253):
                    self.sock.sendall(bytes((255, 254 if self.verb == 251 else 252, b)))
                self.state = "data"
            elif self.state == "sub":
                if b == 255:
                    self.state = "sub_iac"
            elif self.state == "sub_iac":
                self.state = "data" if b == 240 else "sub"
            elif b == 255:
                self.state = "iac"
            elif b == 13:
                out.append(10)
                self.after_cr = True
            elif b in (0, 10) and self.after_cr:
                self.after_cr = False
            else:
                self.after_cr = False
                out.append(b)
        return self.decoder.decode(bytes(out))

    def line(self, line, private=False):
        if "\r" in line or "\n" in line:
            raise ValueError("Expected a single terminal line")
        if self.authenticated:
            self.trace("TX", "[message content omitted]" if private else line)
        self.sock.settimeout(self.timeout)
        self.sock.sendall(
            line.encode("latin-1", errors="replace").replace(b"\xff", b"\xff\xff") + b"\r"
        )

    def until(self, pattern, stage="BBS prompt", reject_pattern=None):
        regex = re.compile(pattern, re.I | re.M)
        reject_re = re.compile(reject_pattern, re.I | re.M) if reject_pattern else None
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if reject_re and reject_re.search(self.buffer):
                if self.authenticated or self.login_response:
                    self.trace("login RX reject", self.buffer)
                raise BpqError(f"Authentication rejected while waiting for {stage}")
            if regex.search(self.buffer):
                self.sock.settimeout(0.15)
                try:
                    data = self.sock.recv(8192)
                except socket.timeout:
                    result, self.buffer = self.buffer, ""
                    if self.authenticated or self.login_response:
                        self.trace("login RX" if self.login_response else "RX", result)
                    return result
                if not data:
                    raise BpqError("Connection closed")
                self.buffer += self.feed(data)
                continue
            self.sock.settimeout(max(0.01, deadline - time.monotonic()))
            try:
                data = self.sock.recv(8192)
            except socket.timeout:
                break
            if not data:
                raise BpqError("Connection closed")
            self.buffer += self.feed(data)
            if len(self.buffer) > 8_000_000:
                raise BpqError("BBS response exceeds 8 MB")
        if self.authenticated or self.login_response:
            self.trace("login RX timeout" if self.login_response else "RX timeout", f"[{stage}] {self.buffer}")
        raise BpqError(f"Timed out waiting for {stage}; check the connection settings")


class Session:
    def __init__(self, config, fbb_login=False):
        self.config = config
        self.fbb_login = fbb_login
        self.sock = None
        self.term = None
        self.bbs_name = ""
        self.welcome = ""

    def __enter__(self):
        c = self.config
        if not c.callsign:
            raise BpqError("Set your callsign in Settings first")
        try:
            self.sock = socket.create_connection((c.host, c.port), c.timeout)
            self.term = Terminal(self.sock, c.timeout, c.debug, c.password)
            self.term.trace(
                "session",
                "Logging in to FBB port (credentials hidden)"
                if self.fbb_login
                else "Waiting for login prompts (credentials hidden)",
            )
            if not self.fbb_login:
                try:
                    self.term.until(c.login_prompt, "login name prompt")
                except BpqError:
                    self.term.trace("login RX timeout", self.term.buffer)
                    raise
            self.term.line(c.username or c.callsign)
            if self.fbb_login:
                time.sleep(0.25)
            else:
                self.term.until(c.password_prompt, "password prompt")
            self.term.line(c.password)
            self.term.login_response = True
            if c.via_node:
                if self.fbb_login:
                    time.sleep(0.25)
                else:
                    self.term.trace("session", "Waiting for node prompt")
                    banner = self.term.until(
                        r"(?:" + c.node_prompt + r"|(?:^|\n)Connected to[^\n]*\s*$)",
                        "node prompt or connection banner",
                        reject_pattern=c.password_prompt,
                    )
                    if not re.search(c.node_prompt, banner, re.I | re.M):
                        # LinBPQ prints "Connected to ... Telnet." and waits for a command.
                        self.term.line(c.bbs_command)
                        self.term.trace("session", "BBS command sent after banner; waiting for BBS prompt")
                        welcome = self.term.until(c.bbs_prompt, "BBS prompt")
                        self.welcome = welcome
                        match = re.search(r"^de ([A-Za-z0-9-]+)>", welcome, re.I | re.M)
                        self.bbs_name = match.group(1) if match else ""
                        self.term.login_response = False
                        self.term.authenticated = True
                        self.term.trace("session", "BBS session ready")
                        return self
                self.term.line(c.bbs_command)
                self.term.trace("session", "BBS command sent; waiting for BBS prompt")
            else:
                self.term.trace("session", "Waiting for direct BBS prompt")
            welcome = self.term.until(c.bbs_prompt, "BBS prompt")
            self.welcome = welcome
            match = re.search(r"^de ([A-Za-z0-9-]+)>", welcome, re.I | re.M)
            self.bbs_name = match.group(1) if match else ""
            self.term.login_response = False
            self.term.authenticated = True
            self.term.trace("session", "BBS session ready")
            return self
        except Exception:
            if self.sock:
                self.sock.close()
            raise

    def quit(self):
        try:
            if self.sock:
                try:
                    self.term.line("B")
                except Exception:
                    pass
                self.term.trace("session", "Sent BBS disconnect (B)")
        finally:
            if self.sock:
                try:
                    self.sock.close()
                except Exception:
                    pass
                self.sock = None

    def disconnect(self):
        self.quit()

    def __exit__(self, *_):
        self.quit()

    def command(self, command):
        self.term.line(command)
        result = ""
        while True:
            part = self.term.until(
                r"(?:" + self.config.page_prompt + r"|" + self.config.bbs_prompt + r")"
            )
            result += part
            if re.search(self.config.page_prompt, part, re.I | re.M):
                self.term.line("")
            else:
                return result

    def mine(self):
        return parse_list(self.command(self.config.list_command))

    def bulletins(self, since_number=0):
        cmd = (self.config.bulletin_command or "LB").strip()
        since_tpl = (getattr(self.config, "bulletin_since_command", "") or "").strip()
        if since_number and int(since_number) > 0 and since_tpl:
            since_cmd = since_tpl.format(number=int(since_number))
            try:
                return parse_list(self.command(since_cmd))
            except BpqError:
                return parse_list(self.command(cmd))
        return parse_list(self.command(cmd))

    def traffic(self):
        return parse_list(self.command("LT"))

    def read(self, number):
        result = self.command(self.config.read_command.format(number=int(number)))
        return parse_message(result)

    def send(self, kind, to, subject, body):
        if kind not in ("P", "B", "T"):
            raise ValueError("Invalid message type")
        if any(
            line.strip().casefold() == self.config.end_message.strip().casefold() or "\x1a" in line
            for line in body.splitlines()
        ):
            raise ValueError("Body contains a BBS end-of-message marker")
        self.term.line(self.config.send_command.format(kind=kind, to=to))
        self.term.until(self.config.title_prompt, "title prompt")
        self.term.line(subject, private=True)
        self.term.until(self.config.body_prompt, "message text prompt")
        for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            self.term.line(line, private=True)
            time.sleep(0.25)
        self.term.line(self.config.end_message)
        result = self.term.until(self.config.bbs_prompt)
        match = re.search(self.config.send_ack, result, re.I | re.M)
        if not match:
            raise BpqError("Send not confirmed by BBS; check the BBS before retrying")
        return int(match.group("number")), result

    def kill(self, number):
        result = self.command(self.config.kill_command.format(number=int(number)))
        if not re.search(self.config.kill_ack.replace("{number}", str(int(number))), result, re.I | re.M):
            raise BpqError("Deletion not confirmed by BBS")


class Connection:
    """Reuse one authenticated session across sequential mail operations."""

    def __init__(self):
        self.session = None
        self.connected_at = 0

    def close(self):
        if self.session is not None:
            try:
                self.session.__exit__(None, None, None)
            finally:
                self.session = None

    @staticmethod
    def identity(config):
        return (
            config.host, config.port, config.callsign, config.username,
            config.password, config.via_node, config.bbs_command,
        )

    def take(self, config):
        """Transfer an idle authenticated session to another mail transport."""
        if not self.session or self.identity(self.session.config) != self.identity(config) or not self.alive():
            self.close()
            return None
        session, self.session = self.session, None
        return session

    def alive(self):
        if self.session is None or self.session.sock is None:
            return False
        try:
            sock = self.session.sock
            readable, _, _ = select.select([sock], [], [], 0)
            return not readable or bool(sock.recv(1, socket.MSG_PEEK))
        except OSError:
            return False

    @contextmanager
    def use(self, config):
        if self.session is not None and (
            self.identity(self.session.config) != self.identity(config) or not self.alive()
        ):
            self.close()
        if self.session is None:
            session = Session(replace(config))
            session.__enter__()
            self.session = session
            self.connected_at = time.monotonic()
        else:
            self.session.config = replace(config)
            self.session.term.debug = config.debug
            self.session.term.timeout = config.timeout
            self.session.term.trace("session", "Reusing BBS session")
        try:
            yield self.session
        except Exception:
            self.close()
            raise


def parse_list(text):
    prefix = re.compile(r"^\s*(\d+)\s+(\d\d-[A-Za-z]{3})\s+([PBT])(\S)\s+(\d+) (.*)$")
    rows = []
    for line in text.splitlines():
        match = prefix.match(line)
        if not match:
            if re.match(r"^\s*\d+\s+\d\d-[A-Za-z]{3}\b", line):
                raise BpqError(f"Unrecognized BBS listing row: {line}")
            continue
        n, date, kind, status, size, tail = match.groups()
        if tail.startswith(" " * 15):
            to = ""
            fields = tail[15:].strip().split(None, 1)
        else:
            fields = re.fullmatch(r"(\S+(?:\s+@\S+)?)\s+(\S+)\s+(.+)", tail.strip())
            if not fields:
                raise BpqError(f"Unrecognized BBS listing row: {line}")
            to, sender, subject = fields.groups()
            fields = [sender, subject]
        if len(fields) != 2:
            raise BpqError(f"Unrecognized BBS listing row: {line}")
        sender, subject = fields
        rows.append(dict(
            number=int(n), date=date, kind=kind, status=status,
            size=int(size), to=to, sender=sender, subject=subject,
        ))
    return rows


def parse_message(text):
    match = re.search(
        r"^From: (.*?)\nTo: (.*?)\nType/Status: (.*?)\nDate/Time: (.*?)\nBid: (.*?)\nTitle: (.*?)\n\n(.*?)\n*\[End of Message #\d+ from .*?\]",
        text,
        re.M | re.S,
    )
    if not match:
        raise BpqError("Could not read message or BBS denied access")
    sender, to, status, date, bid, subject, body = match.groups()
    kind = status[:1] if status else "P"
    flag = status[1:2] if len(status) > 1 else ""
    return dict(
        sender=sender, to=to, kind=kind, status=flag,
        date=date, bid=bid, subject=subject, body=body,
    )

