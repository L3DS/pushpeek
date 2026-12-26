"""Exercise the format readers through the Git command and its normal report."""
import io
import unittest
import zipfile
import zlib

import pushpeek
from test_pushpeek import AWS, MAIL, Case, photo


def archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for name, data in files.items():
            package.writestr(name, data)
    return out.getvalue()


def atom(kind, data):
    return (len(data) + 8).to_bytes(4, "big") + kind + data


class Formats(Case):
    def test_deleted_package_with_nested_private_files(self):
        content = zlib.compress(b"BT (" + AWS.encode() + b") Tj ET")
        document = (b"%%PDF-1.4\n1 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content)
                    + content + b"\nendstream\nendobj\n%%EOF\n")
        inner = archive({".env": "", "team.jpg": photo(True), "plan.pdf": document})
        self.commit({"package.zip": archive({MAIL + "/inner.zip": inner})})
        self.commit({"package.zip": None})
        out = self.peek(code=1)
        for rule in ("email", "private-file", "photo-location", "secret"):
            self.assertIn("[" + rule + "]", out)
        self.assertIn("changed or deleted", out)
        for value in (MAIL, AWS, "inner.zip"):
            self.assertNotIn(value, out)

    def test_office_content_and_private_member_names(self):
        split = "<p><t>" + AWS[:4] + "</t><t>" + AWS[4:] + "</t></p>"
        self.commit({"letter.docx": archive({"word/document.xml": split}),
                     "sheet.xlsx": archive({"xl/sharedStrings.xml": split}),
                     "slides.pptx": archive({"ppt/slides/slide1.xml": split}),
                     "backup.zip": archive({AWS + ".txt": "safe"})})
        out = self.peek(code=1)
        self.assertEqual(out.count("[secret]"), 4)
        self.assertNotIn(AWS, out)

    def test_exif_in_video_is_still_checked(self):
        self.commit({"clip.mp4": atom(b"ftyp", b"mp42" + bytes(8)) + atom(b"mdat", bytes(262103) + photo(True))})
        self.assertIn("[photo-location]", self.peek(code=1))

    def test_unreadable_files_are_visible_and_strict_can_block(self):
        self.commit({"empty.zip": b"PK\x03\x04", "scan.pdf": b"%PDF-1.4\n%%EOF\n"})
        out = self.peek(code=0)
        self.assertGreaterEqual(out.count("[unchecked]"), 2)
        self.assertIn("could not look inside", out.lower())
        self.assertIn("not checked", out.lower())
        self.peek("--strict", code=1)

    def test_movie_metadata_after_big_frame_and_following_file(self):
        coordinates = b"+12.3456-012.3456/"
        location = atom(b"\xa9xyz", len(coordinates).to_bytes(2, "big") + b"\0\0" + coordinates)
        video = (atom(b"ftyp", b"qt  \0\0\0\0qt  ") + atom(b"mdat", b"\0" * (pushpeek.BIG + 1))
                 + atom(b"moov", atom(b"udta", location)))
        self.commit({"movie.mov": video, "next.txt": AWS})
        out = self.peek(code=1)
        for rule in ("big-file", "video-location", "secret"):
            self.assertIn("[" + rule + "]", out)
        self.assertNotIn("12.3456", out)
        self.assertNotIn(AWS, out)

    def test_false_extension_does_not_hide_plain_text(self):
        self.commit({"movie.mp4": AWS, "note.pdf": MAIL, "report.zip": AWS})
        out = self.peek(code=1)
        self.assertEqual(out.count("[secret]"), 2)
        self.assertIn("[email]", out)


class ObjectBoundary(unittest.TestCase):
    def test_early_stop_does_not_consume_the_next_header(self):
        class Pipe(io.BytesIO):
            def read(self, count=-1):
                if not 0 <= count <= 65536:
                    raise AssertionError("unbounded read")
                return super().read(count)

        pipe = Pipe(b"a" * 200000 + b"\nnext")
        stream = pushpeek.BlobStream(pipe, 200000)
        self.assertEqual(stream.read(8), b"a" * 8)
        stream.finish()
        self.assertEqual(pipe.read(4), b"next")

    def test_short_object_is_an_error(self):
        with self.assertRaises(pushpeek.Problem):
            pushpeek.BlobStream(io.BytesIO(b"short"), 20)

class SharedLimits(unittest.TestCase):
    def test_compressed_picture_and_pdf_spend_archive_budget(self):
        payload = zlib.compress(b"x" * 1024)
        body = b"note\0\0" + payload
        png = b"\x89PNG\r\n\x1a\n" + len(body).to_bytes(4, "big") + b"zTXt" + body + bytes(4)
        pdf = b"%PDF-1.4\n<</Filter/FlateDecode>>\nstream\n" + payload + b"\nendstream\n%%EOF"
        for name, data in (("pic.png", png), ("note.pdf", pdf)):
            budget = {"bytes": 64}
            findings = list(pushpeek.check_payload("100644", name, data, None, budget))
            self.assertIn("unchecked", [item[1] for item in findings])
            self.assertEqual(budget["bytes"], 0)

    def test_encrypted_member_name_still_checked(self):
        package = bytearray(archive({".env": "hidden"}))
        package[6] |= 1
        package[package.index(b"PK\x01\x02") + 8] |= 1
        rules = {row[1] for row in pushpeek.check_archive(bytes(package), None)}
        self.assertTrue({"private-file", "unchecked"} <= rules)
