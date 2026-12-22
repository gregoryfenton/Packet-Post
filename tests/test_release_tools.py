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
        cfg = Config(callsign="M0ODZ", password="secret", b2f_target="GB7ODZ")
        with patch("pmmlinux.connection_tests.Session") as session:
            session.return_value.__enter__.side_effect = [RuntimeError("bad secret"),
                                                          type("BBS", (), {"bbs_name": "GB7ODZ"})()]
            results = run_connection_tests(cfg)
        self.assertFalse(results[0][1])
        self.assertNotIn("secret", results[0][2])
        self.assertTrue(results[1][1])
        self.assertEqual(len(results), 2)
