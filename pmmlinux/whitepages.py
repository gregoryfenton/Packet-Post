"""LinBPQ White Pages lookup and contact conversion."""
import re

DEFAULT_WP_PATTERN = (
    r"^\s*On\s+\d{6,7}\s+"
    r"(?P<call>[A-Z0-9][A-Z0-9-]{1,14})(?:/[A-Z0-9]+)?\s+@\s+"
    r"(?P<home>[A-Z0-9][A-Z0-9.#-]*)\s+zip\s+"
    r"(?P<postal>\S+)(?:\s+name\s+(?P<name>\S+))?(?:\s+(?P<qth>.*))?$"
)
DEFAULT_WP_COMMANDS = {
    "Callsign": "I {query}",
    "Home BBS": "I@ {query}",
    "ZIP/postcode": "IZ {query}",
}
WP_COMMAND_FIELDS = {
    "Callsign": "wp_call_command",
    "Home BBS": "wp_bbs_command",
    "ZIP/postcode": "wp_postal_command",
}
WP_GROUPS = {"call", "home", "name", "postal", "qth"}

_SKIP_LINE_RE = re.compile(
    r"^\s*(?:R:|@:|\$:|HEADER\b|BULLETIN\b|WP\b|de\s+[A-Z0-9-]+>)",
    re.IGNORECASE,
)
_CALL_RE = re.compile(r"^(?=[A-Z0-9-]{2,15}$)(?=.*[A-Z])[A-Z0-9-]+$", re.IGNORECASE)
_HOME_RE = re.compile(r"^[A-Z0-9][A-Z0-9.#-]*$", re.IGNORECASE)
_POSTAL_RE = re.compile(r"^(?:\d{5}(?:-\d{4})?|[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}|[A-Z]{1,2}\d{1,2})$", re.IGNORECASE)
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z.'-]{1,24}$")


def _log_wp(message):
    try:
        from . import consolelog  # type: ignore
        if hasattr(consolelog, "record"):
            consolelog.record(message)
            return
        if hasattr(consolelog, "log"):
            consolelog.log(message)
            return
    except Exception:
        pass
    print(message)


def _clean_qth(qth):
    text = (qth or "").strip()
    if not text:
        return ""
    tokens = [tok for tok in text.split() if tok != "?"]
    if len(tokens) >= 2 and tokens[0].lower() == "i":
        tokens = tokens[1:]
    return " ".join(tokens)


def _clean_field(value, upper=False):
    val = (value or "").strip()
    if val in ("", "?", "-"):
        return ""
    return val.upper() if upper else val


def validate_wp_settings(pattern, commands):
    compiled = re.compile(pattern, re.I)
    if not WP_GROUPS <= compiled.groupindex.keys():
        raise ValueError("Response pattern needs named groups call, home, name, postal and qth")
    for command in commands.values():
        if not command.strip() or any(c in command for c in "\r\n") or "{query}" not in command:
            raise ValueError("Each command must be one line and contain {query}")
        try:
            command.format(query="G4*")
        except (KeyError, IndexError, ValueError, AttributeError) as exc:
            raise ValueError(f"Invalid command template: {exc}") from exc


def wp_command(mode, query, config=None):
    if mode not in DEFAULT_WP_COMMANDS:
        raise ValueError("Choose a lookup type")
    query = query.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.#*-]{1,40}", query):
        raise ValueError("Enter a callsign, BBS or postcode pattern, optionally with *")
    template = getattr(config, WP_COMMAND_FIELDS[mode]) if config else DEFAULT_WP_COMMANDS[mode]
    return template.format(query=query)


