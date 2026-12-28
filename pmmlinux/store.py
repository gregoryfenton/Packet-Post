"""Local mail and preferences, stored under the user's data directory."""
import json
import os
import re
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime, timezone


_REPLY_PREFIX_RE = re.compile(r"^(?:(?:re|fwd?|aw|sv)\s*:\s*)+", re.IGNORECASE)
_IN_REPLY_TO_RE = re.compile(r"^(?:in-reply-to|parent-bid)\s*:\s*([A-Za-z0-9_-]+)\s*$", re.IGNORECASE | re.MULTILINE)


def utc_stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def data_path():
    root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return root / "pmmlinux" / "mail.sqlite3"


def normalize_subject(subject):
    text = (subject or "").strip()
    while True:
        cleaned = _REPLY_PREFIX_RE.sub("", text).strip()
        if cleaned == text:
            break
        text = cleaned
    return re.sub(r"\s+", " ", text).casefold()


def _call_only(address):
    addr = (address or "").strip().upper()
    return addr.split("@", 1)[0].split(".", 1)[0]


def extract_parent_bid(body, subject=""):
    if body:
        match = _IN_REPLY_TO_RE.search(body)
        if match:
            return match.group(1).strip().upper()
    return ""


class Store:
    def __init__(self, path=None):
        self.path = Path(path or data_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS mail (
          id INTEGER PRIMARY KEY, folder TEXT NOT NULL, node TEXT NOT NULL DEFAULT '',
          number INTEGER, bid TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'P',
          sender TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '',
          subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
          date TEXT NOT NULL DEFAULT '', unread INTEGER NOT NULL DEFAULT 0,
          state TEXT NOT NULL DEFAULT '', previous_folder TEXT NOT NULL DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS remote_mail ON mail(node, number, bid)
          WHERE number IS NOT NULL AND node <> '' AND folder IN ('Inbox','Trash');
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS contacts (id INTEGER PRIMARY KEY, name TEXT NOT NULL,
          address TEXT NOT NULL UNIQUE, notes TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS templates (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS profiles (name TEXT PRIMARY KEY, config TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, date TEXT NOT NULL,
          operation TEXT NOT NULL, result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS attachments (id INTEGER PRIMARY KEY, mail_id INTEGER NOT NULL,
          name TEXT NOT NULL, data BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS pop_seen (node TEXT NOT NULL, uid TEXT NOT NULL, PRIMARY KEY(node,uid));
        CREATE TABLE IF NOT EXISTS mail_reports (id INTEGER PRIMARY KEY, date TEXT NOT NULL, details TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sync_state (node TEXT PRIMARY KEY, last_num INTEGER NOT NULL DEFAULT 0);
        """)
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(mail)")}
        for name, definition in (("stored_at", "TEXT NOT NULL DEFAULT ''"),
                                 ("b2f_complete", "INTEGER NOT NULL DEFAULT 0"),
                                 ("priority", "INTEGER NOT NULL DEFAULT 0"),
                                 ("flagged", "INTEGER NOT NULL DEFAULT 0"),
                                 ("parent_bid", "TEXT NOT NULL DEFAULT ''"),
                                 ("raw_body", "BLOB"),
                                 ("thread_id", "TEXT NOT NULL DEFAULT ''")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE mail ADD COLUMN {name} {definition}")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_thread_idx ON mail(thread_id, id)")
        self.db.execute("UPDATE mail SET stored_at=? WHERE stored_at=''", (utc_stamp(),))
        # An interrupted send may already have reached the BBS.
        self.db.execute("UPDATE mail SET state='Unconfirmed' WHERE state='Sending'")
        self.rebuild_threads()
        self.db.commit()

    def close(self):
        self.db.close()

    def attachments(self, mail_id):
        return self.db.execute("SELECT id, name, data FROM attachments WHERE mail_id=? ORDER BY id", (mail_id,)).fetchall()

    def attachment_ids(self):
        return {r[0] for r in self.db.execute("SELECT DISTINCT mail_id FROM attachments")}

    def backup(self, destination):
        destination = Path(destination).resolve()
        if destination == self.path.resolve():
            raise ValueError("Choose a different backup file")
        fd, temporary = tempfile.mkstemp(prefix=".packet-post-backup-", dir=destination.parent)
        os.close(fd)
        try:
            with sqlite3.connect(temporary) as target:
                self.db.backup(target)
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def restore_backup(self, source):
        source = Path(source).resolve()
        if source == self.path.resolve():
            raise ValueError("Choose a different backup file")
        from dataclasses import fields
        from .bpq import Config
        required = {
            "mail": {"id", "folder", "node", "number", "bid", "kind", "sender", "recipient",
                     "subject", "body", "date", "unread", "state", "previous_folder"},
            "settings": {"key", "value"}, "attachments": {"id", "mail_id", "name", "data"},
            "contacts": {"id", "name", "address", "notes"}, "templates": {"id", "name", "body"},
            "profiles": {"name", "config"}, "history": {"id", "date", "operation", "result"},
        }
        with tempfile.TemporaryDirectory(prefix=".packet-post-restore-", dir=self.path.parent) as directory:
            staged = Path(directory) / "mail.sqlite3"
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as backup:
                if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("This is not a valid Packet Post backup")
                for table, columns in required.items():
                    actual = {r[1] for r in backup.execute(f"PRAGMA table_info({table})")}
                    if not columns <= actual:
                        raise ValueError(f"Backup has an unsupported {table} schema")
                known = {f.name for f in fields(Config)}
                for key, value in backup.execute("SELECT key,value FROM settings"):
                    if key not in known:
                        raise ValueError(f"Backup has an unsupported setting: {key}")
                    json.loads(value)
                with closing(sqlite3.connect(staged)) as target:
                    backup.backup(target)
            # Apply normal local migrations to the staged copy first.
            candidate = Store(staged)
            try:
                candidate.settings()
                candidate.db.backup(self.db)
            finally:
                candidate.close()

    def set_attachments(self, mail_id, files):
        with self.db:
            self.db.execute("DELETE FROM attachments WHERE mail_id=?", (mail_id,))
            self.db.executemany("INSERT INTO attachments(mail_id,name,data) VALUES (?,?,?)",
                                [(mail_id, name, data) for name, data in files])

    def find_bid(self, node, bid):
        bid_clean = (bid or "").strip()
        if not bid_clean:
            return None
        return self.db.execute(
            """SELECT * FROM mail
               WHERE lower(node)=lower(?) AND lower(bid)=lower(?) AND bid<>''
                 AND folder IN ('Inbox','Trash','Archive','Sent')
               ORDER BY CASE folder WHEN 'Inbox' THEN 0 WHEN 'Archive' THEN 1 WHEN 'Sent' THEN 2 ELSE 3 END, id DESC
               LIMIT 1""",
            (node, bid_clean),
        ).fetchone()

    def find_b2f_bid(self, node, bid):
        return self.db.execute(
            """SELECT * FROM mail
               WHERE lower(node)=lower(?) AND lower(bid)=lower(?) AND bid<>''
                 AND (folder='Inbox'
                      OR (folder IN ('Trash','Archive')
                          AND COALESCE(previous_folder,'')<>'Sent'))
               ORDER BY CASE WHEN folder='Inbox' THEN 0 ELSE 1 END,
                        id DESC
               LIMIT 1""",
            (node, bid),
        ).fetchone()

    def find_any_bid(self, bid):
        bid_clean = (bid or "").strip()
        if not bid_clean:
            return None
        return self.db.execute(
            "SELECT * FROM mail WHERE lower(bid)=lower(?) ORDER BY id ASC LIMIT 1",
            (bid_clean,),
        ).fetchone()

    def _resolve_thread_id(self, row_dict):
        parent_bid = (row_dict.get("parent_bid") or "").strip().upper()
        if not parent_bid:
            parent_bid = extract_parent_bid(row_dict.get("body", ""), row_dict.get("subject", ""))
        if parent_bid:
            parent = self.find_any_bid(parent_bid)
            if parent and parent["thread_id"]:
                return parent["thread_id"], parent_bid

        bid = (row_dict.get("bid") or "").strip().upper()
        norm_subj = normalize_subject(row_dict.get("subject", ""))
        participants = {
            x for x in (_call_only(row_dict.get("sender")), _call_only(row_dict.get("recipient"))) if x
        }
        has_reply_prefix = bool(_REPLY_PREFIX_RE.match((row_dict.get("subject") or "").strip()))

        if norm_subj and (has_reply_prefix or bid):
            candidates = self.db.execute(
                "SELECT id, bid, sender, recipient, subject, thread_id FROM mail WHERE thread_id<>'' ORDER BY id ASC"
            ).fetchall()
            for cand in candidates:
                if normalize_subject(cand["subject"]) != norm_subj:
                    continue
                cand_parts = {
                    x for x in (_call_only(cand["sender"]), _call_only(cand["recipient"])) if x
                }
                if participants and cand_parts and (participants & cand_parts):
                    return cand["thread_id"], parent_bid or (cand["bid"] or "").upper()

        if bid:
            return f"bid:{bid}", parent_bid
        return f"msg:{row_dict['id']}", parent_bid

    def rebuild_threads(self):
        rows = self.db.execute(
            """SELECT id, node, bid, sender, recipient, subject, body, parent_bid, thread_id
               FROM mail ORDER BY id ASC"""
        ).fetchall()
        updates = []
        for row in rows:
            if row["thread_id"]:
                continue
            row_dict = dict(row)
            thread_id, parent_bid = self._resolve_thread_id(row_dict)
            updates.append((thread_id, parent_bid or (row["parent_bid"] or ""), row["id"]))
        if updates:
            with self.db:
                self.db.executemany(
                    "UPDATE mail SET thread_id=?, parent_bid=? WHERE id=?",
                    updates,
                )

    def thread_messages(self, thread_id):
        if not thread_id:
            return []
        return self.db.execute(
            "SELECT * FROM mail WHERE thread_id=? ORDER BY id ASC",
            (thread_id,),
        ).fetchall()

    def thread_summaries(self, folder, query="", kind="", unread=False, flagged=False):
        rows = self.search(folder, query=query, kind=kind, unread=unread, flagged=flagged)
        counts = {}
        thread_ids = {r["thread_id"] for r in rows if r["thread_id"]}
        for tid in thread_ids:
            counts[tid] = self.db.execute(
                "SELECT count(*) FROM mail WHERE thread_id=?",
                (tid,),
            ).fetchone()[0]
        return [(r, counts.get(r["thread_id"], 1)) for r in rows]

    def seen_pop(self, node):
        return {r[0] for r in self.db.execute("SELECT uid FROM pop_seen WHERE node=?", (node,))}

    def mark_pop(self, node, uid):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO pop_seen VALUES (?,?)", (node, uid))

    def known_bids(self, node):
        # Text-mode downloads can omit attachments. Offer them to B2F until a
        # complete copy has actually been received.
        return {r[0] for r in self.db.execute("SELECT bid FROM mail WHERE node=? AND bid<>'' AND b2f_complete=1", (node,))}

    def settings(self):
        return {r["key"]: json.loads(r["value"]) for r in self.db.execute("SELECT * FROM settings")}

    def save_settings(self, values):
        remember = bool(values.get("remember_password", False))
        if remember:
            # The optional password is stored in the local database.
            self.path.chmod(0o600)
        with self.db:
            if not remember:
                self.db.execute("DELETE FROM settings WHERE key='password'")
            self.db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)",
                                [(k, json.dumps(v)) for k, v in values.items() if k != "password" or remember])

    def list(self, folder):
        return self.db.execute("SELECT * FROM mail WHERE folder=? ORDER BY id DESC", (folder,)).fetchall()

    def get(self, id):
        return self.db.execute("SELECT * FROM mail WHERE id=?", (id,)).fetchone()

    def add(self, **fields):
        fields.setdefault("stored_at", utc_stamp())
        keys = list(fields)
        with self.db:
            cur = self.db.execute(f"INSERT INTO mail ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                                  [fields[k] for k in keys])
            mail_id = cur.lastrowid
            row = self.db.execute(
                "SELECT id, node, bid, sender, recipient, subject, body, parent_bid, thread_id FROM mail WHERE id=?",
                (mail_id,),
            ).fetchone()
            thread_id, parent_bid = self._resolve_thread_id(dict(row))
            self.db.execute(
                "UPDATE mail SET thread_id=?, parent_bid=? WHERE id=?",
                (thread_id, parent_bid or (row["parent_bid"] or ""), mail_id),
            )
        return mail_id


    def set_raw_body(self, mail_id, raw_bytes):
        if raw_bytes is None:
            return
        try:
            self.db.execute(
                "UPDATE mail SET raw_body = ? WHERE id = ?",
                (sqlite3.Binary(bytes(raw_bytes)), int(mail_id)),
            )
            self.db.commit()
        except Exception as exc:
            print(f"[store] Failed to set raw_body for mail_id={mail_id}: {exc}")

    def update(self, id, **fields):
        if not fields:
            return
        with self.db:
            self.db.execute(f"UPDATE mail SET {','.join(k+'=?' for k in fields)} WHERE id=?",
                            [*fields.values(), id])
            if any(k in fields for k in ("subject", "body", "bid", "parent_bid", "sender", "recipient")):
                row = self.db.execute(
                    "SELECT id, node, bid, sender, recipient, subject, body, parent_bid FROM mail WHERE id=?",
                    (id,),
                ).fetchone()
                if row:
                    thread_id, parent_bid = self._resolve_thread_id(dict(row))
                    self.db.execute(
                        "UPDATE mail SET thread_id=?, parent_bid=? WHERE id=?",
                        (thread_id, parent_bid or (row["parent_bid"] or ""), id),
                    )

    def known(self, node, number):
        return self.db.execute("SELECT * FROM mail WHERE node=? AND number=? AND folder IN ('Inbox','Trash') ORDER BY id DESC LIMIT 1",
                               (node, number)).fetchone()

    def trash(self, id):
        row = self.get(id)
        if not row or row["folder"] == "Trash":
            return
        self.update(id, folder="Trash", previous_folder=row["folder"])

    def restore(self, id):
        row = self.get(id)
        if not row:
            return
        if row["folder"] in ("Trash", "Archive"):
            self.update(id, folder=row["previous_folder"] or "Inbox", previous_folder="")

    def search(self, folder, query="", kind="", unread=False, flagged=False):
        clauses, args = ["folder=?"], [folder]
        if query:
            clauses.append("instr(lower(sender || ' ' || recipient || ' ' || subject || ' ' || body || ' ' || date), lower(?)) > 0")
            args.append(query)
        if kind:
            clauses.append("kind=?")
            args.append(kind)
        if unread:
            clauses.append("unread=1")
        if flagged:
            clauses.append("flagged=1")
        return self.db.execute("SELECT * FROM mail WHERE " + " AND ".join(clauses) + " ORDER BY id DESC", args).fetchall()

    def unread_count(self, folder="Inbox"):
        return self.db.execute("SELECT count(*) FROM mail WHERE folder=? AND unread=1", (folder,)).fetchone()[0]

    def log(self, operation, result):
        with self.db:
            self.db.execute("INSERT INTO history(date,operation,result) VALUES (?,?,?)", (utc_stamp(), operation, result))
            self.db.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 500)")

    def history(self):
        return self.db.execute("SELECT * FROM history ORDER BY id DESC").fetchall()

    def save_mail_report(self, details):
        with self.db:
            self.db.execute("INSERT INTO mail_reports(date,details) VALUES (?,?)", (utc_stamp(), json.dumps(details)))
            self.db.execute("DELETE FROM mail_reports WHERE id NOT IN (SELECT id FROM mail_reports ORDER BY id DESC LIMIT 500)")

    def latest_mail_report(self):
        row = self.db.execute("SELECT date,details FROM mail_reports ORDER BY id DESC LIMIT 1").fetchone()
        return (row["date"], json.loads(row["details"])) if row else None

    def get_last_num(self, node):
        row = self.db.execute("SELECT last_num FROM sync_state WHERE node=?", (node,)).fetchone()
        return int(row["last_num"]) if row else 0

    def set_last_num(self, node, last_num):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO sync_state(node, last_num) VALUES (?, ?)",
                (node, max(0, int(last_num))),
            )

    def records(self, table):
        if table not in ("contacts", "templates", "profiles"):
            raise ValueError("Unknown table")
        return self.db.execute(f"SELECT * FROM {table} ORDER BY name").fetchall()

    def save_record(self, table, original_name=None, record_id=None, **fields):
        allowed = {"contacts": {"name", "address", "notes"}, "templates": {"name", "body"},
                   "profiles": {"name", "config"}}
        if table not in allowed or not fields.keys() <= allowed[table] or "name" not in fields:
            raise ValueError("Unknown record")
        with self.db:
            keys = list(fields)
            if table == "contacts" and record_id is not None:
                cur = self.db.execute(f"UPDATE contacts SET {','.join(k+'=?' for k in keys)} WHERE id=?",
                                      [*fields.values(), record_id])
                if not cur.rowcount:
                    raise ValueError("The record no longer exists")
            elif original_name is not None:
                if table == "contacts":
                    raise ValueError("Contact updates must specify record_id")
                cur = self.db.execute(f"UPDATE {table} SET {','.join(k+'=?' for k in keys)} WHERE name=?",
                                      [*fields.values(), original_name])
                if not cur.rowcount:
                    raise ValueError("The record no longer exists")
            else:
                self.db.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                                list(fields.values()))

    def remove_record(self, table, name=None, record_id=None):
        if table not in ("contacts", "templates", "profiles"):
            raise ValueError("Unknown table")
        with self.db:
            if table == "contacts":
                if record_id is None:
                    raise ValueError("Contact removal must specify record_id")
                self.db.execute("DELETE FROM contacts WHERE id=?", (record_id,))
            else:
                self.db.execute(f"DELETE FROM {table} WHERE name=?", (name,))

    def archive_before(self, cutoff):
        with self.db:
            cur = self.db.execute("UPDATE mail SET previous_folder=folder, folder='Archive' WHERE folder IN ('Inbox','Sent') AND stored_at < ?", (cutoff,))
        return cur.rowcount

    def empty_trash(self):
        with self.db:
            self.db.execute("DELETE FROM attachments WHERE mail_id IN (SELECT id FROM mail WHERE folder='Trash')")
            cur = self.db.execute("DELETE FROM mail WHERE folder='Trash'")
        return cur.rowcount

    def purge_all_mail(self, include_seen=False):
        """Delete all local mail, attachments, and reports while preserving settings and non-mail records."""
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        counts = {"mail": 0, "attachments": 0, "mail_reports": 0, "pop_seen": 0}
        with self.db:
            if "attachments" in tables:
                counts["attachments"] = self.db.execute("DELETE FROM attachments").rowcount
            if "mail" in tables:
                counts["mail"] = self.db.execute("DELETE FROM mail").rowcount
            if "mail_reports" in tables:
                counts["mail_reports"] = self.db.execute("DELETE FROM mail_reports").rowcount
            if include_seen and "pop_seen" in tables:
                counts["pop_seen"] = self.db.execute("DELETE FROM pop_seen").rowcount
        return counts

    def import_white_pages(self, records, update_routes=False, update_details=False):
        from .whitepages import contact_address
        existing = {r["address"].split("@", 1)[0].upper(): r for r in self.records("contacts")}
        added = updated = skipped = 0
        with self.db:
            for record in records:
                call = record["call"].upper()
                address = contact_address(record)
                old = existing.get(call)
                notes = " · ".join(x for x in (record.get("postal", ""), record.get("qth", "")) if x)
                if old:
                    changes = {}
                    if update_routes and record["home"] and old["address"].upper() != address.upper():
                        changes["address"] = address
                    if update_details:
                        if old["name"] != (record["name"] or call):
                            changes["name"] = record["name"] or call
                        if old["notes"] != notes:
                            changes["notes"] = notes
                    if changes:
                        self.db.execute(f"UPDATE contacts SET {','.join(k+'=?' for k in changes)} WHERE id=?",
                                        [*changes.values(), old["id"]])
                        existing[call] = self.db.execute("SELECT * FROM contacts WHERE id=?", (old["id"],)).fetchone()
                        updated += 1
                    else:
                        skipped += 1
                    continue
                cur = self.db.execute("INSERT INTO contacts(name,address,notes) VALUES (?,?,?)",
                                      (record["name"] or call, address, notes))
                existing[call] = self.db.execute("SELECT * FROM contacts WHERE id=?", (cur.lastrowid,)).fetchone()
                added += 1
        return added, updated, skipped

