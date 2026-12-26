from pathlib import Path
import unittest
from unittest.mock import patch

from pmmlinux.bpq import Config
from pmmlinux.connection_tests import test_connections as run_connection_tests
from pmmlinux.mail_report import MailReport


class ReleaseToolsTests(unittest.TestCase):
    def test_summary_distinguishes_deferred_and_unconfirmed(self):
        rows = {1: {"folder": "Sent", "state": "Sent"},
                2: {"folder": "Outbox", "state": "Queued"},
                3: {"folder": "Outbox", "state": "Unconfirmed"},
                4: {"folder": "Outbox", "state": "Queued"}}
        report = MailReport(outgoing=set(rows), deferred={2}, b2f_received=3)
        text = report.summary(rows.get)
        for line in ("Sent: 1", "Deferred: 1", "Still queued: 1", "Unconfirmed: 1", "Received via B2F: 3"):
            self.assertIn(line, text)

    def test_connection_tests_continue_and_hide_password(self):
        cfg = Config(callsign="M0ODZ", password="Secret", b2f_target="GB7ODZ")
        with patch("pmmlinux.connection_tests.Session") as session:
            session.return_value.__enter__.side_effect = [RuntimeError("bad secret and Secret"),
                                                          type("BBS", (), {"bbs_name": "GB7ODZ"})()]
            results = run_connection_tests(cfg)
        self.assertFalse(results[0][1])
        self.assertNotIn("secret", results[0][2].lower())
        self.assertIn("[redacted]", results[0][2])
        self.assertTrue(results[1][1])
        self.assertEqual(len(results), 2)

    def test_packaging_excludes_bak_files(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn("*.bak*", (root / ".gitignore").read_text(encoding="utf-8"))
        self.assertIn("*.bak*", (root / "build-deb.sh").read_text(encoding="utf-8"))
        self.assertIn("--exclude='*.bak*'", (root / "deploy.sh").read_text(encoding="utf-8"))

    def test_no_bak_files_in_package(self):
        pkg_dir = Path(__file__).resolve().parents[1] / "pmmlinux"
        bak_files = sorted(str(p.relative_to(pkg_dir.parent)) for p in pkg_dir.rglob("*.bak*"))
        self.assertEqual(bak_files, [], f"Unexpected backup files in pmmlinux/: {bak_files}")
