"""Small synthetic QuickTime and MP4 boxes, including a short-reading Git pipe."""
import io
import unittest

import pushpeek as peek


def number(n):
    return n.to_bytes(4, "big")


def box(kind, body=b""):
    return number(8 + len(body)) + kind + body


def item(kind, value, form=1):
    return box(kind, box(b"data", number(form) + number(0) + value))


def movie(tags):
    return box(b"moov", box(b"udta", tags))


def metadata(key, value, flags=b""):
    keys = box(b"keys", number(0) + number(2) + box(b"mdta", b"encoder") + box(b"mdta", key))
    return box(b"meta", flags + keys + box(b"ilst", item(number(2), value)))


class Video(unittest.TestCase):
    def scan(self, data, words=None):
        findings = list(peek.check_video(io.BytesIO(data), len(data), words))
        self.assertTrue(all(line == 0 for _, _, line, _ in findings))
        return {(level, rule) for level, rule, _, _ in findings}

    def test_video_by_name_or_header_but_not_heif(self):
        self.assertTrue(peek.is_video("a.MOV", b""))
        self.assertTrue(peek.is_video("b.mp4", b""))
        for brand in (b"qt  ", b"isom", b"mp42"):
            self.assertTrue(peek.is_video("clip.bin", box(b"ftyp", brand + number(0))))
        for brand in (b"heic", b"mif1", b"avif"):
            self.assertFalse(peek.is_video("pic.bin", box(b"ftyp", brand + number(0) + b"isom")))
        self.assertFalse(peek.is_video("note", b"just a movie"))

    def test_quicktime_coordinates_and_wiped_tag(self):
        value = b"+12.345-067.890+000.0/"
        tag = box(b"\xa9xyz", len(value).to_bytes(2, "big") + b"\x15\xc7" + value)
        self.assertEqual(self.scan(movie(tag)), {("STOP", "video-location")})
        self.assertFalse(self.scan(movie(box(b"\xa9xyz", b"+00.000-000.000/"))))

    def test_key_index_in_quicktime_and_mp4_meta(self):
        key = b"com.apple.quicktime.location.ISO6709"
        for flags in (b"", number(0)):
            data = box(b"moov", metadata(key, b"-12.3+045.6/", flags))
            self.assertEqual(self.scan(data), {("STOP", "video-location")})
        self.assertFalse(self.scan(movie(metadata(key, b""))))

    def test_track_location_and_xmp(self):
        loci = number(0) + b"\0\0\0\0" + number(12 << 16) + number(0) * 2 + b"\0\0"
        track = box(b"trak", box(b"udta", box(b"loci", loci)))
        self.assertEqual(self.scan(box(b"moov", track)), {("STOP", "video-location")})
        xmp = box(b"XMP_", b'<photo exif:GPSLatitude="12,34N"/>')
        self.assertEqual(self.scan(movie(xmp)), {("STOP", "video-location")})

    def test_personal_tags_pass_through_text_checks_without_disclosure(self):
        words = peek.Words(["Velvet Teapot"])
        value = "velvet-teapot " + "artist@" + "studio.notreal"
        for tag in (box(b"\xa9aut", value.encode()),
                    box(b"meta", number(0) + box(b"ilst", item(b"\xa9ART", value.encode("utf-16-be"), 2))),
                    metadata(b"com.apple.quicktime.author", value.encode())):
            data = movie(tag)
            findings = list(peek.check_video(io.BytesIO(data), len(data), words))
            self.assertEqual({(level, rule, line) for level, rule, line, _ in findings},
                             {("LOOK", "video-metadata", 0), ("STOP", "private-word", 0), ("LOOK", "email", 0)})
            self.assertNotIn("velvet", repr(findings))
            self.assertNotIn("studio", repr(findings))

    def test_encoder_and_coordinates_in_media_are_harmless(self):
        fake = box(b"\xa9xyz", b"+12.345-067.890/")
        tags = box(b"meta", number(0) + box(b"ilst", item(b"\xa9too", b"Sample Encoder")))
        self.assertFalse(self.scan(box(b"mdat", fake) + movie(tags) + box(b"free", fake)))

    def test_repeated_locations_and_secret_in_custom_tag(self):
        key = b"ghp" + b"_" + b"zA37" * 9
        pair = b"+12.345-067.890/"
        data = movie(box(b"\xa9xyz", pair) + metadata(b"location", pair) + metadata(b"custom", key))
        findings = list(peek.check_video(io.BytesIO(data), len(data), None))
        self.assertEqual([(level, rule) for level, rule, _, _ in findings],
                         [("STOP", "video-location"), ("STOP", "secret")])
        self.assertNotIn(key.decode(), repr(findings))
        self.assertNotIn(pair.decode(), repr(findings))

    def test_size_limit_preserves_prior_finding_without_reading_oversized_value(self):
        huge = 3 * 1024 * 1024
        data = movie(box(b"\xa9xyz", b"+12.345-067.890/")) + number(huge) + b"XMP_"
        stream = io.BytesIO(data + b"unread")
        findings = list(peek.check_video(stream, len(data) + huge - 8, None))
        self.assertEqual([rule for _, rule, _, _ in findings], ["video-location", "unchecked"])
        self.assertEqual(stream.read(), b"unread")

    def test_tail_after_extended_media_short_reads_and_no_overread(self):
        class Pipe:
            def __init__(self, data):
                self.source = io.BytesIO(data + b"next")

            def read(self, count):
                if not 0 < count <= 65536:
                    raise AssertionError(count)
                return self.source.read(min(count, 71))

        media = bytes(200000)
        large = number(1) + b"mdat" + (16 + len(media)).to_bytes(8, "big") + media
        data = large + number(0) + b"moov" + box(b"udta", box(b"\xa9xyz", b"+12.34-056.78/"))
        pipe = Pipe(data)
        self.assertEqual([rule for _, rule, _, _ in peek.check_video(pipe, len(data), None)], ["video-location"])
        self.assertEqual(pipe.read(4), b"next")

    def test_malformed_truncated_and_excessive_nesting(self):
        deep = b""
        for _ in range(40):
            deep = box(b"trak", deep)
        for data in (b"", b"short", number(1) + b"moov", number(6) + b"moov",
                     movie(number(99) + b"\xa9aut"), movie(box(b"meta", b"x")),
                     movie(box(b"meta", number(0) + box(b"keys", number(0) + number(1000000)))), deep):
            self.assertIn(("LOOK", "unchecked"), self.scan(data))
        data = movie(box(b"\xa9aut", b"sample"))
        self.assertIn("unchecked", [r for _, r, _, _ in peek.check_video(io.BytesIO(data[:-1]), len(data), None)])
