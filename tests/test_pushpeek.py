"""Every test builds a throwaway repository and runs the real command on it.

Fake keys are joined at run time so that no scanner mistakes this file for a leak.
"""
import os
import subprocess
import sys
import tempfile
import unittest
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
        out = done.stdout.decode(errors="replace")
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
        samples = ["-----BEGIN RSA " + "PRIVATE KEY-----", "ghp" + "_" + long, "github" + "_pat_" + long * 2,
                   "glpat" + "-" + long, "xoxb" + "-" + long, "sk" + "_live_" + long, "sk" + "-ant-" + long,
                   "sk" + "-proj-" + long, "AIza" + long[:35], "npm" + "_" + long[:36],
                   "postgres://sam:" + "s3cretpw" + "@db.host/x", "redis://:" + "s3cretpw" + "@cache"]
        self.commit({"%02d.txt" % n: s for n, s in enumerate(samples)})
        out = self.peek(code=1)
        for n in range(len(samples)):
            self.assertIn("STOP  %02d.txt:1" % n, out)

    def test_harmless_lookalikes(self):
        self.commit({"a.md": "https://host/x@2 npm_config_cache task-force-one 1.999.999.0000\n"
                             "/home/runner/work git@github.com:a/b.git postgres://user:$PASS@db/x\n"})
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

    def test_existing_hooks_are_left_alone(self):
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho mine\n")
        self.assertIn("already exists", self.peek("--install-hook", code=2))
        self.assertIn("echo mine", hook.read_text())
        hook.write_text("#!/bin/sh\nmake test\npushpeek --hook \"$1\"\n")
        self.peek("--install-hook", code=2)
        self.assertIn("make test", hook.read_text())
        hook.unlink()
        self.peek("--install-hook", code=0)
        self.peek("--install-hook", code=0)
        self.git("config", "core.hooksPath", ".husky")
        self.assertIn("hook manager", self.peek("--install-hook", code=2))


if __name__ == "__main__":
    unittest.main()
