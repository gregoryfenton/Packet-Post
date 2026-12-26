"""7PLUS and multi-part packet bulletin reassembly and decoding."""
import base64
from dataclasses import dataclass
import re

_SEVENPLUS_SUBJ = re.compile(
    r"^(?:7\+|7PLUS)\s+(?P<name>\S+)\s+(?P<part>\d+)\s*/\s*(?P<total>\d+)\b",
    re.I,
)
_GENERIC_SUBJ = re.compile(
    r"^(?P<prefix>.*?)\s*(?:"
    r"\((?P<pa_part>\d+)\s*/\s*(?P<pa_total>\d+)\)"
    r"|\[(?P<br_part>\d+)\s*/\s*(?P<br_total>\d+)\]"
    r"|(?:part|pt\.?)\s*(?P<kw_part>\d+)\s*(?:/|of)\s*(?P<kw_total>\d+)"
    r")\s*$",
    re.I,
)

# Standard 7PLUS v2.x 216-byte alphabet: 0x21..0xFC excluding {0x2A, 0x7F, 0x91, 0x93}
_7P_BYTES = [b for b in range(0x21, 0xFD) if b not in (0x2A, 0x7F, 0x91, 0x93)]
_7P_MAP = {chr(b): idx for idx, b in enumerate(_7P_BYTES)}


@dataclass
class MultipartGroup:
    key: str
    filename: str
    sender: str
    total: int
    parts: dict  # {part_num: row_dict}
    is_sevenplus: bool

    @property
    def missing(self):
        return [p for p in range(1, self.total + 1) if p not in self.parts]

    @property
    def complete(self):
        return len(self.missing) == 0


def parse_part_info(subject):
    """Return (group_key, filename, part_num, total_parts, is_sevenplus) or None."""
    s = subject.strip()
    m = _SEVENPLUS_SUBJ.match(s)
    if m:
        name = m.group("name").strip()
        part = int(m.group("part"))
        total = int(m.group("total"))
        if 1 <= part <= total and total >= 2:
            return (f"7p:{name.upper()}:{total}", name, part, total, True)
    m = _GENERIC_SUBJ.match(s)
    if m:
        prefix = m.group("prefix").strip()
        part = int(m.group("pa_part") or m.group("br_part") or m.group("kw_part"))
        total = int(m.group("pa_total") or m.group("br_total") or m.group("kw_total"))
        if prefix and 1 <= part <= total and total >= 2:
            clean = re.sub(r"[^A-Za-z0-9._-]+", "_", prefix).strip("_") or "multipart.txt"
            return (f"gen:{prefix.casefold()}:{total}", clean, part, total, False)
    return None


def group_bulletins(rows):
    """Group multi-part bulletin rows by (sender, series_key)."""
    groups = {}
    for row in rows:
        info = parse_part_info(row["subject"])
        if not info:
            continue
        key, filename, part, total, is_7p = info
        full_key = f"{row['sender'].upper()}|{key}"
        grp = groups.get(full_key)
        if grp is None:
            grp = MultipartGroup(
                key=full_key,
                filename=filename,
                sender=row["sender"],
                total=total,
                parts={},
                is_sevenplus=is_7p,
            )
            groups[full_key] = grp
        grp.parts[part] = row
    return groups


def find_group_for_row(rows, target_row):
    """Return the MultipartGroup containing target_row, or None."""
    info = parse_part_info(target_row["subject"])
    if not info:
        return None
    full_key = f"{target_row['sender'].upper()}|{info[0]}"
    return group_bulletins(rows).get(full_key)


def _decode_7plus_line_checked(line):
    """
    Decode one 69-char 7PLUS v2.x line (16 x 4 base-216 chars = 16 x 31-bit words = 62 bytes,
    plus 5 trailing line-number/CRC chars).
    Returns (decoded_bytes, line_no_or_none, checksum_ok) or None if the data chars are invalid.
    """
    if len(line) < 64:
        return None
    vals = []
    for ch in line[:64]:
        v = _7P_MAP.get(ch)
        if v is None:
            return None
        vals.append(v)

    out = bytearray()
    bitbuf = 0
    bitcnt = 0
    for g in range(16):
        c = vals[g * 4 : g * 4 + 4]
        w31 = c[0] + c[1] * 216 + c[2] * (216 ** 2) + c[3] * (216 ** 3)
        bitbuf = (bitbuf << 31) | (w31 & 0x7FFFFFFF)
        bitcnt += 31
        while bitcnt >= 8:
            bitcnt -= 8
            out.append((bitbuf >> bitcnt) & 0xFF)
            bitbuf &= (1 << bitcnt) - 1

    if len(line) < 69:
        return bytes(out), None, False
    tail_val = 0
    for ch in reversed(line[64:69]):
        v = _7P_MAP.get(ch)
        if v is None:
            return bytes(out), None, False
        tail_val = tail_val * 216 + v
    line_no = (tail_val >> 14) & 0xFFFF
    expected_csum = tail_val & 0x3FFF
    csum = 0
    for b in out:
        csum = ((csum << 1) | ((csum >> 13) & 1)) & 0x3FFF
        csum = (csum + b) & 0x3FFF
    return bytes(out), line_no, (csum == expected_csum)


