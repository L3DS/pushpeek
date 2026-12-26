"""Synthetic text corpus. Run python3 -B -m tests.test_accuracy to count hits."""
import unittest

import pushpeek as peek


WORDS = peek.Words(["Quartz Puffin"])
# Assemble examples at runtime so scanning this source does not find them.
HARMLESS = [
    # Assets, package URLs and Git remotes that resemble email addresses.
    "img/badge" + "@2x.bmp",
    "icon" + "@3x.tiff",
    "tile" + "@2x.ico",
    "cache/widget" + "@1.2.3.tgz",
    "vendor/lib" + "@2.3.4.tar.gz",
    "static/app" + "@1.2.3.js.map",
    "deploy" + "@forge.notreal:team/widgets.git",
    "dev" + "@users.noreply.github.com",
    "demo" + "@example.org",
    "icon" + "@2x.svg",
    # Explicit password placeholders.
    "postgres://svc:" + "__PASSWORD__" + "@db",
    "redis://svc:" + "[REDACTED]" + "@cache",
    "https://svc:" + "YOUR_PASSWORD_HERE" + "@host",
    "https://svc:" + "${PASSWORD}" + "@host",
    # Versions, identifiers, addresses, dates and other signed quantities.
    "version 345.678." + "9012.3",
    "build 234.567." + "8901.42",
    "id 999999" + "0000",
    "test (999) 555-" + "0123",
    "test +1 999 555 " + "0199",
    "192.168.10.20",
    "date +2026-" + "12-26",
    "date +2026" + "1226",
    "UTC+05:30",
    "build v1.2.3+" + "441234567890",
    "delta 32+" + "491234567890",
    "speed 1e+" + "33000000000",
    "@@ -12,3 +" + "44123456789,7 @@",
    "ipv4 +" + "192.168.10.20",
    "too long +" + "4412345678901234",
    "short +" + "44 20 000",
    "bad prefix +" + "0044123456789",
    "line break +" + "44 20\n0000 0000",
    "/home/" + "runner/work",
    "C:/Users/" + "Public/share",
    "a quartz puffinette",
]

PRIVATE = {
    "phone": [
        "999-999-" + "0000", "(999)999-" + "0000", "+1999999" + "0000",
        "1-999-999-" + "0000", "+1(999)999" + "0000", "999.999." + "0000",
        "call 999 999 " + "0000.", "999-999-" + "0000.txt",
    ],
    "email": [
        "quib" + "@sprocket.notreal", "mailto:quib+tag" + "@box.sprocket.notreal",
        "widget" + "@1.2.3.sprocket.notreal", "deploy" + "@forge.notreal: hello",
        "badge" + "@2x.sprocket.notreal",
    ],
    "home-path": ["/home/" + "quib/project", "/Users/" + "quib", "C:/Users/" + "quib/src"],
    "secret": [
        "AKIA" + "MADEUPKEYFORTEST", "ghp_" + "Z" * 36, "sk-proj-" + "Z" * 24,
        "postgres://svc:" + "quib-sprocket" + "@db",
        "https://svc:" + "__PASSWORD__9" + "@host",
        "https://svc:" + "[REDACTED]xyz" + "@host",
        "https://svc:" + "YOUR_PASSWORD_HERE9" + "@host",
    ],
    "private-word": ["quartz-puffin", "QuartzPuffin"],
}

INTERNATIONAL = [
    "+44 20 7946 " + "0000", "+44" + "2079460001", "+44 (0)20 " + "7946 0002",
    "+49 (30) 0000-" + "0000", "+33 1 99 00 " + "00 00", "+81-3-0000-" + "0000",
    "+61 2 5550 " + "0000", "+91 " + "0000000000", "+55 (11) " + "90000-0000",
    "+27 10 000 " + "0000", "+358 40 000 " + "0000", "+64.9.000." + "0000",
    "+7 900 000 " + "00 00", "+65 " + "60000000", "+971\u00a04\u00a0000\u00a0" + "0000",
]


def hits(text):
    return {rule for _, rule, _, _ in peek.check_text(text, WORDS)}


class Accuracy(unittest.TestCase):
    def test_harmless(self):
        for index, text in enumerate(HARMLESS):
            with self.subTest(index=index):
                self.assertEqual(hits(text), set())

    def test_existing_detections(self):
        for rule, examples in PRIVATE.items():
            for index, text in enumerate(examples):
                with self.subTest(rule=rule, index=index):
                    self.assertEqual(hits(text), {rule})
                    self.assertNotIn(text, peek.show(text, WORDS))

    def test_international(self):
        for index, number in enumerate(INTERNATIONAL):
            with self.subTest(index=index):
                self.assertEqual(list(peek.check_text("header\ntel:" + number, None)),
                                 [(peek.LOOK, "phone", 2, "phone number")])
                self.assertEqual(peek.show("dir/" + number + ".txt", None), "dir/***.txt")

    def test_mixed(self):
        header = "\n".join(HARMLESS) + "\n"
        text = header + "\n".join(INTERNATIONAL + PRIVATE["phone"])
        self.assertEqual(list(peek.check_text(text, WORDS)),
                         [(peek.LOOK, "phone", header.count("\n") + 1, "phone number (23 in this file)")])
        number = INTERNATIONAL[0]
        self.assertEqual(peek.show(number + ", " + number, None), "***, ***")

    def test_lookalikes_do_not_hide_real_values(self):
        text = "deploy" + "@forge.notreal:team/widgets.git\n" + PRIVATE["email"][0]
        self.assertEqual(list(peek.check_text(text, None)), [(peek.LOOK, "email", 2, "email address")])
        text = "redis://svc:" + "[REDACTED]" + "@db\n" + PRIVATE["secret"][3]
        self.assertEqual(list(peek.check_text(text, None)),
                         [(peek.STOP, "secret", 2, "looks like a real password in a link")])
        self.assertEqual(peek.show(PRIVATE["home-path"][0], None), "/home/***/project")

    def test_signed_numbers(self):
        for text in ("+210.110." + "100.200", "+2026-12-" + "26 12:00"):
            self.assertEqual(hits(text), set())
        for number in ("+34.900.555." + "000", "+41 79 555 " + "00 00", "+44" + "0000000000000"):
            self.assertEqual(hits(number), {"phone"})
            self.assertEqual(peek.show(number, None), "***")


if __name__ == "__main__":
    print("Harmless flagged:", sum(bool(hits(t)) for t in HARMLESS), "/", len(HARMLESS))
    for rule, examples in PRIVATE.items():
        print(rule, "detected:", sum(rule in hits(t) for t in examples), "/", len(examples))
    print("International detected:", sum("phone" in hits(t) for t in INTERNATIONAL), "/", len(INTERNATIONAL))
