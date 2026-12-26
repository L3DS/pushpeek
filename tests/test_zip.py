"""In-memory ZIP fixtures. No member should ever be extracted to disk."""
import io
import unittest
import zipfile
from unittest.mock import patch

import pushpeek as peek


def packed(*files, method=zipfile.ZIP_DEFLATED):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", method) as archive:
        for path, data in files:
            archive.writestr(path, data)
    return stream.getvalue()


class Archives(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.words = peek.Words(["Plum Comet"])

    def payload(self, mode, path, data, words, budget):
        self.seen.append((mode, path, data, budget))
        yield from peek.check_name(path, words, "file name")
        if peek.is_archive(path, data):
            yield from peek.check_archive(data, words, budget)
        else:
            for text in peek.decode(data):
                yield from peek.check_text(text, words)

    def scan(self, data):
        with patch.object(peek, "check_payload", self.payload, create=True):
            results = list(peek.check_archive(data, self.words))
        self.assertNotIn("plum", str(results).lower())
        return results

    def unchecked(self, results):
        self.assertTrue(any((level, rule, line) == ("LOOK", "unchecked", 0)
                            and "could not look inside" in reason
                            for level, rule, line, reason in results), results)

    def test_recognition(self):
        for ext in ("Zip", "DOCX", "xlsx", "pptx"):
            self.assertTrue(peek.is_archive("cards." + ext, b"damaged"))
        self.assertTrue(peek.is_archive("unknown", packed()))
        self.assertTrue(peek.is_archive("unknown", packed(("post", "stamp"))))
        self.assertFalse(peek.is_archive("notes.zip.txt", b"PK is a prefix"))
        self.assertEqual(self.scan(packed()), [])

    def test_nested_members_use_same_dispatcher_and_budget(self):
        child = packed(("paper/PlumComet.txt", "ok"), ("page", "Plum Comet"))
        results = self.scan(packed(("folder/data", child), ("card", "ok"), method=zipfile.ZIP_STORED))
        self.assertEqual([item[1] for item in self.seen], ["folder/data", "paper/PlumComet.txt", "page", "card"])
        self.assertTrue(all(item[3] is self.seen[0][3] for item in self.seen))
        self.assertEqual(self.seen[2][:3], ("100644", "page", b"Plum Comet"))
        self.assertEqual([item[:2] for item in results], [("STOP", "private-word")] * 2)

    def test_office_text_split_across_runs_and_escaped(self):
        for path, tag in (("word/document.xml", "w:p"), ("xl/sharedStrings.xml", "si"),
                          ("ppt/slides/slide1.xml", "a:p")):
            with self.subTest(path=path):
                xml = "<%s><r><t>Pl&#117;m</t></r><r><t>Comet</t></r></%s>" % (tag, tag)
                self.assertEqual([r[:2] for r in self.scan(packed((path, xml)))], [("STOP", "private-word")])
        safe = "<sheet><c><v>Plum</v></c><c><v>Cometary</v></c></sheet>"
        self.assertEqual(self.scan(packed(("xl/worksheets/sheet1.xml", safe))), [])

    def test_no_xml_entity_expansion(self):
        xml = '<!DOCTYPE p [<!ENTITY x "Plum"><!ENTITY y "Comet">]><p>&x;&y;</p>'
        results = self.scan(packed(("word/document.xml", xml)))
        self.unchecked(results)
        self.assertFalse(any(r[0] == "STOP" for r in results))
        self.unchecked(self.scan(packed(("word/document.xml", "<p>" * 200 + "</p>" * 200))))

    def test_damage_and_encryption_do_not_hide_later_files(self):
        self.unchecked(self.scan(b"not a zip"))
        data = packed(("Plum.bin", "hello"), ("later", "Plum Comet"), method=zipfile.ZIP_STORED)
        encrypted = bytearray(data)
        encrypted[6] |= 1
        encrypted[encrypted.index(b"PK\x01\x02") + 8] |= 1
        for bad in (data.replace(b"hello", b"other"), bytes(encrypted)):
            self.seen.clear()
            results = self.scan(bad)
            self.unchecked(results)
            self.assertIn("private-word", [r[1] for r in results])
            self.assertEqual([r[1] for r in self.seen], ["later"])

    def test_limit_bomb_and_false_size(self):
        data = packed(("Plum.bin", b"z" * 65536))
        with patch.object(peek, "ZIP_BYTES", 1024):
            self.unchecked(self.scan(data))
            forged = bytearray(data)
            offset = forged.index(b"PK\x01\x02") + 24
            forged[offset:offset + 4] = (1).to_bytes(4, "little")
            self.unchecked(self.scan(bytes(forged)))
        self.assertEqual(self.seen, [])

    def test_large_and_unsupported_members(self):
        with patch.object(peek, "BIG", 32):
            results = self.scan(packed(("Plum.bin", b"z" * 33)))
            self.unchecked(results)
            self.assertIn(("STOP", "big-file"), [r[:2] for r in results])
        data = bytearray(packed(("Plum.bin", "hello")))
        data[8] = data[data.index(b"PK\x01\x02") + 10] = 99
        self.unchecked(self.scan(bytes(data)))
        self.assertEqual(self.seen, [])

    def test_untrusted_paths_remain_in_memory(self):
        link = zipfile.ZipInfo("card")
        link.external_attr = 0o120777 << 16
        files = (("../outside", b"ok"), (link, b"../target"), ("folder\\notes", b"ok"))
        self.assertEqual(self.scan(packed(*files)), [])
        self.assertEqual([item[:2] for item in self.seen],
                         [("100644", "../outside"), ("120000", "card"), ("100644", "folder/notes")])

    def test_shared_limits_and_depth_restoration(self):
        child = packed(("page", b"a" * 100))
        data = packed(("first.zip", child), ("second.zip", child))
        with patch.object(peek, "ZIP_BYTES", 2 * len(child) + 100):
            self.unchecked(self.scan(data))
        with patch.object(peek, "ZIP_MEMBERS", 3):
            self.unchecked(self.scan(data))
        with patch.object(peek, "ZIP_DEPTH", 2):
            self.assertEqual(self.scan(data), [])
            self.unchecked(self.scan(packed(("deep.zip", data))))
