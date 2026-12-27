import tempfile
import unittest
from pathlib import Path

from pmmlinux.b2f import _poll_journal_updates


class JournalTruncatedPollTests(unittest.TestCase):
    def test_truncated_journal_does_not_crash_or_emit(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "journal.json"
            journal.write_text("{\"inbound\": [{\"mid\": \"M1\"", encoding="utf-8")
            inbound = []
            statuses = []
            emitted_in = set()
            emitted_st = {}
            _poll_journal_updates(
                journal,
                emitted_in,
                emitted_st,
                inbound.append,
                lambda mid, st: statuses.append((mid, st)),
            )
            self.assertEqual(inbound, [])
            self.assertEqual(statuses, [])


if __name__ == "__main__":
    unittest.main()
