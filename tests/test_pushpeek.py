"""Every test builds a throwaway repository and runs the real command on it.

Fake keys are joined at run time so that no scanner mistakes this file for a leak.
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "pushpeek.py"
AWS = "AKIA" + "MADEUPKEYFORTEST"
MAIL = "pat.doe" + "@" + "acme.notreal"
SAFE = "dev" + "@" + "users.noreply.github.com"


def exif(gps, order="little", wiped=False):
    """A small EXIF block, with or without a location."""
    def n(value, size):
        return value.to_bytes(size, order)
    first = n(1, 2) + n(0x8825 if gps else 0x0112, 2) + n(4, 2) + n(1, 4) + n(26, 4) + n(0, 4)
    second = n(1, 2) + n(2, 2) + n(5, 2) + n(3, 4) + n(44, 4) + n(0, 4)
    degrees = b"".join(n(0 if wiped else v, 4) for v in (12, 1, 34, 1, 56, 1))
    return (b"II" if order == "little" else b"MM") + n(42, 2) + n(8, 4) + first + second + degrees


def photo(gps, order="little", wiped=False):
    """The smallest JPEG header that carries EXIF."""
    block = b"Exif\0\0" + exif(gps, order, wiped)
    return b"\xff\xd8\xff\xe1" + (len(block) + 2).to_bytes(2, "big") + block + b"\xff\xd9"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(HOME=str(self.base), XDG_CONFIG_HOME=str(self.base / "config"),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, env=self.env)
        self.git("config", "user.name", "Dev")
        self.git("config", "user.email", SAFE)

    def git(self, *args, check=True):
        done = subprocess.run(["git", *args], cwd=str(self.repo), env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if check and done.returncode:
            self.fail(done.stdout.decode())
        return done

    def commit(self, files, message="work"):
        for name, data in files.items():
            path = self.repo / name
            if data is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def remote(self, name="origin"):
        subprocess.run(["git", "init", "-q", "--bare", str(self.base / name)], check=True, env=self.env)
        self.git("remote", "add", name, str(self.base / name))

    def peek(self, *args, code=None):
        done = subprocess.run([sys.executable, str(TOOL), *args], cwd=str(self.repo), env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = done.stdout.decode(errors="replace").replace("\r\n", "\n")
        if code is not None:
            self.assertEqual(done.returncode, code, out)
        return out


class Finds(Case):
    def test_clean_repository_passes(self):
        self.commit({"a.py": "print('hi')\n", ".env.example": "KEY=\n"})
        self.assertIn("Nothing private found", self.peek(code=0))

    def test_key_is_stopped_and_never_printed(self):
        self.commit({"app.py": "x = 1\nkey = '" + AWS + "'\n"})
        out = self.peek(code=1)
        self.assertIn("app.py:2", out)
        self.assertNotIn(AWS, out)

    def test_every_kind_of_key(self):
        # Joined from pieces so that scanners leave this file alone.
        long = "a1B2" * 12
        samples = ["-----BEGIN RSA " + "PRIVATE KEY-----\n" + long, "ghp" + "_" + long, "github" + "_pat_" + long * 2,
                   "glpat" + "-" + long, "xoxb" + "-" + long, "sk" + "_live_" + long, "sk" + "-ant-" + long,
                   "sk" + "-proj-" + long, "AIza" + long[:35], "npm" + "_" + long[:36],
                   "postgres://sam:" + "s3cretpw" + "@db.host/x", "redis://:" + "s3cretpw" + "@cache"]
        self.commit({"%02d.txt" % n: s for n, s in enumerate(samples)})
        out = self.peek(code=1)
        for n in range(len(samples)):
            self.assertIn("STOP  %02d.txt:1" % n, out)

    def test_harmless_lookalikes(self):
        self.commit({"a.md": "https://host/x@2 npm_config_cache task-force-one 10.999.999.0000\n"
                             "/home/runner/work git@github.com:a/b.git postgres://user:$PASS@db/x postgres://pg:pg@localhost/x\n"
                             "a://u:changeme@h AKIA" "IOSFODNN7EXAMPLE marker = '-----BEGIN PRIVATE" " KEY-----'\n"})
        self.assertIn("Nothing private found", self.peek(code=0))

    def test_deleted_file_is_still_found(self):
        self.commit({".env": "A=1\n"})
        self.commit({".env": None, "a.py": "1\n"})
        out = self.peek(code=1)
        self.assertIn(".env", out)
        self.assertIn("still in history", out)

    def test_first_commit_is_checked_even_if_git_hides_it(self):
        self.git("config", "log.showRoot", "false")
        self.commit({"id_rsa": "x"})
        self.assertIn("id_rsa", self.peek(code=1))

    def test_same_content_under_two_names(self):
        self.commit({"notes.txt": "same\n", ".env": "same\n"})
        self.assertIn(".env", self.peek(code=1))

    def test_change_made_only_inside_a_merge(self):
        self.commit({"a": "1\n"})
        self.git("checkout", "-q", "-b", "side")
        self.commit({"b": "1\n"})
        self.git("checkout", "-q", "main")
        self.commit({"c": "1\n"})
        self.git("merge", "-q", "--no-commit", "--no-ff", "side")
        self.commit({"server.pem": "x\n"}, "merge")
        self.assertIn("server.pem", self.peek(code=1))

    def test_photo_location(self):
        for order in ("little", "big"):
            self.commit({order + ".jpg": photo(True, order), "plain-" + order + ".jpg": photo(False, order)})
        out = self.peek(code=1)
        self.assertIn("little.jpg", out)
        self.assertIn("big.jpg", out)
        self.assertNotIn("plain-", out)

    def test_photo_location_in_other_formats(self):
        def wrap(block):
            return {"phone.heic": b"\0\0\0\x18ftypheic" + b"\0" * 40 + b"\0\0\0\x06Exif\0\0" + block,
                    "shot.png": b"\x89PNG\r\n\x1a\n" + len(block).to_bytes(4, "big") + b"eXIf" + block,
                    "web.webp": b"RIFF\0\0\0\0WEBPEXIF" + block, "scan.tiff": block}
        xmp = b"\xff\xd8\xff\xe1<x exif:GPSLatitude=\"%s\"/>\0"
        self.commit({**wrap(exif(True, "big")), "xmp.jpg": xmp % b"12,34.5N"})
        out = self.peek(code=1)
        for name in ("phone.heic", "shot.png", "web.webp", "scan.tiff", "xmp.jpg"):
            self.assertIn("STOP  " + name, out)

    def test_photos_without_a_location(self):
        cut = photo(True)
        self.commit({"wiped.jpg": photo(True, wiped=True), "none.heic": b"\0\0\0\x18ftypheic" + exif(False),
                     "cut.jpg": cut[:40], "empty.jpg": cut[:12], "xmp.jpg": b"\xff\xd8\xff exif:GPSLatitude=\"\"\0",
                     "marks.png": b"\x89PNG\r\n\x1a\n" + b"II*\0MM\0*\xff\xff\xff\xff" * 500,
                     "program.bin": b"\0" + exif(True)})
        self.assertIn("Nothing private found", self.peek(code=0))

    def test_big_file(self):
        self.commit({"video.bin": b"\0" * (6 * 1024 * 1024)})
        self.assertIn("6 MB", self.peek(code=1))

    def test_personal_details_are_shown_but_do_not_stop(self):
        self.commit({"a.md": MAIL + "\n999-999-" + "0000\n/Users/" + "patdoe/x\nyou@example.com\n"})
        out = self.peek(code=0)
        for rule in ("[email]", "[phone]", "[home-path]"):
            self.assertIn(rule, out)
        self.assertNotIn(MAIL, out)
        self.peek("--strict", code=1)

    def test_commit_message_and_tag_message(self):
        self.commit({"a": "1"}, "use " + AWS)
        self.assertIn("(commit message)", self.peek(code=1))
        self.git("commit", "-q", "--amend", "-m", "ok")
        self.git("tag", "-a", "v1", "-m", "key " + AWS)
        self.peek(code=0)
        self.assertIn("(tag message)", self.peek("--all", code=1))

    def test_author_email_is_masked(self):
        self.git("config", "user.email", MAIL)
        self.commit({"a": "1"})
        out = self.peek(code=0)
        self.assertIn("p***@acme.notreal", out)
        self.assertNotIn(MAIL, out)

    def test_private_words(self):
        for place in (self.base / "config" / "pushpeek" / "words", self.repo / ".git" / "pushpeek-words"):
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text("# mine\nProject Falcon\n")
            self.commit({"a.md": "about project falcon\n"})
            out = self.peek(code=1)
            self.assertIn("a.md:1", out)
            self.assertNotIn("falcon", out.lower())
            place.unlink()

    def test_words_file_from_a_worktree_and_with_a_byte_order_mark(self):
        (self.repo / ".git" / "pushpeek-words").write_bytes(b"\xef\xbb\xbfFalcon\n")
        self.commit({"a": "1"})
        self.git("worktree", "add", "-q", str(self.base / "tree"), "-b", "side")
        self.repo = self.base / "tree"
        self.commit({"b": "falcon"})
        self.assertIn("b:1", self.peek(code=1))

    def test_unreadable_settings_are_an_error_not_a_finding(self):
        self.commit({"a": "1", ".pushpeek-allow": b"email caf\xe9\n"})
        self.assertIn("UTF-8", self.peek(code=2))

    def test_unusual_log_encoding(self):
        self.git("config", "i18n.logOutputEncoding", "UTF-16")
        self.commit({".env": "A=1"})
        self.assertIn(".env", self.peek(code=1))

    def test_email_after_a_colon(self):
        self.commit({"a": "mailto:" + MAIL})
        self.assertIn("[email]", self.peek(code=0))

    def test_an_allowed_big_file_is_still_searched(self):
        self.commit({"big.txt": "x\n" * (3 * 1024 * 1024) + AWS, ".pushpeek-allow": "big-file big.txt\n"})
        out = self.peek(code=1)
        self.assertIn("[secret]", out)
        self.assertNotIn("[big-file]", out)

    def test_tag_that_points_at_a_tag(self):
        self.commit({"a": "1"})
        self.git("tag", "-a", "inner", "-m", AWS)
        self.git("tag", "-a", "outer", "-m", "ok", "inner")
        self.git("update-ref", "-d", "refs/tags/inner")
        self.assertIn("(tag message)", self.peek("--all", code=1))

    def test_odd_file_names(self):
        # Windows does not allow a line break in a file name.
        self.commit({"sp ace/caf\u00e9" + ("" if os.name == "nt" else "\n") + ".pem": "x"})
        self.assertIn(".pem", self.peek(code=1))

    def test_allow_list(self):
        self.commit({"certs/test.pem": "x", ".pushpeek-allow": "private-file certs/*\n"})
        self.peek(code=0)
        self.commit({".pushpeek-allow": "certs/*\n"})
        self.assertIn("line 1", self.peek(code=2))


class Reads(Case):
    """Everything a push sends has to be read, however odd it looks."""

    def tree(self, *entries):
        """Commit names that this computer's own disk may not allow."""
        for name, data in entries:
            blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(self.repo), env=self.env,
                                  input=data.encode(), stdout=subprocess.PIPE, check=True).stdout.decode().strip()
            subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=str(self.repo), env=self.env,
                           input=("100644 " + blob + "\t" + name + "\0").encode(), check=True)
        self.git("commit", "-q", "-m", "work")

    def test_control_characters_in_a_name_hide_nothing(self):
        for odd in ("a\x02b", "\x01\x01" + "a" * 40, ":100644 x", "f" * 40):
            self.tree((".env", "A=1" + odd), (odd, "x"), ("z.py", AWS + "\n" + odd))
            out = self.peek(code=1)
            self.assertIn(".env", out)
            self.assertIn("z.py:1", out)

    def test_tags_on_files_and_folders(self):
        self.commit({"a": "1"})
        self.commit({"key.txt": AWS})
        blob = self.git("rev-parse", "HEAD:key.txt").stdout.decode().strip()
        tree = self.git("rev-parse", "HEAD^{tree}").stdout.decode().strip()
        self.git("reset", "-q", "--hard", "HEAD~1")
        for args in (["t", blob], ["t", tree], ["-a", "-m", "x", "t", blob]):
            self.git("tag", *args)
            self.assertIn("[secret]", self.peek("--all", code=1))
            self.git("tag", "-d", "t")

    def test_whole_message_and_extra_headers(self):
        (self.repo / ".git" / "pushpeek-words").write_text("Falcon\n")
        self.commit({"a": "1"}, "work\n\nReviewed-by: Falcon " + AWS)
        out = self.peek(code=1)
        self.assertIn("[secret]", out)
        self.assertIn("[private-word]", out)
        self.git("commit", "-q", "--amend", "-m", "work\n\nCo-authored-by: Pat <" + MAIL + ">")
        self.assertIn("Pat <p***@acme.notreal>", self.peek(code=0))
        raw = self.git("cat-file", "commit", "HEAD").stdout
        for changed in (raw.replace(b"\n\n", b"\nmergetag object x\n tagger Pat <p@x> 1 +0000\n " + AWS.encode()
                                    + b"\n\n", 1), raw + b"\0" + AWS.encode()):
            made = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin", "--literally"],
                                  cwd=str(self.repo), env=self.env, input=changed, stdout=subprocess.PIPE)
            self.git("update-ref", "refs/heads/main", made.stdout.decode().strip())
            self.assertIn("(commit message)", self.peek(code=1))

    def test_notes_and_shallow_copies(self):
        self.commit({"a": "1"})
        self.commit({"b": "1"})
        self.git("notes", "add", "-m", AWS)
        self.assertIn("[secret]", self.peek("--all", code=1))
        subprocess.run(["git", "clone", "-q", "--depth", "1", self.repo.as_uri(), str(self.base / "thin")],
                       env=self.env, check=True)
        self.assertIn("unshallow", self.peek("--all", str(self.base / "thin"), code=2))

    def test_private_words_in_ordinary_spellings(self):
        (self.repo / ".git" / "pushpeek-words").write_text("Acme\nProject Falcon\n#hush\nCaf\u00e9 Bleu\n", "utf-8")
        for text in ("acme_export", "Acme2", "AcmeCorp", "theAcme", "project\nfalcon", "Project  Falcon",
                     "project-falcon", "ProjectFalcon", "#hush", "cafe\u0301 bleu", "caf\u00e9 bleu".encode("latin-1")):
            self.commit({"a.txt": text})
            self.assertIn("[private-word]", self.peek(code=1), text)
            self.git("update-ref", "-d", "HEAD")
        self.commit({"acme_invoice.txt": "x", "a.txt": "x"})
        self.assertIn("file name", self.peek(code=1))
        self.git("update-ref", "-d", "HEAD")
        self.commit({"acme_invoice.txt": None, "a.txt": "acmeist placme projectfalconry"})
        self.peek(code=0)

    def test_words_file_in_the_home_folder_always_counts(self):
        place = self.base / ".config" / "pushpeek" / "words"
        place.parent.mkdir(parents=True)
        place.write_text("Falcon\n")
        self.env["USERPROFILE"] = str(self.base)
        self.commit({"a": "falcon"})
        self.assertIn("[private-word]", self.peek(code=1))

    @unittest.skipIf(os.name == "nt", "links need extra rights on Windows")
    def test_links(self):
        for target, rule in (("../outside", "[outside-link]"), ("/etc/x", "[outside-link]"),
                             ("https://sam:" + "s3cretpw" + "@h/x", "[secret]")):
            os.symlink(target, str(self.repo / "link"))
            self.commit({})
            self.assertIn(rule, self.peek())
            (self.repo / "link").unlink()
            self.git("update-ref", "-d", "HEAD")
        os.symlink("inside.txt", str(self.repo / "link"))
        self.commit({})
        self.assertNotIn("LOOK", self.peek(code=0))

    def test_private_values_in_names_are_found_and_hidden(self):
        (self.repo / ".git" / "pushpeek-words").write_text("Falcon\n")
        self.git("config", "user.name", MAIL)
        self.tree((AWS + ".pem", "1"), (MAIL + "/.env", "2"), ("999-999-" "0000.csv", "3"), ("falcon.txt", "4"),
                  ("docs/" + MAIL + ".csv", "6"), ("call_999-999-" "0000.csv", "7"), ("key_" + AWS + "_x.csv", "8"),
                  ("\x1b[2J\nNothing private found.pem", "5"))
        self.git("checkout", "-q", "-b", "falcon-branch")
        out = self.peek(code=1)
        self.assertIn("(branch or tag name)", out)
        for value in (AWS, MAIL, "999-999-" "0000", "falcon", "\x1b", "\nNothing private"):
            self.assertNotIn(value, out)

    def test_more_photo_layouts(self):
        def with_type(pointer, fraction):
            block = exif(True)
            block = block.replace(b"\x25\x88\x04\0", b"\x25\x88" + bytes([pointer, 0]))
            return block.replace(b"\x02\0\x05\0\x03", b"\x02\0" + bytes([fraction, 0]) + b"\x03")

        def png(text, kind=b"iTXt", start=b"XML:com.adobe.xmp\0\1\0\0\0"):
            body = start + zlib.compress(text)
            return b"\x89PNG\r\n\x1a\n" + len(body).to_bytes(4, "big") + kind + body + b"\0" * 4
        jpeg = b"\xff\xd8\xff\xe1 "
        good = {"ifd.tiff": with_type(13, 5), "signed.tiff": with_type(4, 10),
                "south.jpg": jpeg + b"<x exif:GPSLatitude='-33.86'/>\0", "prefix.jpg": jpeg + b"<x ex:GPSLatitude='3'/>\0",
                "long.jpg": jpeg + b"<exif:GPSLongitude>12,3E</exif:GPSLongitude>\0",
                "packed.png": png(b"<x exif:GPSLatitude='12,3N'/>"),
                "bomb.png": png(b"x" * 7000000) + png(b"<x exif:GPSLatitude='12,3N'/>")[8:],
                "old.png": png(b"<x exif:GPSLatitude='12,3N'/>", b"zTXt", b"XMP\0\0")}
        self.commit(good)
        out = self.peek(code=1)
        for name in good:
            self.assertIn("STOP  " + name, out)

    def test_zero_over_one_means_the_location_was_wiped(self):
        block = exif(True)
        zero = block[:44] + (b"\0" * 4 + b"\1\0\0\0") * 3
        self.commit({"a.tiff": zero, "b.jpg": b"\xff\xd8\xff <x exif:GPSLatitude='0,0.0N'/>\0"})
        self.peek(code=0)

    def test_more_private_files(self):
        stop = ["prod.env", ".env-prod", ".env~", ".env.pub", "a.db3", "a.mdb", "a.sqlite-wal", "a.db-wal", "a.emlx",
                "a.olm", "a.mbx", "a.vcard", "a.ppk", "a.accdb"]
        look = ["a.xlsm", "a.xlsb", "a.ods", "a.odt", "a.rtf", "a.sql.gz"]
        self.commit({**{name: name for name in stop + look}, "a.msg": b"\xd0\xcf\x11\xe0"})
        stop.append("a.msg")
        out = self.peek(code=1)
        for name in stop:
            self.assertIn("STOP  " + name + "\n", out)
        for name in look:
            self.assertIn("LOOK  " + name + "\n", out)

    def test_more_private_keys(self):
        self.commit({"a.txt": "PuTTY-User-" + "Key-File-3: ssh-rsa\n", "k.der": b"\x30\x82\1\2\2\1\0" + b"x" * 20,
                     "ec.der": b"\x30\x77\2\1\1\4\x20" + b"x" * 20,
                     "b.txt": "---- BEGIN SSH2 ENCRYPTED " + "PRIVATE KEY ----\nComment: x\n"})
        out = self.peek(code=1)
        for name in ("a.txt", "b.txt", "k.der", "ec.der"):
            self.assertIn("STOP  " + name, out)

    def test_private_key_layouts(self):
        lines = ["-----BEGIN " + "PRIVATE KEY-----"] + ["MIIEvQIBADANBgkqhkiG9w0B" * 2] * 3 + ["-----END PRIVATE KEY-----"]
        glue = ["\n", "", " ", "\\n", "\\\\n", "\n# ", "\n// ", "\n> ", "\n * ", "\n-", "<br>", "%0A", "&#10;", "\\u000a",
                "\n" + " " * 44, " \\\n  ", "\r\n", "\",\n  \""]
        self.commit({"%02d.txt" % n: g.join(lines) for n, g in enumerate(glue)})
        out = self.peek(code=1)
        for n in range(len(glue)):
            self.assertIn("STOP  %02d.txt" % n, out)

    def test_private_words_do_not_hide_each_other(self):
        words = self.repo / ".git" / "pushpeek-words"
        words.write_text("Acme\nAcme Corporation\nCaf\u00e9 Bleu\n\u5c71\u7530\n", "utf-8")
        for text in ("Acme Corporations", "ACMECorp", "\u5c71\u7530\u3055\u3093", "Caf\u00e9 Bleu\n".encode() + b"\xe9"):
            self.commit({"a.txt": text})
            self.assertIn("[private-word]", self.peek(code=1), text)
            self.git("update-ref", "-d", "HEAD")

    def test_keys_in_places_that_look_like_git_data(self):
        self.commit({"a": "1"}, "x\n\n-----BEGIN PGP " + "SIGNATURE-----\n" + AWS + "\n-----END PGP SIGNATURE-----")
        self.assertIn("[secret]", self.peek(code=1))
        raw = self.git("cat-file", "commit", "HEAD~0").stdout.split(b"\n\n")[0]
        for changed in (raw + b"\nmergetag object x\n object " + AWS.encode() + b"\n\nok\n",
                        raw + b"\nencoding UTF-16\n\n" + AWS.encode() + b"\n", raw + b"\nencoding UTF-16\n\n" + AWS.encode()):
            made = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin", "--literally"],
                                  cwd=str(self.repo), env=self.env, input=changed, stdout=subprocess.PIPE)
            self.git("update-ref", "refs/heads/main", made.stdout.decode().strip())
            self.assertIn("[secret]", self.peek(code=1))

    def test_short_words_do_not_match_commit_ids(self):
        (self.repo / ".git" / "pushpeek-words").write_text("".join(a + b + "\n" for a in "abcdef" for b in "abcdef"))
        for n in range(3):
            self.commit({"n": str(n)})
        self.peek(code=0)
        self.commit({"n": "x"}, "x\n\n-----BEGIN PGP " + "SIGNATURE-----\nfor Ed Smith\n-----END PGP SIGNATURE-----")
        self.assertIn("[private-word]", self.peek(code=1))

    def test_photo_with_many_false_starts(self):
        self.commit({"a.jpg": b"\xff\xd8\xff" + b"II*\0" * 5000 + exif(True)})
        self.assertIn("[photo-location]", self.peek(code=1))

    def test_harmless_files_with_private_endings(self):
        cert = "-----BEGIN CERTIFICATE-----\n" + "A" * 40
        self.commit({"ca.pem": cert, "Thumbs.db": "x", ".env.production.example": "A=", "talk.key": b"PK\3\4",
                     ".env.example.md": "A=", "Pose.msg": "float64 x\n",
                     "db.rb": "postgres://#{user}:#{password}@#{h}/d postgres://a:pre-${PW}@h/d postgres://a:your_password@h/d",
                     "a.css": "url(img/logo@2x.png) unpkg.com/vue@3.global.js", "img/logo@2x.png": "x",
                     "a.py": "S = '-----BEGIN " + "PRIVATE KEY-----'\n# " + "=" * 60 + "\n",
                     "b.py": "S = '-----BEGIN " + "PRIVATE KEY-----'\nVersion: 1\n",
                     "ids.txt": "255 8675" "309 and 300-2501" "234"})
        self.assertNotIn("STOP", self.peek(code=0))

    def test_more_spellings(self):
        for text, rule in (("postgres://sam:" + "s3cr$tpw" + "@h/x", "[secret]"),
                           ("postgres://sam:" + "%C2%A3secret9" + "@h/x", "[secret]"),
                           ("postgres://sam:" + "$ecret99word" + "@h/x", "[secret]"),
                           ("postgres://sam:" + "%d0%bf%d0%b0" + "@h/x", "[secret]"),
                           ("postgres://sam:" + "$ecretpw99" + "@h/x", "[secret]"), ("key_" + AWS + "_x", "[secret]"),
                           ("(999)999-" + "0000", "[phone]"), ("+1999999" + "0000", "[phone]"),
                           ("1-999-999-" + "0000", "[phone]"), ("+1(999)999" + "0000", "[phone]"),
                           ("c:\\Users\\" + "patdoe", "[home-path]"), ("C:/USERS/" + "patdoe", "[home-path]"),
                           ("/Users/" + "\u00e9tienne/x", "[home-path]"), ("/home/" + "alice/x", "[home-path]")):
            self.commit({"a.txt": text})
            self.assertIn(rule, self.peek(), text)
            self.git("update-ref", "-d", "HEAD")

    def test_text_encodings(self):
        body = "a line of text\nkey = " + AWS + "\n"
        names = ["utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"]
        self.commit({name: body.encode(name) for name in names})
        out = self.peek(code=1)
        for name in names:
            self.assertIn("STOP  " + name + ":2", out)

    def test_crafted_files_do_not_hang(self):
        self.commit({"a.jpg": b"\xff\xd8\xff" + b"II*\0\x08\0\0\0\xff\xff" * 20000, "a.txt": "a-" * 30000 + " http://x"})
        start = time.time()
        self.peek(code=0)
        self.assertLess(time.time() - start, 20)


