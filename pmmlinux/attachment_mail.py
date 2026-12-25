"""Optional LinBPQ SMTP/POP3 attachment transport."""
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr
import poplib
import re
import smtplib


def validate_files(files, limit_mb):
    if sum(len(data) for _, data in files) > limit_mb * 1024 * 1024:
        raise ValueError("Total attachments exceed the configured size limit.")
    for name, _ in files:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,49}", name):
            raise ValueError("Use attachment names up to 50 characters with letters, numbers, spaces, dots, underscores, hyphens or parentheses.")


def build_message(callsign, kind, destination, subject, body, files):
    address = {"P": "", "B": "bull/", "T": "nts/"}[kind] + destination
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = callsign
    msg["To"] = address
    msg["Subject"] = subject
    msg.set_content(body)
    for name, data in files:
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return msg, address


def send_mail(config, kind, destination, subject, body, files, on_data):
    """Call on_data immediately before transmitting the message payload."""
    validate_files(files, config.attachment_limit_mb)
    msg, address = build_message(config.callsign, kind, destination, subject, body, files)
    with smtplib.SMTP(config.host, config.attachment_smtp_port, timeout=config.timeout) as smtp:
        smtp.ehlo_or_helo_if_needed()
        # BPQ's AUTH LOGIN expects the username after its first challenge.
        smtp.login(config.callsign, config.password, initial_response_ok=False)
        code, response = smtp.mail(config.callsign)
        if code != 250:
            raise smtplib.SMTPSenderRefused(code, response, config.callsign)
        code, response = smtp.rcpt(address)
        if code not in (250, 251):
            raise smtplib.SMTPRecipientsRefused({address: (code, response)})
        on_data()
        code, response = smtp.data(msg.as_bytes())
        if code != 250:
            raise smtplib.SMTPDataError(code, response)


def parse_mail(raw):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    body = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    text = body.get_content() if body and body.get_content_maintype() == "text" else ""
    files = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name or part.get_content_disposition() == "attachment":
            name = (name or "attachment.bin").replace("\\", "/").split("/")[-1]
            if name in ("", ".", ".."):
                name = "attachment.bin"
            files.append((name, part.get_payload(decode=True) or b""))
    return {"sender": parseaddr(str(msg.get("From", "")))[1],
            "recipient": parseaddr(str(msg.get("To", "")))[1],
            "subject": str(msg.get("Subject", "")), "date": str(msg.get("Date", "")),
            "body": text, "files": files}


def fetch_mail(config, seen):
    """Read new POP messages without issuing DELE or changing the mailbox."""
    client = poplib.POP3(config.host, config.attachment_pop_port, timeout=config.timeout)
    try:
        client.user(config.callsign)
        client.pass_(config.password)
        _, entries, _ = client.uidl()
        result = []
        for entry in entries:
            number, uid = entry.decode("ascii", "replace").split(None, 1)
            if uid in seen:
                continue
            listing = client.list(int(number))
            raw_listing = listing[1] if isinstance(listing, tuple) else listing
            if isinstance(raw_listing, (list, tuple)):
                raw_listing = raw_listing[0] if raw_listing else b""
            parts = raw_listing.decode("ascii", "replace").split()
            if parts and int(parts[-1]) > config.attachment_limit_mb * 1024 * 1024 * 2 + 65536:
                raise ValueError(f"POP3 message {number} exceeds the attachment size limit")
            _, lines, _ = client.retr(int(number))
            parsed = parse_mail(b"\r\n".join(lines) + b"\r\n")
            if sum(len(data) for _, data in parsed["files"]) > config.attachment_limit_mb * 1024 * 1024:
                raise ValueError(f"POP3 message {number} exceeds the attachment size limit")
            result.append((uid, parsed))
        return result
    finally:
        try:
            client.quit()
        except (OSError, poplib.error_proto):
            client.close()
