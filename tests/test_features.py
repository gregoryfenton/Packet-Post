from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
import os
from types import SimpleNamespace
from unittest.mock import patch

from pmmlinux.bpq import Config
from pmmlinux.features import (export_mail, format_ics213, format_ics309, format_nts,
                               import_mail, nts_check, thread_subject)
from pmmlinux.store import Store
from pmmlinux.features_ui import FeatureMixin
from pmmlinux import consolelog
from pmmlinux.bpq import Terminal
import contextlib
import io
from pmmlinux.whitepages import parse_white_pages, validate_wp_settings, wp_command


class FeatureTests(unittest.TestCase):
    def test_startup_check_is_independent_of_periodic_polling(self):
        app = SimpleNamespace(closing=False, busy=False, config=Config(callsign="M0ODZ", auto_poll=False),
                              sync=unittest.mock.Mock())
        FeatureMixin.startup_check(app)
        app.sync.assert_called_once_with()
        self.assertTrue(app.background)
        app.sync.reset_mock()
        app.config.check_at_startup = False
        FeatureMixin.startup_check(app)
        app.sync.assert_not_called()
        app.config.check_at_startup = True
        app.config.callsign = ""
        FeatureMixin.startup_check(app)
        app.sync.assert_not_called()

    def test_console_log_redaction_and_tail(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"XDG_STATE_HOME": d}):
            path = consolelog.configure()
            consolelog.record("Receive: started")
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                Terminal(None, 1, debug=True, password="secret123").trace("RX", "Hello secret123")
            text = consolelog.tail(path)
            self.assertIn("Receive: started", text)
            self.assertIn("[redacted]", text)
            self.assertNotIn("secret123", text)
            self.assertNotIn("secret123", output.getvalue())
            for handler in list(consolelog.logger.handlers):
                consolelog.logger.removeHandler(handler)
                handler.close()

    def test_custom_white_pages_dialogue(self):
        config = Config(wp_call_command="WP {query}",
                        wp_pattern=r"(?P<call>[^|]+)\|(?P<home>[^|]*)\|(?P<name>[^|]*)\|(?P<postal>[^|]*)\|(?P<qth>.*)")
        self.assertEqual(wp_command("Callsign", "g4*", config), "WP G4*")
        rows = parse_white_pages("G4ABC|GB7ODZ|Greg||Salem, OR", config.wp_pattern)
        self.assertEqual(rows[0]["qth"], "Salem, OR")
        self.assertEqual(rows[0]["postal"], "")
        validate_wp_settings(config.wp_pattern, {"call": config.wp_call_command})
        with self.assertRaises(ValueError):
            validate_wp_settings("(.*)", {"call": "I {query}"})
        with self.assertRaises(ValueError):
            validate_wp_settings(config.wp_pattern, {"call": "I {wrong}"})

    def test_next_check_countdown(self):
        app = SimpleNamespace(config=Config(auto_poll=True), next_poll=1600)
        with patch("pmmlinux.features_ui.time.monotonic", return_value=1000):
            self.assertEqual(FeatureMixin.next_check_text(app), "Next check in 10:00")
        with patch("pmmlinux.features_ui.time.monotonic", return_value=1001):
            self.assertEqual(FeatureMixin.next_check_text(app), "Next check in 09:59")
        with patch("pmmlinux.features_ui.time.monotonic", return_value=1700):
            self.assertEqual(FeatureMixin.next_check_text(app), "Next check in 00:00")
        app.config.auto_poll = False
        self.assertEqual(FeatureMixin.next_check_text(app), "")

    def test_white_pages_empty_fields_and_qth(self):
        rows = parse_white_pages(
            "M0ODZ  GB7ODZ.#18.GBR.EURO Greg  Easington Lane, IO94gt\r\n"
            "NA7KR  NA7KR.#WOR.OR.USA.NOAM   Salem, OR\r\n"
            "PI8ZTM  PI8ZTM.#ZH1.NLD.EURO Den  Haag\r\n"
            "G4ABC   Alex 12345 Some Place\r\n"
        )
        self.assertEqual(rows[0]["name"], "Greg")
        self.assertEqual(rows[0]["postal"], "")
        self.assertEqual(rows[0]["qth"], "Easington Lane, IO94gt")
        self.assertEqual(rows[1]["name"], "")
        self.assertEqual(rows[1]["postal"], "")
        self.assertEqual(rows[1]["qth"], "Salem, OR")
        self.assertEqual(rows[2]["qth"], "Haag")
        self.assertEqual(rows[3]["home"], "")
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "mail.db")
            try:
                store.import_white_pages([{**rows[1], "name": "Salem,", "postal": "OR", "qth": ""}])
                self.assertEqual(store.import_white_pages([rows[1]], update_details=True), (0, 1, 0))
                contact = store.records("contacts")[0]
                self.assertEqual(contact["name"], "NA7KR")
                self.assertEqual(contact["notes"], "Salem, OR")
            finally:
                store.close()

    def test_forms_and_threads(self):
        self.assertEqual(thread_subject("Re: Fwd: Weather report"), "weather report")
        self.assertEqual(nts_check("ARL FORTY SIX X HELLO", True), "ARL 5")
        text = format_nts({"Number": "12", "Text": "HELLO WORLD", "ARL": True})
        self.assertIn("ARL 2", text)
        self.assertIn("ICS 213 GENERAL MESSAGE", format_ics213({"Message": "Hello"}))
        log = format_ics309("Exercise", "Morning", "G1ABC", "Operator",
                            [{"date": "Today", "sender": "A", "recipient": "B", "subject": "Hi"}])
        self.assertIn("Today | A | B | Hi", log)

    def test_search_archive_records_and_exports(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            store = Store(root / "mail.db")
            try:
                id = store.add(folder="Inbox", kind="B", sender="G1ABC", recipient="ALL",
                               subject="Weather", body="Rain later", unread=1, flagged=1,
                               stored_at="2000-01-01T00:00:00+00:00")
                self.assertEqual(store.search("Inbox", "rain", "B", True, True)[0]["id"], id)
                self.assertEqual(store.search("Inbox", "snow"), [])
                store.save_record("contacts", name="Station", address="G1ABC", notes="Local")
                store.save_record("templates", name="Report", body="Weather report")
                store.save_record("profiles", name="Home", config="{}")
                self.assertEqual(store.records("contacts")[0]["address"], "G1ABC")
                store.log("Receive", "Completed")
                self.assertEqual(store.history()[0]["operation"], "Receive")
                self.assertEqual(store.archive_before(datetime.now(timezone.utc).isoformat()), 1)
                self.assertEqual(store.get(id)["folder"], "Archive")
                for fmt in ("json", "csv", "txt"):
                    path = root / ("mail." + fmt)
                    export_mail(store.list("Archive"), path, fmt)
                    self.assertIn("Rain later", path.read_text())
                    if fmt != "txt":
                        imported = import_mail(path)
                        self.assertEqual(imported[0]["body"], "Rain later")
                        self.assertEqual(imported[0]["folder"], "Archive")
                store.restore(id)
                self.assertEqual(store.get(id)["folder"], "Inbox")
                store.trash(id)
                self.assertEqual(store.empty_trash(), 1)
            finally:
                store.close()

    def test_existing_database_migration(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE mail (id INTEGER PRIMARY KEY, folder TEXT NOT NULL, node TEXT NOT NULL DEFAULT '', number INTEGER, bid TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'P', sender TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', date TEXT NOT NULL DEFAULT '', unread INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '', previous_folder TEXT NOT NULL DEFAULT '')")
            db.execute("INSERT INTO mail(folder,subject,state) VALUES ('Outbox','Old','Sending')")
            db.commit()
            db.close()
            store = Store(path)
            try:
                row = store.list("Outbox")[0]
                self.assertEqual(row["state"], "Unconfirmed")
                self.assertTrue(row["stored_at"])
                self.assertEqual(row["flagged"], 0)
                self.assertEqual(Config(**store.settings()).poll_minutes, 15)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
