"""Local message utilities and printable packet forms."""
import csv
import html
import json
from pathlib import Path
import re
import tempfile
import webbrowser


def thread_subject(subject):
    return re.sub(r"^(?:(?:re|fw|fwd)\s*:\s*)+", "", subject.strip(), flags=re.I).casefold()


def nts_check(text, arl=False):
    """Count whitespace-separated groups in the radiogram text."""
    count = len(text.split())
    return ("ARL " if arl else "") + str(count)


def format_nts(fields):
    f = lambda key: fields.get(key, "").strip()
    check = nts_check(f("Text"), bool(fields.get("ARL")))
    return (f"{f('Number')} {f('Precedence')} {f('Handling')} {f('Origin')} {check} "
            f"{f('Place')} {f('Time')} {f('Date')}\n\n{f('Address')}\n\n{f('Text')}\n\n{f('Signature')}\n")


def format_ics213(fields):
    f = lambda key: fields.get(key, "").strip()
    return (f"ICS 213 GENERAL MESSAGE\nIncident: {f('Incident')}\nTo: {f('To')}\n"
            f"From: {f('From')}\nSubject: {f('Subject')}\nDate/time: {f('Date/time')}\n\n"
            f"Message:\n{f('Message')}\n\nApproved by: {f('Approved by')}\n"
            f"Reply: {f('Reply')}\n")


def format_ics309(incident, period, station, operator, rows):
    lines = ["ICS 309 COMMUNICATIONS LOG", f"Incident: {incident}", f"Operational period: {period}",
             f"Station: {station}", f"Operator: {operator}", "", "Date/time | From | To | Subject"]
    lines.extend(f"{r['date']} | {r['sender']} | {r['recipient']} | {r['subject']}" for r in rows)
    return "\n".join(lines) + "\n"


def export_mail(rows, path, fmt):
    fields = ("folder", "number", "bid", "kind", "sender", "recipient", "subject", "body", "date")
    records = [{key: row[key] for key in fields} for row in rows]
    with Path(path).open("w", encoding="utf-8", newline="") as out:
        if fmt == "json":
            json.dump(records, out, ensure_ascii=False, indent=2)
        elif fmt == "csv":
            writer = csv.DictWriter(out, fieldnames=fields)
            writer.writeheader()
            writer.writerows(records)
        elif fmt == "txt":
            for r in records:
                out.write(f"From: {r['sender']}\nTo: {r['recipient']}\nDate: {r['date']}\n"
                          f"Subject: {r['subject']}\n\n{r['body']}\n\n{'-' * 60}\n\n")
        else:
            raise ValueError("Unknown export format")


def import_mail(path):
    path = Path(path)
    with path.open(encoding="utf-8", newline="") as source:
        if path.suffix.lower() == ".json":
            rows = json.load(source)
        elif path.suffix.lower() == ".csv":
            rows = list(csv.DictReader(source))
        else:
            raise ValueError("Import a JSON or CSV mail export")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Expected a list of messages")
    # Imported mail is local archive material and cannot be sent or deleted on a BBS.
    return [dict(folder="Archive", previous_folder="Inbox", kind=r.get("kind") if r.get("kind") in ("P", "B", "T") else "P",
                 sender=str(r.get("sender") or ""), recipient=str(r.get("recipient") or ""),
                 subject=str(r.get("subject") or ""), body=str(r.get("body") or ""),
                 date=str(r.get("date") or "")) for r in rows]


def print_text(title, text):
    """Open a printable local HTML page in the default browser."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".html", prefix="pmmlinux-print-", delete=False) as f:
        f.write("<!doctype html><meta charset='utf-8'><title>" + html.escape(title) +
                "</title><style>body{font:12pt sans-serif;margin:2cm}pre{white-space:pre-wrap;font:inherit}</style>"
                "<h1>" + html.escape(title) + "</h1><pre>" + html.escape(text) + "</pre>")
        path = Path(f.name)
    webbrowser.open(path.as_uri())
    return path
