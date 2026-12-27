import tempfile
import unittest
from pathlib import Path

from pmmlinux.store import Store


class StoreUpdateNoopTests(unittest.TestCase):
    def test_update_with_no_fields_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "mail.db")
            mail_id = store.add(
                kind="P",
                folder="Drafts",
                sender="M0ODZ",
                recipient="G4WQG",
                subject="Test",
                body="Body",
                node="local",
                bid="BID123",
            )
            before = dict(store.get(mail_id))
            store.update(mail_id)
            after = dict(store.get(mail_id))
            self.assertEqual(before, after)
            store.close()


if __name__ == "__main__":
    unittest.main()
