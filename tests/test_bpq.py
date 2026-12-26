import socket
import contextlib
import io
import re
from dataclasses import asdict
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from pmmlinux.bpq import BpqError, Config, Connection, Session, Terminal, parse_list, parse_message, validate_dialogue
from pmmlinux.store import Store
from pmmlinux.whitepages import contact_address, parse_white_pages, wp_command
from pmmlinux.app import validate_message


MESSAGE = ("From: G1ABC\rTo: G2XYZ\rType/Status: PN\r"
           "Date/Time: 22-Dec 12:34Z\rBid: 123_NODE\rTitle: Test message\r\r"
           "Hello there\rSecond line\r\r[End of Message #123 from G1ABC]\r")


class Bbs(socketserver.StreamRequestHandler):
    def emit(self, text):
        self.wfile.write(text.encode())
        self.wfile.flush()

    def line(self):
        data = bytearray()
        while True:
            b = self.rfile.read(1)
            if not b:
                return None
            if b == b"\r":
                return data.decode()
            if b != b"\n":
                data.extend(b)

    def handle(self):
        self.emit("Callsign :")
        self.server.received.append(self.line())
        self.emit("Password :")
        self.server.received.append(self.line())
        self.emit("Connected to GB7ODZ IPv6 Telnet.\r" if getattr(self.server, "banner_only", False) else "Node>")
        self.server.received.append(self.line())
        self.emit("de TEST>\r")
        while True:
            cmd = self.line()
            if cmd is None:
                return
            self.server.received.append(cmd)
            if cmd == "LM":
                self.emit("123    22-Dec PN     42 G2XYZ   @TEST   G1ABC  Test message\r"
                          "<A>bort, <R Msg(s)>, <CR> = Continue..>")
            elif cmd == "":
                self.emit("de TEST>\r")
            elif cmd == "R 123":
                self.emit(MESSAGE + "de TEST>\r")
            elif cmd == "SP G1ABC":
                self.emit("Enter Title (only):\r")
                self.server.received.append(self.line())
                self.emit("Enter Message Text (end with /ex or ctrl/z)\r")
                while True:
                    line = self.line()
                    self.server.received.append(line)
                    if line == "/EX":
                        break
                self.emit("Message: 124 Bid: 124_NODE Size: 10\rde TEST>\r")
            elif cmd == "K 123":
                self.emit("Message #123 Killed\rde TEST>\r")
            elif cmd == "I G4*":
                self.emit("G4GBA  GB7MXM.#36.GBR.EURO GARY ? MANCHESTER\rde TEST>\r")
            elif not cmd:
                return
            else:
                return


