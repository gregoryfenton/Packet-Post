import base64
import json
from pathlib import Path
import tempfile
import socket
import threading
import unittest
from unittest.mock import MagicMock, patch

from pmmlinux import b2f
from pmmlinux.bpq import BpqError, Config, Connection, Session
from pmmlinux.app import App
from pmmlinux.store import Store


class B2FTests(unittest.TestCase):
    def test_database_backup_restore_preserves_attachments(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "mail.sqlite3")
            backup = Path(directory) / "backup.sqlite3"
            try:
                mail_id = store.add(folder="Inbox", subject="Original")
                store.set_attachments(mail_id, [("sample.bin", b"\x00\xff")])
                store.backup(backup)
                store.update(mail_id, subject="Changed")
                store.restore_backup(backup)
                self.assertEqual(store.get(mail_id)["subject"], "Original")
                self.assertEqual(store.attachments(mail_id)[0]["data"], b"\x00\xff")
                self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(ValueError):
                    store.backup(store.path)
            finally:
                store.close()

    def test_b2f_upgrades_text_only_message_with_attachment(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "mail.sqlite3")
            try:
                mail_id = store.add(folder="Inbox", node="node", bid="MID123", body="Message has Attachments")
                self.assertNotIn("MID123", store.known_bids("node"))
                app = App.__new__(App)
                app.store = store
                app.import_b2f_messages("node", [dict(mid="MID123", body="Actual body", files=[("test.bin", b"abc")])])
                self.assertEqual(store.get(mail_id)["body"], "Actual body")
                self.assertEqual(store.attachments(mail_id)[0]["data"], b"abc")
                self.assertIn("MID123", store.known_bids("node"))
            finally:
                store.close()

    def test_fbb_login_without_prompts(self):
        client, server = socket.socketpair()
        errors = []
        def remote():
            try:
                with server:
                    server.settimeout(3)
                    def line():
                        data = bytearray()
                        while not data.endswith(b"\r"):
                            part = server.recv(1)
                            if not part:
                                raise EOFError()
                            data.extend(part)
                        return bytes(data)
                    self.assertEqual(line(), b"greg\r")
                    self.assertEqual(line(), b"secret\r")
                    # The raw FBB listener can remain silent until a command arrives.
                    self.assertEqual(line(), b"BBS\r")
                    server.sendall(b"[BPQ-B2FW$]\rde GB7ODZ>\r")
                    server.recv(1)  # Keep the session open until the client closes.
            except Exception as exc:
                errors.append(exc)
        thread = threading.Thread(target=remote)
        thread.start()
        try:
            cfg = Config(callsign="M0ODZ", username="greg", password="secret", timeout=3)
            with patch("pmmlinux.bpq.socket.create_connection", return_value=client):
                with Session(cfg, fbb_login=True) as session:
                    self.assertEqual(session.bbs_name, "GB7ODZ")
        finally:
            client.close()
            thread.join(4)
        if errors:
            raise errors[0]

    def test_uses_separate_fbb_connection(self):
        cfg = Config(callsign="M0ODZ", b2f_target="GB7ODZ", b2f_port=8011, debug=False)
        session = MagicMock()
        session.welcome = "[BPQ-B2FW]\nde GB7ODZ>"
        connection = Connection()
        connection.session = session
        session.config = cfg
        with patch.object(connection, "alive", return_value=True):
            taken = connection.take(cfg)
        self.assertIs(taken, session)
        self.assertIsNone(connection.session)
        with patch("pmmlinux.b2f.Session") as fresh:
            fresh.return_value.__enter__.return_value = session
            with b2f.bbs_connection(cfg) as (sock, banner):
                self.assertIs(sock, session.sock)
                self.assertEqual(banner, session.welcome)
            self.assertEqual(fresh.call_args.args[0].port, 8011)
            self.assertEqual(fresh.call_args.kwargs, {"fbb_login": True})
        session.__exit__.assert_not_called()

    def test_missing_target_fails_before_connecting(self):
        with patch("pmmlinux.b2f.helper_path", return_value="helper"), patch("pmmlinux.b2f.Session") as connect:
            with self.assertRaises(BpqError):
                b2f.exchange(Config(), [], set())
            connect.assert_not_called()

    def test_exchange_journal_can_be_recovered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "b2f-recovery"
            session = MagicMock()
            session.sock.fileno.return_value = 12
            session.welcome = "[BPQ-B2FW]\nde M0ODZ>"
            def helper(*args, **kwargs):
                req = json.loads(kwargs["input"])
                Path(req["journal"]).write_text(json.dumps({"status": {"ABC": "sent"}, "inbound": [{
                    "mid": "IN123", "sender": "G4ABC", "recipient": "M0ODZ", "subject": "Hi", "body": "Hello",
                    "kind": "P", "date": "today", "files": [{"name": "a.bin", "data": base64.b64encode(b"abc").decode()}]}]}))
                return MagicMock(returncode=0, stderr=b"")
            cfg = Config(callsign="M0ODZ", b2f_target="GB7ODZ")
            with patch("pmmlinux.b2f.helper_path", return_value="helper"), \
                 patch("pmmlinux.b2f.Session") as connect, \
                 patch("pmmlinux.b2f.subprocess.run", side_effect=helper):
                connect.return_value.__enter__.return_value = session
                result = b2f.exchange(cfg, [], set(), recovery_root=root, metadata={"node": "node", "outgoing": []})
            self.assertEqual(result["inbound"][0]["files"], [("a.bin", b"abc")])
            store = Store(Path(directory) / "mail.sqlite3")
            try:
                app = App.__new__(App)
                app.store = store
                self.assertTrue(Path(result["recovery"]).exists())
                app.recover_b2f()
                row = store.find_bid("node", "IN123")
                self.assertEqual(store.attachments(row["id"])[0]["data"], b"abc")
                self.assertFalse(b2f.recovery_entries(root))
            finally:
                store.close()
