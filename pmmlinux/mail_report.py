"""A compact report for a send, receive or combined mail operation."""
from dataclasses import dataclass, field


@dataclass
class MailReport:
    outgoing: set = field(default_factory=set)
    deferred: set = field(default_factory=set)
    text_received: int = 0
    attachment_received: int = 0
    b2f_received: int = 0
    skipped: int = 0
    errors: list = field(default_factory=list)

    def summary(self, get_message):
        sent = queued = unconfirmed = 0
        for mail_id in self.outgoing:
            row = get_message(mail_id)
            if not row:
                continue
            if row["folder"] == "Sent":
                sent += 1
            elif row["state"] == "Unconfirmed" or row["state"] == "Sending":
                unconfirmed += 1
            elif row["state"] == "Queued" and mail_id not in self.deferred:
                queued += 1
        lines = [f"Sent: {sent}", f"Received via terminal: {self.text_received}",
                 f"Received via B2F: {self.b2f_received}", f"Received via POP3: {self.attachment_received}",
                 f"Skipped existing: {self.skipped}", f"Deferred: {len(self.deferred)}",
                 f"Still queued: {queued}", f"Unconfirmed: {unconfirmed}"]
        if self.errors:
            lines.extend(["", "Problems", *self.errors])
        return "\n".join(lines)
