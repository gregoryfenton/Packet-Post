"""LinBPQ White Pages lookup and contact conversion."""
import re

DEFAULT_WP_PATTERN = (
    r"^\s*(?P<call>[A-Z0-9][A-Z0-9-]{1,15}) {2}"
    r"(?P<home>\S*) (?P<name>\S*) (?P<postal>\S*) (?P<qth>.*)$"
)
DEFAULT_WP_COMMANDS = {"Callsign": "I {query}", "Home BBS": "I@ {query}", "ZIP/postcode": "IZ {query}"}
WP_COMMAND_FIELDS = {"Callsign": "wp_call_command", "Home BBS": "wp_bbs_command",
                     "ZIP/postcode": "wp_postal_command"}
WP_GROUPS = {"call", "home", "name", "postal", "qth"}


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


def parse_white_pages(text, pattern=DEFAULT_WP_PATTERN):
    """Parse configured White Pages lines, preserving empty fields."""
    regex = re.compile(pattern, re.I)
    records = []
    for line in text.splitlines():
        # LinBPQ prints "%s  %s %s %s %s": two spaces after the
        # callsign, then one separator per field. Collapsing spaces loses
        # empty fields and shifts the free-text QTH into the wrong column.
        match = regex.fullmatch(line)
        if not match:
            continue
        call, home, name, postal, qth = (match.group(k) or "" for k in ("call", "home", "name", "postal", "qth"))
        call, home, name, postal, qth = (v.strip() for v in (call, home, name, postal, qth))
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,15}", call, re.I):
            continue
        if not any(c.isdigit() for c in call):
            continue
        if home not in ("", "?", "-") and not re.fullmatch(r"[A-Z0-9][A-Z0-9.#-]*", home, re.I):
            continue
        records.append(dict(call=call.upper(), home="" if home in ("", "?", "-") else home.upper(),
                            name="" if name == "?" else name,
                            postal="" if postal == "?" else postal,
                            qth="" if qth.strip() == "?" else qth.strip()))
    return records


def contact_address(record):
    return record["call"] + ("@" + record["home"] if record["home"] else "")