def _decode_7plus_line(line):
    """
    Decode one 69-char 7PLUS v2.x line (16 x 4 base-216 chars = 16 x 31-bit words = 62 bytes,
    plus 5 trailing line-number/CRC chars).
    """
    result = _decode_7plus_line_checked(line)
    return result[0] if result is not None else None


def _looks_like_base64_lines(all_lines):
    """Return candidate Base64 lines only when they strongly resemble encoded payload."""
    b64_re = re.compile(r"^[A-Za-z0-9+/]+[=]{0,2}$")
    hex_re = re.compile(r"^[0-9A-Fa-f]+$")
    candidates = []
    for raw in all_lines:
        s = raw.strip()
        if len(s) < 20 or len(s) % 4 != 0:
            continue
        if not b64_re.fullmatch(s):
            continue
        if hex_re.fullmatch(s) or s.isalpha() and (s.isupper() or s.islower()):
            continue
        candidates.append(s)
    if not candidates:
        return []
    joined = "".join(candidates)
    has_mixed_classes = (
        any(c.islower() for c in joined) and any(c.isupper() for c in joined)
        or any(c.isdigit() for c in joined) and any(c.isalpha() for c in joined)
        or any(c in "+/=" for c in joined)
    )
    if not has_mixed_classes:
        return []
    if len(candidates) >= 2:
        return candidates
    only = candidates[0]
    if len(only) >= 24 and (only.endswith("=") or "+" in only or "/" in only):
        return candidates
    return []


def decode_7plus(bodies):
    """
    Decode a sequence of 7PLUS bulletin bodies into (filename, data_bytes, warnings).
    Falls back to Base64 or plain concatenation if no go_7+ header is found.
    """
    all_lines = []
    for body in bodies:
        all_lines.extend(body.replace("\r\n", "\n").replace("\r", "\n").split("\n"))

    filename = ""
    declared_size = None
    in_block = False
    out = bytearray()
    found_7p = False
    had_replacement = False
    expected_line_no = 0
    bad_checksum_lines = 0
    bad_lineno_lines = 0

    header_re = re.compile(
        r"^go_7\+\.?\s*\d+\s+of\s+\d+\s+(?P<name>\S+)\s+(?P<size>\d+)\b", re.I
    )

    for raw_line in all_lines:
        sline = raw_line.strip()
        if not sline:
            continue
        hm = header_re.match(sline)
        if hm:
            found_7p = True
            in_block = True
            expected_line_no = 0
            if not filename:
                filename = hm.group("name").strip()
            if declared_size is None:
                declared_size = int(hm.group("size"))
            continue
        if sline.lower().startswith("stop_7+"):
            in_block = False
            continue
        if not in_block:
            continue

        if "\ufffd" in raw_line:
            had_replacement = True

        result = _decode_7plus_line_checked(raw_line)
        if result is not None:
            chunk, line_no, checksum_ok = result
            if not checksum_ok:
                bad_checksum_lines += 1
            elif line_no is not None and line_no != expected_line_no:
                bad_lineno_lines += 1
            expected_line_no += 1
            out.extend(chunk)

    warnings = []
    if found_7p:
        if had_replacement:
            warnings.append(
                "Some high-ASCII 7PLUS bytes were replaced with U+FFFD."
            )
        if bad_checksum_lines:
            warnings.append(
                f"{bad_checksum_lines} 7PLUS line(s) failed trailing checksum verification."
            )
        if bad_lineno_lines:
            warnings.append(
                f"{bad_lineno_lines} 7PLUS line(s) had unexpected line numbers."
            )
        if declared_size is not None:
            if len(out) < declared_size:
                warnings.append(
                    f"Decoded {len(out)} bytes, expected {declared_size} bytes (truncated)."
                )
            else:
                del out[declared_size:]
        return filename or "decoded.bin", bytes(out), warnings

    # Fallback 1: try Base64 payload across parts
    b64_lines = _looks_like_base64_lines(all_lines)
    if b64_lines:
        try:
            data = base64.b64decode("".join(b64_lines), validate=True)
            if data:
                warnings.append("Decoded as multi-part Base64 (no go_7+ header found).")
                return "decoded.bin", data, warnings
        except Exception:
            pass

    # Fallback 2: plain text join
    warnings.append("No 7PLUS or Base64 blocks found; joined raw text bodies.")
    joined = "\n\n".join(b.strip() for b in bodies).encode("utf-8")
    return "joined_bulletin.txt", joined, warnings