class IntegrationTests(unittest.TestCase):
    def test_white_pages_import(self):
        command = wp_command("Callsign", "g4*")
        with socketserver.TCPServer(("127.0.0.1", 0), Bbs) as server:
            server.received = []
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cfg = Config(port=server.server_address[1], callsign="G2XYZ", password="test", timeout=3)
                with Session(cfg) as session:
                    records = parse_white_pages(session.command(command))
                self.assertEqual(contact_address(records[0]), "G4GBA@GB7MXM.#36.GBR.EURO")
                with tempfile.TemporaryDirectory() as d:
                    store = Store(Path(d) / "mail.db")
                    try:
                        self.assertEqual(store.import_white_pages(records), (1, 0, 0))
                        self.assertEqual(store.import_white_pages(records), (0, 0, 1))
                        changed = [{**records[0], "home": "GB7ODZ.#18.GBR.EURO"}]
                        self.assertEqual(store.import_white_pages(changed, update_routes=True), (0, 1, 0))
                        self.assertEqual(store.records("contacts")[0]["name"], "GARY")
                    finally:
                        store.close()
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(wp_command("Home BBS", "gb7mxm"), "I@ GB7MXM")
        self.assertEqual(wp_command("ZIP/postcode", "36*"), "IZ 36*")
        with self.assertRaises(ValueError):
            wp_command("Callsign", "G4ABC\rK 1")

    def test_listing_edge_cases(self):
        rows = parse_list("12     22-Dec P?     42 " + " " * 15 + "SYSTEM Notice\n"
                          "13     22-Dec PN     80 M0ODZ  @GB7ODZ M0ODZ  Test\n")
        self.assertEqual(rows[0]["to"], "")
        self.assertEqual(rows[0]["sender"], "SYSTEM")
        self.assertEqual(rows[0]["status"], "?")
        self.assertEqual(rows[1]["to"], "M0ODZ  @GB7ODZ")
        with self.assertRaisesRegex(BpqError, "Unrecognized BBS listing row"):
            parse_list("14 22-Dec PN malformed")

    def test_custom_terminator_and_prompts(self):
        validate_message("P", "G1ABC", "Hi", "Normal text", "/END")
        with self.assertRaises(ValueError):
            validate_message("P", "G1ABC", "Hi", "Text\n/end", "/END")
        self.assertTrue(re.search(Config().bbs_prompt, "de M0ODZ>", re.I))
        self.assertFalse(re.search(Config().bbs_prompt, "Welcome to the BBS >", re.I))
        self.assertTrue(re.search(Config().node_prompt, "ODZBBS:GB7ODZ-1}"))

    def test_dialogue_settings(self):
        values = asdict(Config())
        validate_dialogue(values)
        for key, value in [("send_ack", "Message: (.*)"), ("read_command", "R {missing}"),
                           ("body_prompt", "["), ("end_message", "/EX\rK 1")]:
            with self.subTest(key=key), self.assertRaises((ValueError, re.error)):
                validate_dialogue({**values, key: value})

    def test_reuses_session_for_send_and_receive(self):
        with socketserver.TCPServer(("127.0.0.1", 0), Bbs) as server:
            server.received = []
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = Connection()
            try:
                cfg = Config(port=server.server_address[1], callsign="G2XYZ", password="test", timeout=3)
                with connection.use(cfg) as first:
                    self.assertEqual(first.send("P", "G1ABC", "Hi", "Body")[0], 124)
                with connection.use(cfg) as second:
                    self.assertIs(first, second)
                    self.assertEqual(second.mine()[0]["number"], 123)
                self.assertEqual(server.received.count("G2XYZ"), 1)
            finally:
                connection.close()
                server.shutdown()
                thread.join()

    def test_banner_only_login(self):
        with socketserver.TCPServer(("127.0.0.1", 0), Bbs) as server:
            server.received = []
            server.banner_only = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cfg = Config(port=server.server_address[1], callsign="G2XYZ", password="test", timeout=3)
                with Session(cfg) as session:
                    self.assertEqual(session.mine()[0]["number"], 123)
                self.assertIn("BBS", server.received)
            finally:
                server.shutdown()
                thread.join()

    def test_session(self):
        with socketserver.TCPServer(("127.0.0.1", 0), Bbs) as server:
            server.received = []
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                cfg = Config(host="127.0.0.1", port=server.server_address[1],
                             callsign="G2XYZ", password="s3cr3t", timeout=3, debug=True)
                output = io.StringIO()
                with contextlib.redirect_stderr(output), Session(cfg) as session:
                    rows = session.mine()
                    self.assertEqual(rows[0]["number"], 123)
                    self.assertEqual(session.read(123)["body"], "Hello there\nSecond line")
                    self.assertEqual(session.send("P", "G1ABC", "Hi", "one\ntwo")[0], 124)
                    session.kill(123)
                self.assertNotIn("s3cr3t", output.getvalue())
                self.assertIn("[PMM TX] LM", output.getvalue())
                self.assertIn("[PMM RX]", output.getvalue())
                self.assertEqual(server.received[:4], ["G2XYZ", "s3cr3t", "BBS", "LM"])
                self.assertIn("/EX", server.received)
            finally:
                server.shutdown()
                t.join()

    def test_terminal_chunks(self):
        a, b = socket.socketpair()
        try:
            term = Terminal(a, 1)
            self.assertEqual(term.feed(b"a\r"), "a\n")
            self.assertEqual(term.feed(b"\n\xff\xfb"), "")
            self.assertEqual(term.feed(b"\x01\xc3"), "Ã")
            self.assertEqual(b.recv(3), b"\xff\xfe\x01")
            self.assertEqual(term.feed(b"\xa9"), "©")
        finally:
            a.close()
            b.close()

    def test_login_timeout_redacts_credentials(self):
        a, b = socket.socketpair()
        try:
            term = Terminal(a, 0.05, debug=True, password="s3cr3t")
            term.login_response = True
            b.sendall(b"Login failed for G2XYZ s3cr3t\r")
            output = io.StringIO()
            with contextlib.redirect_stderr(output), self.assertRaisesRegex(BpqError, "node prompt"):
                term.until(r"never matches", "node prompt")
            self.assertNotIn("s3cr3t", output.getvalue())
            self.assertIn("G2XYZ", output.getvalue())
            self.assertIn("Login failed", output.getvalue())
        finally:
            a.close()
            b.close()

    def test_parse_and_validate(self):
        with self.assertRaises(BpqError):
            parse_message("Message 123 not for you")
        self.assertEqual(parse_list("9 01-Jan BN 12 ALL     G1ABC  Bulletin\n")[0]["kind"], "B")
        validate_message("P", "G1ABC", "Hello", "Body")
        validate_message("P", "G4GBA@GB7MXM.#36.GBR.EURO", "Hello", "Body")
        for args in [("P", "G1ABC\rK 1", "Hi", "Body"),
                     ("P", "G1ABC", "Hi", "/EX"),
                     ("P", "G1ABC", "x" * 61, "Body")]:
            with self.assertRaises(ValueError):
                validate_message(*args)

    def test_store(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "mail.db"
            s = Store(path)
            s.save_settings({"callsign": "G2XYZ", "password": "secret"})
            self.assertNotIn("password", s.settings())
            s.save_settings({"remember_password": True, "password": "secret"})
            self.assertEqual(s.settings()["password"], "secret")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            s.save_settings({"remember_password": False, "password": "secret"})
            self.assertNotIn("password", s.settings())
            id = s.add(folder="Outbox", state="Sending", subject="test")
            s.close()
            s = Store(path)
            self.assertEqual(s.get(id)["state"], "Unconfirmed")
            s.trash(id)
            s.restore(id)
            self.assertEqual(s.get(id)["folder"], "Outbox")
            s.close()


if __name__ == "__main__":
    unittest.main()
