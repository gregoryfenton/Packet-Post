from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from pmmlinux.attachment_mail import build_message, fetch_mail, parse_mail, send_mail
from pmmlinux.bpq import Config
from pmmlinux.store import Store


class AttachmentTests(unittest.TestCase):
    def test_mime_round_trip(self):
        msg, address = build_message("M0ODZ", "P", "G4GBA@GB7MXM", "Test", "Hello", [("map.bin", b"\x00\xff")])
        parsed = parse_mail(msg.as_bytes())
        self.assertEqual(address, "G4GBA@GB7MXM")
        self.assertEqual(parsed["files"], [("map.bin", b"\x00\xff")])
        self.assertEqual(parsed["body"].strip(), "Hello")

    @patch("pmmlinux.attachment_mail.smtplib.SMTP")
    def test_smtp_marks_only_payload_attempt(self, smtp_class):
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.mail.return_value = (250, b"OK")
        smtp.rcpt.return_value = (250, b"OK")
        smtp.data.return_value = (250, b"OK")
        events = []
        smtp.data.side_effect = lambda payload: (events.append("data") or (250, b"OK"))
        send_mail(Config(callsign="M0ODZ", password="test"), "P", "G4ABC", "Hi", "Body",
                  [("a.bin", b"abc")], lambda: events.append("attempt"))
        self.assertEqual(events, ["attempt", "data"])
        smtp.login.assert_called_once_with("M0ODZ", "test", initial_response_ok=False)

    @patch("pmmlinux.attachment_mail.poplib.POP3")
    def test_pop_skips_seen_and_never_deletes(self, pop_class):
        msg, _ = build_message("G4ABC", "P", "M0ODZ", "Hi", "Body", [("a.bin", b"abc")])
        pop = pop_class.return_value
        pop.uidl.return_value = (b"+OK", [b"1 old", b"2 new"], 0)
        pop.list.return_value = b"+OK 2 500"
        pop.retr.return_value = (b"+OK", msg.as_bytes().splitlines(), 500)
        result = fetch_mail(Config(callsign="M0ODZ"), {"old"})
        self.assertEqual(result[0][0], "new")
        self.assertEqual(result[0][1]["files"], [("a.bin", b"abc")])
        pop.retr.assert_called_once_with(2)
        pop.dele.assert_not_called()
        pop.quit.assert_called_once()

    def test_attachment_storage_and_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "mail.db")
            try:
                mid = store.add(folder="Trash")
                store.set_attachments(mid, [("a.bin", b"abc")])
                self.assertEqual(store.attachments(mid)[0]["data"], b"abc")
                store.empty_trash()
                self.assertFalse(store.attachments(mid))
                store.mark_pop("node", "uid")
                self.assertEqual(store.seen_pop("node"), {"uid"})
            finally:
                store.close()