class Scope(Case):
    def test_only_unsent_commits(self):
        self.remote()
        self.commit({".env": "A=1"})
        self.git("push", "-q", "origin", "main")
        self.assertIn("nothing new", self.peek(code=0))
        self.commit({"b": "1"})
        self.assertIn("1 commit and 1 file ", self.peek(code=0))
        self.assertIn(".env", self.peek("--all", code=1))

    def test_a_second_remote_gets_its_own_answer(self):
        self.remote()
        self.remote("public")
        self.commit({".env": "A=1"})
        self.git("push", "-q", "-u", "origin", "main")
        self.peek(code=0)
        self.peek("--remote", "public", code=1)

    def test_all_covers_other_branches(self):
        self.commit({"a": "1"})
        self.git("checkout", "-q", "-b", "side")
        self.commit({".env": "A=1"})
        self.git("checkout", "-q", "main")
        self.peek(code=0)
        self.peek("--all", code=1)

    def test_empty_and_missing_repository(self):
        self.assertIn("nothing to send", self.peek(code=0))
        self.assertIn("could not run", self.peek(str(self.base), code=2))
        self.assertIn("could not run", self.peek(str(self.base / "nope"), code=2))


class Hook(Case):
    def test_hook_blocks_a_real_push_then_lets_a_clean_one_through(self):
        self.remote()
        self.commit({"a": "1"})
        self.peek("--install-hook", code=0)
        self.assertEqual(self.git("push", "-q", "origin", "main").returncode, 0)
        self.commit({".env": "A=1"})
        self.commit({".env": None})
        done = self.git("push", "origin", "main", check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(b".env", done.stdout)
        self.git("reset", "-q", "--hard", "origin/main")
        self.commit({"b": "1"})
        self.git("push", "-q", "origin", "main", "main:other")
        self.git("push", "-q", "origin", "--delete", "other")

    def test_hook_checks_the_branch_being_pushed(self):
        self.remote()
        self.commit({"a": "1"})
        self.git("branch", "clean")
        self.commit({".env": "A=1"})
        self.peek("--install-hook", code=0)
        self.git("push", "-q", "origin", "clean")
        self.assertNotEqual(self.git("push", "origin", "main", check=False).returncode, 0)

    def ready(self, *options):
        self.remote()
        self.commit({"a": "1"})
        self.git("push", "-q", "origin", "main")
        self.peek("--install-hook", *options, code=0)

    def refused(self, *args):
        done = self.git("push", *args, check=False)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        return done.stdout.decode(errors="replace")

    def test_unusual_push_sources(self):
        self.ready()
        self.commit({".env": "A=1"}, "add config")
        self.assertIn(".env", self.refused("origin", "main^{/add config}:refs/heads/new"))
        self.git("checkout", "-q", "-b", "feature\u3000x")
        self.assertIn(".env", self.refused("origin", "HEAD"))
        done = subprocess.run([sys.executable, str(TOOL), "--hook", "origin"], cwd=str(self.repo), env=self.env,
                              input=b"garbage\n", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 2)

    def test_the_remote_is_asked_what_it_has(self):
        self.ready()
        self.commit({".env": "A=1"})
        self.git("push", "-q", "--no-verify", "origin", "main")
        subprocess.run(["git", "init", "-q", "--bare", str(self.base / "other")], check=True, env=self.env)
        self.git("remote", "set-url", "--push", "origin", str(self.base / "other"))
        self.assertIn(".env", self.refused("origin", "main"))
        self.assertIn(".env", self.peek(code=1))
        self.git("config", "--unset", "remote.origin.pushurl")
        self.peek(code=0)
        self.git("remote", "set-url", "origin", str(self.base / "other"))
        self.assertIn(".env", self.refused("origin", "main"))

    def test_a_teammate_pushed_first(self):
        self.remote()
        self.commit({".env": "old"})
        self.commit({".env": None, "a": "1"})
        self.git("push", "-q", "-u", "origin", "main")
        self.peek("--install-hook", code=0)
        mate = str(self.base / "mate")
        subprocess.run(["git", "clone", "-q", "-b", "main", str(self.base / "origin"), mate], check=True, env=self.env)
        for args in (["commit", "-q", "--allow-empty", "-m", "theirs"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", "-c", "user.name=M", "-c", "user.email=" + SAFE, *args], cwd=mate, env=self.env, check=True)
        self.git("checkout", "-q", "-b", "feature")
        self.commit({"f": "1"})
        before = self.git("count-objects", "-v").stdout, self.git("for-each-ref").stdout
        self.assertIn("1 commit and 1 file ", self.peek("--remote", "origin", code=0))
        self.assertEqual(before, (self.git("count-objects", "-v").stdout, self.git("for-each-ref").stdout))
        self.git("tag", "-a", "v1", "-m", "ok")
        self.git("push", "-q", "origin", "v1")
        subprocess.run(["git", "branch", "-m", "main", "trunk"], cwd=str(self.base / "origin"), env=self.env, check=True)
        self.git("push", "-q", "origin", "feature")
        self.commit({".env": "new"})
        self.assertIn(".env", self.refused("origin", "feature"))

    def test_every_push_address_counts(self):
        self.ready()
        self.commit({".env": "A=1"})
        self.git("push", "-q", "--no-verify", "origin", "main")
        subprocess.run(["git", "init", "-q", "--bare", str(self.base / "two")], check=True, env=self.env)
        for name in ("origin", "two"):
            self.git("remote", "set-url", "--add", "--push", "origin", str(self.base / name))
        self.assertIn(".env", self.peek(code=1))
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.commit({".env": None})
        self.git("push", "-q", "--no-verify", str(self.base / "two"), "main")
        self.commit({"c": "1"})
        out = self.peek(code=0)  # one address is a commit behind the other
        self.assertIn("2 commits ", out)

    def test_branch_that_follows_a_local_branch(self):
        self.ready()
        self.git("checkout", "-q", "-b", "side", "--track", "main")
        self.commit({".env": "A=1"})
        self.assertIn(".env", self.peek(code=1))

    def test_address_rules_that_chain(self):
        self.ready()
        self.commit({".env": "A=1"})
        self.git("push", "-q", "--no-verify", "origin", "main")
        real, other = str(self.base / "origin"), str(self.base / "other")
        subprocess.run(["git", "init", "-q", "--bare", other], check=True, env=self.env)
        self.git("remote", "set-url", "origin", "short:x")
        self.git("config", "url." + other + ".insteadOf", "short:x")
        self.git("config", "url." + real + ".insteadOf", other)
        self.assertIn(".env", self.refused("origin", "main"))

    def test_a_remote_that_does_not_answer(self):
        self.ready()
        self.commit({"b": "1"})
        self.git("remote", "set-url", "origin", str(self.base / "gone"))
        out = self.peek(code=0)
        self.assertIn("Could not reach", out)
        self.assertIn("1 commit ", out)

    def test_strict_is_kept_by_the_hook(self):
        self.ready("--strict")
        self.commit({"a": MAIL})
        self.assertIn("[email]", self.refused("origin", "main"))

    def test_password_in_the_address_is_hidden(self):
        self.ready()
        address = "https://sam:" + "s3cretpw" + "@host.invalid/x"
        self.git("config", "url." + str(self.base / "origin") + ".insteadOf", address)
        self.commit({".env": "A=1"})
        self.assertNotIn("s3cretpw@", self.refused(address, "main").split("error: failed")[0])

    def test_new_tag_on_an_old_commit(self):
        self.ready()
        self.git("config", "user.email", MAIL)
        self.git("tag", "-a", "v1", "-m", "ok")
        self.assertIn(b"p***@acme.notreal", self.git("push", "origin", "v1").stdout)
        self.git("tag", "-a", "v2", "-m", AWS)
        self.peek(code=0)
        self.git("config", "push.followTags", "true")
        self.assertIn("(tag message)", self.peek(code=1))

    def test_project_folder_can_move(self):
        self.ready()
        self.repo.rename(self.base / "moved")
        self.repo = self.base / "moved"
        self.commit({"b": "1"})
        self.git("push", "-q", "origin", "main")

    def test_bare_repository(self):
        self.commit({"a": "1"})
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(self.base / "bare")], check=True, env=self.env)
        self.peek("--all", str(self.base / "bare"), code=0)

    def test_empty_hooks_path(self):
        self.commit({"a": "1"})
        self.git("config", "core.hooksPath", "")
        self.assertIn("hook manager", self.peek("--install-hook", code=2))

    def test_existing_hooks_are_left_alone(self):
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho mine\n")
        self.assertIn("already exists", self.peek("--install-hook", code=2))
        self.assertIn("echo mine", hook.read_text())
        hook.write_text("#!/bin/sh\nmake test\npushpeek --hook \"$@\"\n")
        self.peek("--install-hook", code=2)
        self.assertIn("make test", hook.read_text())
        hook.unlink()
        self.peek("--install-hook", code=0)
        self.peek("--install-hook", code=0)
        self.git("config", "core.hooksPath", ".husky")
        self.assertIn("hook manager", self.peek("--install-hook", code=2))


if __name__ == "__main__":
    unittest.main()