def _path_name(filename: str) -> str:
    return filename.replace("\\", "/").split("/")[-1]


def encode_7plus_line(chunk62: bytes, line_no: int) -> bytes:
    """Encode up to 62 bytes into a 69-byte 7PLUS v2.x line."""
    padded = chunk62.ljust(62, b"\x00")
    bitbuf = 0
    bitcnt = 0
    out = bytearray()
    for b in padded:
        bitbuf = (bitbuf << 8) | b
        bitcnt += 8
        while bitcnt >= 31:
            bitcnt -= 31
            w31 = (bitbuf >> bitcnt) & 0x7FFFFFFF
            bitbuf &= (1 << bitcnt) - 1
            for _ in range(4):
                w31, rem = divmod(w31, 216)
                out.append(_7P_BYTES[rem])
    csum = 0
    for b in padded:
        csum = ((csum << 1) | ((csum >> 13) & 1)) & 0x3FFF
        csum = (csum + b) & 0x3FFF
    tail_val = ((line_no & 0xFFFF) << 14) | csum
    for _ in range(5):
        tail_val, rem = divmod(tail_val, 216)
        out.append(_7P_BYTES[rem])
    return bytes(out)


def encode_7plus(filename: str, data: bytes, lines_per_part: int = 54) -> list[tuple[str, str]]:
    """Split and encode binary data into [(subject, body), ...] 7PLUS v2.x parts."""
    clean_name = re.sub(r"[^A-Za-z0-9._-]", "_", _path_name(filename)).upper()[:12] or "FILE.BIN"
    total_size = len(data)
    if total_size == 0:
        raise ValueError("Cannot 7PLUS-encode an empty file")

    chunks = [data[i : i + 62] for i in range(0, total_size, 62)]
    part_groups = [chunks[i : i + lines_per_part] for i in range(0, len(chunks), lines_per_part)]
    total_parts = len(part_groups)
    parts_out = []

    for p_idx, group in enumerate(part_groups, start=1):
        part_bytes = len(group) * 64
        header = (
            f" go_7+. {p_idx:03d} of {total_parts:03d} {clean_name} "
            f"{total_size:07d} {part_bytes:04X} {len(group):03X} (7PLUS v2.1) "
        ).encode("latin-1") + b"\xb0\xb1\xb2\xdb\x23\x23"
        body_lines = [f"{clean_name} {p_idx} of {total_parts}", "", header.decode("latin-1")]
        for l_idx, c62 in enumerate(group):
            body_lines.append(encode_7plus_line(c62, l_idx).decode("latin-1"))
        stem = clean_name.rsplit(".", 1)[0] if "." in clean_name else clean_name
        footer = (
            f" stop_7+. ({stem}.P{p_idx:02d}/{total_parts:02d})"
        ).ljust(62).encode("latin-1") + b"\xb0\xb1\xb2\xdb\x21\x21\x21"
        body_lines.append(footer.decode("latin-1"))
        subject = f"7+ {clean_name} {p_idx}/{total_parts}"
        parts_out.append((subject, "\n".join(body_lines)))
    return parts_out


def build_image_preview(parent, filename: str, data: bytes, max_size=(460, 320)):
    """Return a Tk Label with a scaled image preview if data is a supported image, else None."""
    import io
    import tkinter as tk
    from tkinter import ttk

    ext = _path_name(filename).lower().rsplit(".", 1)[-1] if "." in _path_name(filename) else ""
    if ext not in ("jpg", "jpeg", "png", "gif", "bmp", "webp", "ppm", "pgm"):
        return None
    try:
        from PIL import Image, ImageTk
        img = Image.open(io.BytesIO(data))
        img.thumbnail(max_size)
        photo = ImageTk.PhotoImage(img, master=parent)
        lbl = ttk.Label(parent, image=photo)
        lbl._preview_photo = photo
        return lbl
    except Exception:
        pass
    if ext in ("png", "gif", "ppm", "pgm"):
        try:
            photo = tk.PhotoImage(master=parent, data=base64.b64encode(data).decode("ascii"))
            lbl = ttk.Label(parent, image=photo)
            lbl._preview_photo = photo
            return lbl
        except Exception:
            pass
    return None
