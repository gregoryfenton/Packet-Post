import base64
import unittest

from pmmlinux.sevenplus import (
    _7P_BYTES,
    _7P_MAP,
    decode_7plus,
    encode_7plus,
    group_bulletins,
    parse_part_info,
)


def _replace_tail(line, line_no, checksum):
    tail_val = ((line_no & 0xFFFF) << 14) | (checksum & 0x3FFF)
    tail = bytearray()
    for _ in range(5):
        tail_val, rem = divmod(tail_val, 216)
        tail.append(_7P_BYTES[rem])
    return line[:64] + tail.decode("latin-1")


class SevenPlusTests(unittest.TestCase):
    def test_multipart_round_trip(self):
        payload = bytes(i % 256 for i in range(4000))
        parts = encode_7plus("sample.bin", payload, lines_per_part=20)
        self.assertGreater(len(parts), 1)
        filename, decoded, warnings = decode_7plus([body for _, body in parts])
        self.assertEqual(filename, "SAMPLE.BIN")
        self.assertEqual(decoded, payload)
        self.assertEqual(warnings, [])

    def test_corrupted_checksum_tail_warns(self):
        parts = encode_7plus("test.bin", bytes(range(256)), lines_per_part=54)
        lines = parts[0][1].splitlines()
        bad_ch = _7P_BYTES[(_7P_MAP[lines[3][64]] + 1) % 216]
        lines[3] = lines[3][:64] + chr(bad_ch) + lines[3][65:]
        _, _, warnings = decode_7plus(["\n".join(lines)])
        self.assertTrue(any("checksum" in w.lower() for w in warnings), warnings)

    def test_unexpected_line_number_warns(self):
        parts = encode_7plus("test.bin", bytes(range(124)), lines_per_part=54)
        lines = parts[0][1].splitlines()
        # Recompute the valid checksum for line 0 bytes, but stamp line_no=7.
        chunk0 = bytes(range(62))
        csum = 0
        for b in chunk0:
            csum = ((csum << 1) | ((csum >> 13) & 1)) & 0x3FFF
            csum = (csum + b) & 0x3FFF
        lines[3] = _replace_tail(lines[3], line_no=7, checksum=csum)
        _, decoded, warnings = decode_7plus(["\n".join(lines)])
        self.assertEqual(decoded, bytes(range(124)))
        self.assertTrue(any("line number" in w.lower() for w in warnings), warnings)

    def test_plain_and_hex_text_do_not_false_positive_as_base64(self):
        samples = [
            ["ABCDEFGHIJKLMNOPQRST\n"],
            ["deadbeef12345678\n"],
            ["deadbeef12345678deadbeef12345678\n"],
            ["================\n"],
            ["Visit https://example.com/somepath for details"],
        ]
        for bodies in samples:
            with self.subTest(bodies=bodies):
                name, _, warnings = decode_7plus(bodies)
                self.assertEqual(name, "joined_bulletin.txt")
                self.assertTrue(any("no 7plus or base64" in w.lower() for w in warnings))

    def test_valid_base64_fallback_still_decodes(self):
        raw = bytes(range(96))
        encoded = base64.b64encode(raw).decode("ascii")
        wrapped = "\n".join(encoded[i : i + 64] for i in range(0, len(encoded), 64))
        name, data, warnings = decode_7plus([wrapped])
        self.assertEqual(name, "decoded.bin")
        self.assertEqual(data, raw)
        self.assertTrue(any("base64" in w.lower() for w in warnings))

    def test_date_and_ratio_titles_ignored(self):
        for title in ("Meeting 12/26", "Weekly Net 04/12", "Status 3/4", "Notes [1/2)"):
            with self.subTest(title=title):
                self.assertIsNone(parse_part_info(title))
        rows = [
            {"sender": "G4ABC", "subject": "Meeting 12/26"},
            {"sender": "G4ABC", "subject": "Weekly Net 04/12"},
        ]
        self.assertEqual(group_bulletins(rows), {})

    def test_explicit_multipart_titles_match(self):
        self.assertEqual(parse_part_info("7+ TEST.ZIP 1/3")[0], "7p:TEST.ZIP:3")
        self.assertEqual(parse_part_info("Doc (1/3)")[0], "gen:doc:3")
        self.assertEqual(parse_part_info("Report [2/4]")[0], "gen:report:4")
        self.assertEqual(parse_part_info("Newsletter part 1/3")[0], "gen:newsletter:3")
        self.assertEqual(parse_part_info("File pt. 2 of 5")[0], "gen:file:5")


if __name__ == "__main__":
    unittest.main()
