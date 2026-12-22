import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from pmmlinux.app import App
from pmmlinux.mail_report import MailReport
from pmmlinux.store import Store
from pmmlinux.whitepages import parse_white_pages


class RecoveryEdgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "mail.sqlite3")
        self.app = App.__new__(App)
        self.app.store = self.store

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_invalid_backup_leaves_live_data_unchanged(self):
        mid = self.store.add(folder="Inbox", subject="Keep")
        backup = self.root / "bad.sqlite3"
        self.store.backup(backup)
        with sqlite3.connect(backup) as db:
            db.execute("INSERT INTO settings VALUES (?,?)", ("future_setting", "true"))
        with self.assertRaises(ValueError):
            self.store.restore_backup(backup)
        self.assertEqual(self.store.get(mid)["subject"], "Keep")

    def test_partial_journal_is_quarantined(self):
        directory = self.root / "b2f-recovery" / "exchange-partial"
        directory.mkdir(parents=True)
        (directory / "meta.json").write_text("{}")
        (directory / "journal.json").write_text('{"status": {}, "inbound": []}')
        self.app.recover_b2f()
        quarantined = list((directory.parent / "quarantine").iterdir())
        self.assertEqual(len(quarantined), 1)
        self.assertTrue((quarantined[0] / "journal.json").exists())

    def test_unmatched_outgoing_preserves_journal(self):
        directory = self.root / "b2f-recovery" / "exchange-mismatch"
        directory.mkdir(parents=True)
        (directory / "meta.json").write_text(json.dumps({"node": "node", "outgoing": [{"id": 99, "mid": "ABC"}]}))
        (directory / "journal.json").write_text(json.dumps({"status": {"ABC": "sent"}, "inbound": []}))
        self.app.recover_b2f()
        self.assertEqual(len(list((directory.parent / "quarantine").iterdir())), 1)

    def test_sent_bid_is_not_imported_twice(self):
        mid = self.store.add(folder="Sent", node="node", bid="ABC", body="original")
        self.app.import_b2f_messages("node", [{"mid": "ABC", "body": "complete", "files": [("a", b"x")]}])
        self.assertEqual(self.store.get(mid)["folder"], "Sent")
        self.assertEqual(self.store.get(mid)["body"], "complete")
        self.assertFalse(self.store.list("Inbox"))

    def test_report_tracks_reconciliation(self):
        mid = self.store.add(folder="Outbox", state="Unconfirmed")
        report = MailReport(outgoing={mid})
        self.store.save_mail_report(report.to_dict())
        self.store.update(mid, folder="Sent", state="Sent")
        _, details = self.store.latest_mail_report()
        text = MailReport.from_dict(details).summary(self.store.get)
        self.assertIn("Sent: 1", text)
        self.assertIn("Unconfirmed: 0", text)

    def test_record_rename_collision_preserves_both(self):
        self.store.save_record("templates", name="A", body="one")
        self.store.save_record("templates", name="B", body="two")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_record("templates", original_name="A", name="B", body="changed")
        self.assertEqual([r["body"] for r in self.store.records("templates")], ["one", "two"])

    def test_white_pages_single_separator_and_special_call(self):
        rows = parse_white_pages("SPECIAL GB7ODZ Greg 12345 Salem, OR")
        self.assertEqual(rows[0]["call"], "SPECIAL")
        self.assertEqual(rows[0]["qth"], "Salem, OR")
