import queue
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pmmlinux.app import App
from pmmlinux.bpq import Config


class StatusTests(unittest.TestCase):
    def test_b2f_result_error_is_logged_as_failure(self):
        app = App.__new__(App)
        app.busy = False
        app.connection = SimpleNamespace(session=None)
        app.status, app.connection_status, app.store = Mock(), Mock(), Mock()
        app.results = queue.Queue()
        done = Mock()
        with patch("pmmlinux.app.threading.Thread") as thread, patch("pmmlinux.app.consolelog.record") as log:
            thread.return_value.start.side_effect = lambda: thread.call_args.kwargs["target"]()
            app.run(lambda: {"error": "Unexpected reply", "status": {}}, done, "B2F exchange")
            callback, result, error = app.results.get_nowait()
            callback(result, error)
        app.store.log.assert_called_once_with("B2F exchange", "Unexpected reply")
        self.assertIn("failed", log.call_args.args[0])
        done.assert_called_once_with(result, None)

    def test_send_now_only_selects_new_message(self):
        app = App.__new__(App)
        app.busy = False
        app.config = Config()
        app.store = Mock()
        app.store.get.return_value = {"id": 42, "folder": "Outbox", "state": "Queued"}
        app.send_next = Mock()
        app.send_immediately(42)
        self.assertEqual([row["id"] for row in app.pending], [42])
        self.assertFalse(app.receive_after)
        app.send_next.assert_called_once()

    def test_send_now_does_not_retry_unconfirmed(self):
        app = App.__new__(App)
        app.busy = False
        app.store = Mock()
        app.store.get.return_value = {"id": 42, "folder": "Outbox", "state": "Unconfirmed"}
        app.send_next = Mock()
        app.send_immediately(42)
        app.send_next.assert_not_called()

    def test_operation_clears_connecting_status_on_completion(self):
        app = App.__new__(App)
        app.busy = False
        app.connection = SimpleNamespace(session=None)
        app.status = Mock()
        app.connection_status = Mock()
        app.store = Mock()
        app.results = queue.Queue()
        done = Mock()
        with patch("pmmlinux.app.threading.Thread") as thread:
            thread.return_value.start.side_effect = lambda: thread.call_args.kwargs["target"]()
            app.run(lambda: "info", done, "BBS information")
        callback, result, error = app.results.get_nowait()
        callback(result, error)
        self.assertEqual(app.status.set.call_args.args[0], "BBS information complete")
        done.assert_called_once_with("info", None)

    def test_operation_clears_connecting_status_on_failure(self):
        app = App.__new__(App)
        app.busy = False
        app.connection = SimpleNamespace(session=None)
        app.status, app.connection_status, app.store = Mock(), Mock(), Mock()
        app.results = queue.Queue()
        done = Mock()
        def fail():
            raise ValueError("timeout")
        with patch("pmmlinux.app.threading.Thread") as thread:
            thread.return_value.start.side_effect = lambda: thread.call_args.kwargs["target"]()
            app.run(fail, done, "BBS information")
        callback, result, error = app.results.get_nowait()
        callback(result, error)
        self.assertEqual(app.status.set.call_args.args[0], "BBS information failed")
        done.assert_called_once_with(None, "timeout")
