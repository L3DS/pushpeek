"""Small synthetic PDF objects. No renderer or files on disk needed."""
import unittest
import zlib
from unittest.mock import patch

import pushpeek as peek


def pdf(*objects):
    rows = (b"%d 0 obj\n" % i + obj + b"\nendobj\n" for i, obj in enumerate(objects, 1))
    return b"%PDF-1.5\n" + b"".join(rows) + b"%%EOF"


def stream(body, attrs=b"", compressed=False):
    if compressed:
        body = zlib.compress(body)
        attrs += b" /Filter [/FlateDecode]"
    return b"<< /Length %d " % len(body) + attrs + b">>\r\nstream\r\n" + body + b"\nendstream"


PAGE = stream(b"BT (hello) Tj ET")
MAIL = b"quill" + b"@" + b"mock.notreal"
KEY = b"ghp" + b"_" + b"b4D6" * 10


class PDF(unittest.TestCase):
    def scan(self, data):
        findings = list(peek.check_pdf(data, peek.Words(["Copper Kite"])))
        for level, rule, line, reason in findings:
            self.assertEqual(line, 0)
            for value in (MAIL.decode(), KEY.decode(), "Copper", "Quill"):
                self.assertNotIn(value, reason)
            if rule == "unchecked":
                self.assertIn("PDF not checked", reason)
        return {(level, rule) for level, rule, _, _ in findings}

    def test_plain_and_compressed_text(self):
        for compress in (False, True):
            body = rb"BT (nested (text) \(more\) Copper\040Kite) Tj [ (quill) -20 (\100mock.notreal) ] TJ ET"
            self.assertEqual(self.scan(pdf(stream(body, compressed=compress))),
                             {("STOP", "private-word"), ("LOOK", "email")})

    def test_hex_and_literal_strings_in_one_array(self):
        body = b"BT [<" + KEY[:4].hex().encode() + b">(" + KEY[4:] + b")] TJ ET"
        page = stream(zlib.compress(body), b"/Filter/FlateDecode")
        self.assertEqual(self.scan(pdf(page)), {("STOP", "secret")})

    def test_metadata_including_utf16_author(self):
        author = ("\ufeffCopper Kite").encode("utf-16-be").hex().encode()
        info = b"<</Author<" + author + b">/Title(" + MAIL + b")/Subject(" + KEY + b")>>"
        for obj in (info, stream(info, b"/Type/ObjStm", compressed=True)):
            self.assertEqual(self.scan(pdf(PAGE, obj)),
                             {("LOOK", "pdf-author"), ("STOP", "private-word"), ("STOP", "secret"),
                              ("LOOK", "email")})

    def test_empty_author_and_harmless_lookalikes(self):
        info = b"<</Author(  )/Author<>/AuthorName(Quill)/Title(/Author \\(Quill\\))>>"
        page = stream(b"BT (contact@example.invalid) Tj (/Encrypt) Tj ET")
        self.assertEqual(self.scan(pdf(info, page)), set())

    def test_stream_boundaries_and_binary_trailer_ids(self):
        page = stream(b"BT (endstream) Tj (" + MAIL + b") Tj ET")
        other = b"<</Length 9 0 R>>\nstream\nBT (Copper Kite) Tj ET\nendstream"
        data = pdf(page, other).replace(b"%%EOF", b"trailer <</ID[<010000EA><010000EA>]>>\n%%EOF")
        self.assertEqual(self.scan(data), {("LOOK", "email"), ("STOP", "private-word")})

    def test_metadata_stream_is_scanned_but_does_not_count_as_a_page(self):
        xml = stream(b"<title>" + MAIL + b"</title>", b"/Type/Metadata /Subtype/XML", compressed=True)
        self.assertEqual(self.scan(pdf(xml)), {("LOOK", "email"), ("LOOK", "unchecked")})

    def test_metadata_does_not_count_as_readable_page_text(self):
        image = stream(b"BT (Copper Kite) Tj ET", b"/Subtype/Image")
        self.assertEqual(self.scan(pdf(b"<</Author(Quill)>>", image)),
                         {("LOOK", "pdf-author"), ("LOOK", "unchecked")})

    def test_unreadable_or_only_partly_readable(self):
        for data in (b"garbage", pdf(), pdf(PAGE, b"<</Encrypt 9 0 R>>"), pdf(stream(b"BT ( ) Tj ET")),
                     pdf(PAGE, stream(b"x", b"/Filter/FlateDecode")), pdf(PAGE, b"<<>>\nstream\nunfinished"),
                     pdf(PAGE, stream(b"BT <00AB01FF> Tj ET")), pdf(PAGE, stream(b"BT (unfinished")),
                     pdf(PAGE, stream(b"x", b"/Filter[/ASCII85Decode /FlateDecode]"))):
            with self.subTest(data=data):
                self.assertIn(("LOOK", "unchecked"), self.scan(data))

    def test_total_expansion_is_limited_across_streams(self):
        page = stream(b"BT (hello) Tj ET" + b" " * 600, compressed=True)
        with patch.object(peek, "PDF_LIMIT", 1024):
            self.assertEqual(self.scan(pdf(page)), set())
            self.assertIn(("LOOK", "unchecked"), self.scan(pdf(page, page)))

    def test_overflow_stops_before_another_inflate(self):
        over = stream(b"x" * 65, compressed=True)
        after = stream(b"BT (" + KEY + b") Tj ET", compressed=True)
        with patch.object(peek, "PDF_LIMIT", 64):
            self.assertEqual(self.scan(pdf(over, after)), {("LOOK", "unchecked")})

    def test_truncated_compressed_stream_does_not_pass(self):
        packed = zlib.compress(b"BT (hello) Tj ET")
        self.assertEqual(self.scan(pdf(PAGE, stream(packed[:-2], b"/Filter/FlateDecode"))),
                         {("LOOK", "unchecked")})
