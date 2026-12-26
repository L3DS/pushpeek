"""Synthetic regressions from the independent review of 0.2."""
import contextlib
import io
import unittest
import zipfile
import zlib

import pushpeek as peek


TOKEN = b"ghp" + b"_" + b"Za42" * 9
MAIL = "quib" + "@sprocket.notreal"


def package(name, data, comment=b""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        info = zipfile.ZipInfo(name)
        archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        archive.comment = comment
    return out.getvalue()


def pdf(page, info=b""):
    encoded = zlib.compress(b"BT " + page + b" ET")
    return (b"%PDF-1.5\n1 0 obj\n<< /Filter /FlateDecode /Length " + str(len(encoded)).encode()
            + b" >>\nstream\n" + encoded + b"\nendstream\nendobj\n2 0 obj\n<<"
            + info + b">>\nendobj\n%%EOF")


def box(kind, data):
    return (8 + len(data)).to_bytes(4, "big") + kind + data


def rules(path, data):
    return {rule for _, rule, _, _ in peek.check_payload("100644", path, data, None)}


class Review(unittest.TestCase):
    def test_json_filename_does_not_print_address_when_content_triggers_stop(self):
        path = MAIL + ".json"
        check = peek.Check(None, [])
        for level, rule, line, reason in peek.check_payload("100644", path, TOKEN, None):
            check.add(level, rule, path, line, reason)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(peek.report(check, False, "review", False), 1)
        self.assertNotIn(MAIL, output.getvalue())

    def test_office_indented_formatting_runs(self):
        for sep in (b"", b"\n  "):
            doc = (b'<w:p xmlns:w="urn:sample"><w:r><w:t>' + TOKEN[:9] + b'</w:t></w:r>'
                   + sep + b'<w:r><w:t>' + TOKEN[9:] + b'</w:t></w:r></w:p>')
            self.assertIn("secret", rules("letter.docx", package("word/document.xml", doc)))

    def test_zip_comment(self):
        self.assertIn("secret", rules("bundle.zip", package("note", b"ok", TOKEN)))

    def test_damaged_member_still_has_a_private_name(self):
        data = bytearray(package(".env", b"note"))
        crc = data.index(b"PK\x01\x02") + 16
        data[crc] ^= 1
        found = rules("bundle.zip", bytes(data))
        self.assertIn("unchecked", found)
        self.assertIn("private-file", found)

    def test_inconsistent_zip_empty_directory(self):
        data = package("note", TOKEN)
        self.assertEqual(data[-22:-18], b"PK\x05\x06")
        damaged = data[:-18] + bytes(18)
        self.assertIn("unchecked", rules("bundle.zip", damaged))

    def test_pdf_adjacent_text_show_operators(self):
        body = b"(" + TOKEN[:8] + b") Tj (" + TOKEN[8:] + b") Tj"
        self.assertIn("secret", rules("sheet.pdf", pdf(body)))

    def test_pdf_escaped_author_name(self):
        # PDF name escapes use # and two hex digits. #74 is the letter t.
        info = b"/Au#74hor <" + TOKEN.hex().encode() + b">"
        self.assertTrue({"pdf-author", "secret"} <= rules("sheet.pdf", pdf(b"(ok) Tj", info)))

    def test_movie_utf16_author(self):
        for encoding in ("utf-8", "utf-16-be"):
            body = TOKEN if encoding == "utf-8" else b"\xfe\xff" + TOKEN.decode().encode(encoding)
            author = box(b"auth", bytes(4) + b"\x15\xc7" + body + bytes(1 if encoding == "utf-8" else 2))
            movie = box(b"ftyp", b"mp42" + bytes(4)) + box(b"moov", box(b"udta", author))
            self.assertIn("secret", rules("clip.mp4", movie))

    def test_movie_header_only(self):
        self.assertIn("unchecked", rules("clip.mov", box(b"ftyp", b"qt  " + bytes(4))))

    def test_address_in_line_comment(self):
        self.assertIn("email", rules("note.js", ("//" + MAIL).encode()))

    def test_note_encoding_fallback(self):
        for encoding in (b"undefined", b"utf-8\x00bad"):
            with self.subTest(encoding=encoding):
                header = b"tree " + b"f" * 40 + b"\nencoding " + encoding + b"\n\n"
                _, text = peek.open_note(header + TOKEN)
                self.assertIn("secret", {r for _, r, _, _ in peek.check_text(text, None)})


if __name__ == "__main__":
    unittest.main()