def _parse_tabular_wp_line(line):
    """Fallback parser for LinBPQ interactive `I` / `I *` tabular output."""
    raw_tokens = line.strip().split()
    if len(raw_tokens) < 2:
        return None

    call = raw_tokens[0].split("/", 1)[0].upper()
    if not _CALL_RE.fullmatch(call):
        return None

    home_tok = raw_tokens[1].strip()
    if home_tok.lower() == "zip":
        return None

    home = ""
    rest = raw_tokens[2:]
    looks_like_home = (
        home_tok not in ("", "?", "-")
        and _HOME_RE.fullmatch(home_tok)
        and (
            "." in home_tok
            or "#" in home_tok
            or (len(raw_tokens) >= 3 and not _POSTAL_RE.fullmatch(raw_tokens[2]))
        )
    )
    if looks_like_home:
        home = home_tok.upper()
    else:
        rest = raw_tokens[1:]

    tail = " ".join(rest).strip()
    if re.search(r"\bzip\b", tail, re.IGNORECASE) and ("?" in tail or (tail.lower().count(call.lower()) >= 1 and "." not in home)):
        return None

    name = ""
    postal = ""
    qth_tokens = []

    if rest:
        tokens = [t for t in rest if t != "?"]
        is_comma_qth = len(tokens) >= 2 and tokens[0].endswith(",") and ("." in home or "#" in home)
        if tokens and not is_comma_qth and _NAME_RE.fullmatch(tokens[0].rstrip(",")) and tokens[0].lower() not in ("via", "zip"):
            name = tokens[0].rstrip(",")
            tokens = tokens[1:]
        if tokens and _POSTAL_RE.fullmatch(tokens[0]):
            postal = tokens[0].upper()
            tokens = tokens[1:]
        qth_tokens = tokens

    return {
        "call": call,
        "home": home,
        "name": name,
        "postal": postal,
        "qth": _clean_qth(" ".join(qth_tokens)),
    }


def parse_white_pages(text, pattern=DEFAULT_WP_PATTERN, allow_tabular_fallback=True):
    """Parse White Pages lines, supporting configured regexes and interactive I tables."""
    regex = re.compile(pattern, re.I)
    records = []
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip() or _SKIP_LINE_RE.match(line):
            continue
        match = regex.fullmatch(line)
        if match:
            call, home, name, postal, qth = (
                (match.group(k) or "").strip() for k in ("call", "home", "name", "postal", "qth")
            )
            call_u = call.split("/", 1)[0].upper()
            if not _CALL_RE.fullmatch(call_u):
                continue
            home_u = _clean_field(home, upper=True)
            if home_u and not _HOME_RE.fullmatch(home_u):
                continue
            records.append({
                "call": call_u,
                "home": home_u,
                "name": _clean_field(name),
                "postal": _clean_field(postal),
                "qth": _clean_qth(qth),
            })
            continue

        if allow_tabular_fallback:
            fallback = _parse_tabular_wp_line(line)
            if fallback:
                records.append(fallback)
    return records


def contact_address(record):
    call = (record.get("call") or "").strip().upper()
    home = (record.get("home") or "").strip().upper()
    return f"{call}@{home}" if home else call


def _is_safe_wp_route(record, existing_address=""):
    call = str(record.get("call") or "").strip().upper()
    home = str(record.get("home") or "").strip().upper()
    if not call or not home:
        return False
    home_call = home.split(".", 1)[0].split("#", 1)[0]
    if home_call == call:
        return False
    existing_upper = (existing_address or "").strip().upper()
    if "#" in existing_upper and "#" not in home:
        return False
    return True


def ingest_wp_bulletin(store, msg, pattern=DEFAULT_WP_PATTERN, update_routes=True, update_details=False):
    """Parse an incoming WP bulletin and merge records into store.contacts."""
    try:
        to_addr = str(msg.get("to") or msg.get("to_addr") or msg.get("recipient") or "").strip().upper()
        if not (to_addr == "WP" or to_addr.startswith("WP@")):
            return None

        raw_body = msg.get("raw_body")
        body = msg.get("body")
        if isinstance(body, (bytes, bytearray)):
            text = body.decode("latin-1", errors="replace")
        elif isinstance(body, str) and body:
            text = body
        elif isinstance(raw_body, (bytes, bytearray)):
            text = raw_body.decode("latin-1", errors="replace")
        else:
            return None

        records = parse_white_pages(text, pattern=pattern, allow_tabular_fallback=False)
        if not records:
            return None

        existing = {}
        try:
            for row in store.records("contacts"):
                addr = str(row["address"] or "").strip().upper()
                if "@" in addr:
                    existing[addr.split("@", 1)[0]] = addr
        except Exception:
            existing = {}

        safe_records = []
        dropped = 0
        for rec in records:
            call = str(rec.get("call") or "").strip().upper()
            if _is_safe_wp_route(rec, existing.get(call, "")):
                safe_records.append(rec)
            else:
                dropped += 1

        if not safe_records:
            _log_wp(f"[WP] Skipped {to_addr}: {dropped} unsafe route(s) filtered")
            return 0, 0, dropped

        added, updated, skipped = store.import_white_pages(
            safe_records,
            update_routes=update_routes,
            update_details=update_details,
        )
        skipped += dropped
        _log_wp(f"[WP] Imported from {to_addr}: +{added} / ~{updated} / ={skipped}")
        return added, updated, skipped
    except Exception as exc:
        _log_wp(f"[WP] Ingest error: {exc}")
        return None

