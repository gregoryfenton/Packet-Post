import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from pmmlinux import consolelog
from pmmlinux.app import App, node_id, validate_connection_settings
from pmmlinux.bpq import Config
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
        self.app.import_b2f_messages("node", [{
            "mid": "ABC",
            "kind": "P",
            "sender": "M0ODZ",
            "recipient": "M0ODZ",
            "subject": "Self test",
            "body": "complete",
            "date": "2026-12-26T12:00:00Z",
            "files": [("a", b"x")],
        }])
        sent = self.store.get(mid)
        self.assertEqual(sent["folder"], "Sent")
        self.assertEqual(sent["body"], "original")
        self.assertEqual(self.store.attachments(mid), [])
        inbox = self.store.list("Inbox")
        self.assertEqual(len(inbox), 1)
        self.assertEqual(inbox[0]["bid"], "ABC")
        self.assertEqual(inbox[0]["body"], "complete")
        self.assertEqual(self.store.attachments(inbox[0]["id"])[0]["data"], b"x")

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

    def test_duplicate_name_contacts_use_record_id(self):
        self.store.save_record("contacts", name="Alex", address="G1ABC", notes="first")
        self.store.save_record("contacts", name="Alex", address="G2DEF", notes="second")
        rows = {r["address"]: dict(r) for r in self.store.records("contacts")}
        self.assertEqual(len(rows), 2)
        with self.assertRaises(ValueError):
            self.store.save_record("contacts", original_name="Alex", name="Alex", address="G1ABC", notes="bad")
        with self.assertRaises(ValueError):
            self.store.remove_record("contacts", "Alex")
        self.store.save_record("contacts", record_id=rows["G1ABC"]["id"], name="Alex", address="G1ABC", notes="edited")
        after_edit = {r["address"]: r["notes"] for r in self.store.records("contacts")}
        self.assertEqual(after_edit, {"G1ABC": "edited", "G2DEF": "second"})
        self.store.remove_record("contacts", record_id=rows["G1ABC"]["id"])
        after_remove = [r["address"] for r in self.store.records("contacts")]
        self.assertEqual(after_remove, ["G2DEF"])

    def test_startup_recovery_logs_after_consolelog_configure(self):
        directory = self.root / "b2f-recovery" / "exchange-startup"
        directory.mkdir(parents=True)
        (directory / "meta.json").write_text(json.dumps({"node": "node", "outgoing": []}))
        (directory / "journal.json").write_text(json.dumps({
            "status": {},
            "inbound": [{
                "mid": "START1", "kind": "P", "sender": "G4ABC", "recipient": "M0ODZ",
                "subject": "Recovered", "body": "Hello", "date": "today", "files": [],
            }],
        }))
        order = []
        orig_configure = consolelog.configure
        orig_recover = App.recover_b2f
        def track_configure():
            order.append("configure")
            return orig_configure()
        def track_recover(self_app):
            order.append("recover")
            return orig_recover(self_app)
        class StopInit(Exception):
            pass
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}), \
             patch("pmmlinux.app.consolelog.configure", side_effect=track_configure), \
             patch.object(App, "recover_b2f", autospec=True, side_effect=track_recover), \
             patch("pmmlinux.app.Connection", side_effect=StopInit):
            with self.assertRaises(StopInit):
                App(MagicMock(), self.store)
            log_text = consolelog.tail(consolelog.log_path)
        for handler in list(consolelog.logger.handlers):
            consolelog.logger.removeHandler(handler)
            handler.close()
        self.assertEqual(order, ["configure", "recover"])
        self.assertIn("B2F import: added", log_text)
        self.assertIn("START1", log_text)

    def test_settings_validation_strips_host_and_checks_fbb_port(self):
        base = {
            "host": "  Node.Example.ORG  ",
            "port": "8010",
            "callsign": " m0odz ",
            "username": " greg ",
            "bbs_command": " BBS ",
            "password": "secret",
            "timeout": "20",
        }
        cleaned = validate_connection_settings(base, b2f_target="GB7ODZ", b2f_port=8011)
        self.assertEqual(cleaned["host"], "Node.Example.ORG")
        self.assertEqual(cleaned["callsign"], "m0odz")
        self.assertEqual(cleaned["username"], "greg")
        self.assertEqual(cleaned["bbs_command"], "BBS")
        self.assertEqual(cleaned["port"], 8010)
        with self.assertRaisesRegex(ValueError, "different"):
            validate_connection_settings({**base, "port": "8011"}, b2f_target="GB7ODZ", b2f_port=8011)
        allowed = validate_connection_settings({**base, "port": "8011"}, b2f_target="", b2f_port=8011)
        self.assertEqual(allowed["port"], 8011)
        self.assertEqual(
            node_id(Config(host="  Node.Example.ORG  ", port=8010, callsign=" m0odz ")),
            "node.example.org:8010/M0ODZ",
        )

    def test_purge_all_mail_preserves_settings_and_records(self):
        self.store.save_settings({"callsign": "M0ODZ", "host": "node.example.org"})
        self.store.save_record("contacts", name="Station", address="G1ABC", notes="Keep")
        self.store.save_record("templates", name="Net", body="Template body")
        self.store.save_record("profiles", name="Home", config="{}")
        m1 = self.store.add(folder="Inbox", node="node", bid="B1", subject="In", b2f_complete=1)
        m2 = self.store.add(folder="Sent", node="node", bid="B2", subject="Out")
        self.store.set_attachments(m1, [("a.bin", b"123")])
        self.store.set_attachments(m2, [("b.bin", b"456")])
        self.store.save_mail_report({"outgoing": [m2]})
        self.store.mark_pop("node", "uid-1")

        counts = self.store.purge_all_mail(include_seen=False)
        self.assertEqual(counts, {"mail": 2, "attachments": 2, "mail_reports": 1, "pop_seen": 0})
        self.assertEqual(self.store.list("Inbox"), [])
        self.assertEqual(self.store.list("Sent"), [])
        self.assertEqual(self.store.attachment_ids(), set())
        self.assertIsNone(self.store.latest_mail_report())
        self.assertEqual(self.store.seen_pop("node"), {"uid-1"})
        self.assertEqual(self.store.known_bids("node"), set())
        self.assertEqual(self.store.settings()["callsign"], "M0ODZ")
        self.assertEqual([r["address"] for r in self.store.records("contacts")], ["G1ABC"])
        self.assertEqual([r["name"] for r in self.store.records("templates")], ["Net"])
        self.assertEqual([r["name"] for r in self.store.records("profiles")], ["Home"])

        # Clearing seen tracking removes pop_seen rows as well.
        counts_with_seen = self.store.purge_all_mail(include_seen=True)
        self.assertEqual(counts_with_seen, {"mail": 0, "attachments": 0, "mail_reports": 0, "pop_seen": 1})
        self.assertEqual(self.store.seen_pop("node"), set())
        self.assertEqual(self.store.settings()["callsign"], "M0ODZ")

    def test_purge_all_mail_sqlite_error_shows_dialog(self):
        import sqlite3
        from unittest.mock import patch
        self.store.add(folder="Inbox", subject="Keep on error")
        self.app.busy = False
        self.app.root = None
        self.app.status = MagicMock()
        with patch("tkinter.messagebox.askyesno", side_effect=[True, True]), \
             patch("tkinter.messagebox.askyesnocancel", return_value=False), \
             patch("tkinter.messagebox.showerror") as err_mock, \
             patch.object(self.store, "purge_all_mail", side_effect=sqlite3.OperationalError("database is locked")):
            self.app.purge_all_mail()
        self.assertEqual(len(self.store.list("Inbox")), 1)
        err_mock.assert_called_once()
        self.assertIn("database is locked", self.app.status.set.call_args.args[0])

    def test_purge_all_mail_guard_when_busy(self):
        self.store.add(folder="Inbox", subject="Keep while busy")
        self.app.busy = True
        self.app.status = MagicMock()
        self.app.purge_all_mail()
        self.assertEqual(len(self.store.list("Inbox")), 1)
        self.assertIn("wait", self.app.status.set.call_args.args[0].lower())
