import json
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from pmmlinux import b2f
from pmmlinux.app import App
from pmmlinux.attachment_mail import build_message, fetch_mail
from pmmlinux.bpq import BpqError, Config
from pmmlinux.store import Store


class FakeTree:
    def __init__(self, initial=()):
        self.items = {}
        self.order = []
        self._selection = ()
        self._focus = ""
        self._yview = (0.25, 0.75)
        self.delete_calls = 0
        self.insert_calls = 0
        for iid, values in initial:
            self.items[iid] = {"values": values, "tags": ()}
            self.order.append(iid)

    def get_children(self, parent=""):
        return list(self.order)

    def exists(self, iid):
        return iid in self.items

    def insert(self, parent, index, iid=None, text="", tags=(), values=(), open=True):
        self.insert_calls += 1
        self.items[iid] = {"values": values, "tags": tags, "text": text}
        if index == 0:
            self.order.insert(0, iid)
        else:
            self.order.append(iid)
        return iid

    def item(self, iid, **kwargs):
        self.items[iid].update(kwargs)

    def delete(self, *iids):
        self.delete_calls += 1
        for iid in iids:
            self.items.pop(iid, None)
            if iid in self.order:
                self.order.remove(iid)

    def selection(self):
        return self._selection

    def selection_set(self, items):
        self._selection = tuple(items) if isinstance(items, (list, tuple)) else (items,)

    def focus(self, item=None):
        if item is None:
            return self._focus
        self._focus = item
        return self._focus

    def yview(self):
        return self._yview

    def yview_moveto(self, pos):
        self._yview = (pos, pos + 0.5)


class LiveUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root_dir = Path(self.temp.name)
        self.store = Store(self.root_dir / "mail.sqlite3")
        self.app = App.__new__(App)
        self.app.store = self.store
        self.app.config = Config(callsign="M0ODZ", host="127.0.0.1", port=8010, b2f_target="GB7ODZ")
        self.app.folder = "Inbox"
        self.app.current = None
        self.app.closing = False
        self.app.busy = False
        self.app.background = True
        self.app.sort_col = "id"
        self.app.sort_desc = True
        self.app.results = queue.Queue()
        self.app.status = MagicMock()
        self.app.connection_status = MagicMock()
        self.app.folder_buttons = {"Inbox": MagicMock()}
        self.app.outbox_status = MagicMock()
        self.app.root = MagicMock()
        self.app.root.after.return_value = "after-1"
        self.app.tree = FakeTree()
        self.app.refresh = MagicMock()
        self.app.notify_new = MagicMock()
        self.app.connection = MagicMock()
        self.app._ensure_live_state()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    @patch("pmmlinux.attachment_mail.poplib.POP3")
    def test_pop3_callback_only_fires_for_complete_valid_messages(self, pop_class):
        good_msg, _ = build_message("G4ABC", "P", "M0ODZ", "Good", "Body", [("ok.bin", b"ok")])
        pop = pop_class.return_value
        pop.uidl.return_value = (b"+OK", [b"bad", b"1 huge", b"2 ok"], 0)
        pop.list.side_effect = [b"+OK 1 99999999", b"+OK 2 500"]
        pop.retr.return_value = (b"+OK", good_msg.as_bytes().splitlines(), 500)
        seen_cb = []
        errors = []
        fetch_mail(
            Config(callsign="M0ODZ", attachment_limit_mb=1),
            set(),
            errors=errors,
            on_message=lambda uid, msg: seen_cb.append((uid, msg["subject"])),
        )
        self.assertEqual(seen_cb, [("ok", "Good")])
        self.assertEqual(len(errors), 2)

    def test_b2f_journal_poll_ignores_partial_and_unknown_entries(self):
        journal = self.root_dir / "journal.json"
        emitted_in = set()
        emitted_st = {}
        got_in = []
        got_st = []

        # Partial/truncated JSON is ignored safely.
        journal.write_text('{"status": {"M1": "un')
        b2f._poll_journal_updates(journal, emitted_in, emitted_st, got_in.append, lambda m, s: got_st.append((m, s)))
        self.assertEqual(got_in, [])
        self.assertEqual(got_st, [])

        # Incomplete inbound message and "unknown" status are ignored.
        journal.write_text(json.dumps({
            "status": {"M1": "unknown", "M2": "sent"},
            "inbound": [
                {"mid": "PARTIAL", "body": "missing fields"},
                {
                    "mid": "VALID1", "kind": "P", "sender": "G4ABC", "recipient": "M0ODZ",
                    "subject": "Complete", "body": "Hello", "date": "2026-12-26T12:00:00Z", "files": [],
                },
            ],
        }))
        b2f._poll_journal_updates(journal, emitted_in, emitted_st, got_in.append, lambda m, s: got_st.append((m, s)))
        # Second poll does not duplicate already-emitted entries.
        b2f._poll_journal_updates(journal, emitted_in, emitted_st, got_in.append, lambda m, s: got_st.append((m, s)))
        self.assertEqual([m["mid"] for m in got_in], ["VALID1"])
        self.assertEqual(got_st, [("M2", "sent")])

    def test_coalescing_preserves_selection_focus_scroll_and_skips_other_folder(self):
        m0 = self.store.add(folder="Inbox", node="n", bid="B0", subject="Existing", sender="G1ABC")
        self.app.tree.insert("", "end", iid=str(m0), values=("Private", "G1ABC", "", "Existing", "", "", ""))
        self.app.tree.selection_set((str(m0),))
        self.app.tree.focus(str(m0))
        self.app.tree.insert_calls = 0

        m1 = self.store.add(folder="Inbox", node="n", bid="B1", subject="New 1", sender="G2ABC", unread=1)
        m2 = self.store.add(folder="Inbox", node="n", bid="B2", subject="New 2", sender="G3ABC", unread=1)
        m_other = self.store.add(folder="Sent", node="n", bid="B3", subject="Other folder", sender="M0ODZ")

        # Non-active folder upsert updates badges only and does not schedule a Treeview insert.
        self.app._queue_tree_upsert(m_other, "Sent")
        self.app.root.after.assert_not_called()
        self.assertEqual(self.app._pending_tree_rows, {})

        # Multiple Inbox upserts (including duplicate) schedule only ONE flush timer.
        self.app._queue_tree_upsert(m1, "Inbox")
        self.app._queue_tree_upsert(m1, "Inbox")
        self.app._queue_tree_upsert(m2, "Inbox")
        self.app.root.after.assert_called_once_with(self.app._tree_flush_interval_ms, self.app._flush_pending_rows)

        # Flush inserts without calling tree.delete() and preserves selection/focus/scroll.
        self.app._flush_pending_rows()
        self.assertEqual(self.app.tree.delete_calls, 0)
        self.assertEqual(self.app.tree.insert_calls, 2)
        self.assertTrue(self.app.tree.exists(str(m1)))
        self.assertTrue(self.app.tree.exists(str(m2)))
        self.assertEqual(self.app.tree.selection(), (str(m0),))
        self.assertEqual(self.app.tree.focus(), str(m0))
        self.assertEqual(self.app.tree.yview()[0], 0.25)

    def test_sync_reconciles_on_failure_and_does_not_emit_failed_read(self):
        existing_id = self.store.add(folder="Inbox", node="127.0.0.1:8010/M0ODZ", bid="E0", subject="Keep")
        self.app.tree.insert("", "end", iid=str(existing_id), values=("Private", "", "", "Keep", "", "", ""))
        self.app.tree.selection_set((str(existing_id),))
        self.app.tree.focus(str(existing_id))
        self.app.current = existing_id

        session = MagicMock()
        session.mine.return_value = [
            {"number": 1, "date": "26-Dec", "kind": "P", "status": "N", "size": 10, "to": "M0ODZ", "sender": "G1ABC", "subject": "OK"},
            {"number": 2, "date": "26-Dec", "kind": "P", "status": "N", "size": 10, "to": "M0ODZ", "sender": "G2ABC", "subject": "Fail"},
        ]
        session.bulletins.return_value = []
        session.traffic.return_value = []
        session.read.side_effect = [
            {"bid": "OK1", "kind": "P", "sender": "G1ABC", "to": "M0ODZ", "subject": "OK", "body": "Hi", "date": "26-Dec 12:00Z"},
            BpqError("truncated read"),
        ]
        cm = MagicMock()
        cm.__enter__.return_value = session
        cm.__exit__.return_value = False
        self.app.connection.use.return_value = cm

        with patch("pmmlinux.app.threading.Thread") as thread_cls:
            thread_cls.return_value.start.side_effect = lambda: thread_cls.call_args.kwargs["target"]()
            self.app.sync()
            # Drain queued worker event on main thread before completion.
            self.app._drain_sync_events()
            inbox = self.store.list("Inbox")
            self.assertEqual(sorted(r["bid"] for r in inbox), ["E0", "OK1"])
            # Now run completion callback and verify clean reconciliation & handler teardown.
            done, result, error = self.app.results.get_nowait()
            self.app.busy = False
            done(result, error)

        self.assertIsNone(self.app._live_event_handler)
        self.assertIsNone(self.app._tree_flush_after_id)
        self.assertEqual(self.app.refresh.call_count, 1)
        self.assertEqual(self.app.tree.selection(), (str(existing_id),))
        self.assertEqual(self.app.tree.focus(), str(existing_id))
        self.assertEqual(self.app.current, existing_id)
        # Only OK1 was emitted and committed once; failed message #2 was never committed.
        self.assertEqual(len(self.store.list("Inbox")), 2)


if __name__ == "__main__":
    unittest.main()
