#!/usr/bin/env python3
"""See what your next git push would make public, and stop it if it is private.

pushpeek                  check the commits your next push would send
pushpeek --all            check every commit, branch and tag (before going public)
pushpeek --install-hook   run the check before every push in this repository

Nothing is uploaded or changed. Matching values are never printed.
Exit codes: 0 nothing to stop, 1 stop, 2 the check could not run.
"""
import argparse
import fnmatch
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

__version__ = "0.1.0"

BIG = 5 * 1024 * 1024
STOP, LOOK = "STOP", "LOOK"

PRIVATE_FILE = re.compile(
    r"(^|/)(\.env(\.[^/]+)?|\.envrc|\.dev\.vars|\.netrc|\.pgpass|\.htpasswd|id_(rsa|dsa|ecdsa|ed25519)"
    r"|credentials[^/]*\.json|client_secret[^/]*\.json|service[-_]account[^/]*\.json)$"
    r"|\.(pem|key|p12|pfx|jks|keystore|kdbx|keychain(-db)?)$"
    r"|\.(sqlite3?|db|dump|mbox|pst|eml|vcf)$", re.I)
SAFE_FILE = re.compile(r"(^|/)\.env\.(example|sample|template|dist)$|\.pub$", re.I)
DATA_FILE = re.compile(r"\.(csv|tsv|xlsx?|numbers|docx?|pages|pdf|pptx?|ics|sql|bak|har)$", re.I)

# Each pattern has a plain hint that must be present first, which keeps long histories fast.
SECRETS = [
    ("private key", "PRIVATE KEY", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("AWS access key", "IA", re.compile(r"\b(?:AKIA|ASIA)[A-Z2-7]{16}\b")),
    ("GitHub token", "_", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("GitLab token", "glpat-", re.compile(r"\bglpat-[\w-]{20,}")),
    ("Slack token", "xox", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{20,}")),
    ("Stripe live key", "k_live_", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{20,}")),
    ("Anthropic key", "sk-ant-", re.compile(r"\bsk-ant-[\w-]{24,}")),
    ("OpenAI key", "sk-", re.compile(r"\bsk-(?:proj|svcacct|admin)-[\w-]{24,}")),
    ("Google API key", "AIza", re.compile(r"\bAIza[\w-]{35}")),
    ("npm token", "npm_", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("password in a link", "://", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"<>{}$]*:(?!password@|pass@|\*+@)[^\s:/@'\"<>{}$]{4,}@", re.I)),
]
EMAIL = re.compile(r"(?<![/\w.+-])[\w.+-]{1,64}@(?:[\w-]{1,63}\.){1,8}[a-z]{2,24}\b", re.I)
FAKE_EMAIL = re.compile(r"@(?:[\w-]+\.)*example\.\w+$|\.(?:invalid|test|example|localhost)$|no-?reply|^git@", re.I)
PHONE = re.compile(r"(?<![\w.-])(?:\+1[ .-]?)?\(?[2-9]\d\d\)?[ .-][2-9]\d\d[ .-]\d{4}(?![\w-])")
HOME = re.compile(r"(?:/Users/|/home/|\b[A-Z]:\\{1,2}Users\\{1,2})([A-Za-z0-9][\w.-]*)")
FAKE_HOME = {"user", "username", "you", "yourname", "your-name", "me", "name", "example", "runner", "ubuntu",
             "vscode", "node", "app", "shared", "public", "default", "alice", "bob", "foo", "jane", "john"}
RULES = ("private-file", "secret", "private-word", "big-file", "photo-location", "data-file",
         "email", "phone", "home-path", "outside-link", "identity")


class Problem(Exception):
    """The check could not run."""


def run(args, cwd=None):
    try:
        return subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise Problem(args[0] + " is not installed")


def git(*args, ok=False):
    done = run(["git", "--no-replace-objects", *args])
    if done.returncode and not ok:
        raise Problem("git " + args[0] + ": " + done.stderr.decode(errors="replace").strip())
    return b"" if done.returncode else done.stdout


def text_of(raw):
    return raw.decode("utf-8", "surrogateescape")


# ---- What would be sent ---------------------------------------------------

def push_remote():
    """The remote a plain `git push` would use, or None."""
    branch = text_of(git("symbolic-ref", "-q", "--short", "HEAD", ok=True)).strip()
    keys = ["remote.pushDefault"]
    if branch:
        keys = ["branch." + branch + ".pushRemote", *keys, "branch." + branch + ".remote"]
    for key in keys:
        value = text_of(git("config", "--get", key, ok=True)).strip()
        if value:
            return value
    remotes = text_of(git("remote", ok=True)).split()
    return "origin" if "origin" in remotes else (remotes[0] if len(remotes) == 1 else None)


def hook_tips(lines):
    """Read git's pre-push lines: local ref, local id, remote ref, remote id."""
    tips, known = [], []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local, there = parts[1], parts[3]
        if local.strip("0"):
            tips.append(local)
        if there.strip("0") and git("cat-file", "-t", there, ok=True):
            known.append(there)
    return tips, known


def commits(revs):
    """Newest first. Yields (commit id, names and emails, message, [(mode, blob, path)])."""
    # -c lists a merge's own changes only; showRoot covers a user setting that hides first commits.
    out = git("-c", "log.showRoot=true", "-c", "log.showSignature=false", "log", "-z", "-c", "--raw",
              "--no-abbrev", "--encoding=UTF-8", "--no-renames", "--no-relative", "--no-color", "--no-notes",
              "--format=%x01%x01%H%x02%an%x02%ae%x02%cn%x02%ce%x02%B%x02", *revs, "--")
    for chunk in re.split(rb"(?:^|\0)\x01\x01(?=[0-9a-f]{40})", out):
        fields = chunk.split(b"\x02")
        if len(fields) < 7:
            continue
        head, changes = fields[:5], fields[-1]
        files, parts = [], changes.lstrip(b"\0\n").split(b"\0")
        i = 0
        while i + 1 < len(parts):
            meta = parts[i].strip(b"\n")
            if not meta.startswith(b":"):
                i += 1
                continue
            parents = len(meta) - len(meta.lstrip(b":"))
            columns = meta.lstrip(b":").split(b" ")
            files.append((columns[parents].decode(), columns[2 * parents + 1].decode(), text_of(parts[i + 1])))
            i += 2
        yield (head[0].decode(), [text_of(h) for h in head[1:]], text_of(b"\x02".join(fields[5:-1])), files)


class Blobs:
    """Read file contents out of git without checking anything out."""

    def __init__(self):
        self.sizes, self.pipes = {}, {}

    def ask(self, kind, blob):
        if kind not in self.pipes:
            self.pipes[kind] = subprocess.Popen(["git", "--no-replace-objects", "cat-file", kind],
                                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        pipe = self.pipes[kind]
        pipe.stdin.write(blob.encode() + b"\n")
        pipe.stdin.flush()
        answer = pipe.stdout.readline().split()
        if len(answer) != 3:
            raise Problem("git could not read object " + blob[:10])
        return pipe, int(answer[2])

    def size(self, blob):
        if blob not in self.sizes:
            self.sizes[blob] = self.ask("--batch-check", blob)[1]
        return self.sizes[blob]

    def read(self, blob):
        pipe, size = self.ask("--batch", blob)
        data = pipe.stdout.read(size)
        pipe.stdout.read(1)
        return data

    def close(self):
        for pipe in self.pipes.values():
            pipe.stdin.close()
            pipe.stdout.close()
            pipe.wait()


# ---- What counts as private -----------------------------------------------

def is_photo(data):
    return (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[4:8] == b"ftyp"
            or data[:4] == b"RIFF" and data[8:12] == b"WEBP" or data[:4] in (b"II*\0", b"MM\0*"))


def has_location(data):
    """True when a photo carries GPS coordinates.

    JPEG, HEIC, PNG, WebP and TIFF wrap the same EXIF block in different ways, so look for the
    block itself and then read it strictly. Random bytes do not pass the checks below.
    """
    for mark, order in ((b"II*\0", "little"), (b"MM\0*", "big")):
        start = data.find(mark)
        while start >= 0:
            if exif_location(data, start, order):
                return True
            start = data.find(mark, start + 1)
    # Some editors store the location as XMP text instead.
    return re.search(rb"exif:GPSLatitude\s*(?:=\s*[\"']|>)\s*\d", data) is not None


def exif_location(data, start, order):
    def number(at, size):
        return int.from_bytes(data[at:at + size], order)

    def entries(offset):
        at = start + offset
        for n in range(number(at, 2) if offset >= 8 else 0):
            row = at + 2 + 12 * n
            if row + 12 > len(data):
                return
            yield number(row, 2), number(row + 2, 2), number(row + 4, 4), number(row + 8, 4)

    for tag, kind, count, value in entries(number(start + 4, 4)):
        if (tag, kind, count) == (0x8825, 4, 1):
            for tag, kind, count, value in entries(value):
                # Latitude or longitude: three fractions. All zeros means it was wiped.
                if tag in (2, 4) and (kind, count) == (5, 3):
                    parts = data[start + value:start + value + 24]
                    if len(parts) == 24 and any(parts):
                        return True
    return False


def read_list(path):
    try:
        return path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise Problem(str(path) + " is not saved as UTF-8 text")


def load_words():
    """Your own private words. Kept outside the files git tracks."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    places = [Path(base) / "pushpeek" / "words",
              Path(text_of(git("rev-parse", "--git-common-dir")).rstrip("\n")) / "pushpeek-words"]
    words = set()
    for place in places:
        if place.is_file():
            for line in read_list(place):
                if line.strip() and not line.startswith("#"):
                    words.add(line.strip())
    if not words:
        return None
    longest = sorted(words, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in longest) + r")(?!\w)", re.I)


def is_allowed(allowed, rule, path):
    return any(rule == r and fnmatch.fnmatchcase(path, p) for r, p in allowed)


def load_allowed(top):
    """Lines of `rule  path-pattern` in .pushpeek-allow at the top of the repository."""
    allowed = []
    path = Path(top) / ".pushpeek-allow"
    if not path.is_file():
        return allowed
    for number, line in enumerate(read_list(path), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        rule, _, pattern = line.partition(" ")
        if rule not in RULES or not pattern.strip():
            raise Problem(".pushpeek-allow line %d: expected `rule path`, with a rule from: %s"
                          % (number, ", ".join(RULES)))
        allowed.append((rule, pattern.strip()))
    return allowed


def check_text(text, words):
    """Yield (level, rule, line number, reason) for text. Never yields the value."""
    def line(match):
        return text.count("\n", 0, match.start()) + 1

    for label, hint, pattern in SECRETS:
        match = pattern.search(text) if hint in text else None
        if match:
            yield STOP, "secret", line(match), "looks like a real " + label
    match = words.search(text) if words else None
    if match:
        yield STOP, "private-word", line(match), "contains one of your private words"
    for rule, label, hint, pattern, is_fake in (
            ("email", "email address", "@", EMAIL, lambda m: FAKE_EMAIL.search(m.group())),
            ("phone", "phone number", "", PHONE, lambda m: re.search(r"\b555\b", m.group())),
            ("home-path", "home folder path with a user name", "", HOME, lambda m: m.group(1).lower() in FAKE_HOME)):
        hits = [m for m in pattern.finditer(text) if not is_fake(m)] if hint in text else []
        if hits:
            more = " (%d in this file)" % len(hits) if len(hits) > 1 else ""
            yield LOOK, rule, line(hits[0]), label + more


def check_file(mode, blob, path, blobs, words, big_ok):
    if words and words.search(path):
        yield STOP, "private-word", 0, "file name contains one of your private words"
    if PRIVATE_FILE.search(path) and not SAFE_FILE.search(path):
        yield STOP, "private-file", 0, "this kind of file usually holds keys or personal data"
    size = blobs.size(blob)
    if size > BIG and not big_ok:
        yield STOP, "big-file", 0, "%d MB, not searched; big files stay in history forever" % (size // 1048576)
        return
    if DATA_FILE.search(path):
        yield LOOK, "data-file", 0, "document or data export, open it and check"
    data = blobs.read(blob)
    if mode == "120000":
        if data.startswith(b"/") or re.match(rb"[A-Za-z]:", data):
            yield LOOK, "outside-link", 0, "link to a place outside this repository"
        return
    if is_photo(data) and has_location(data):
        yield STOP, "photo-location", 0, "photo contains the GPS location where it was taken"
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    elif b"\0" in data[:8000]:
        return
    else:
        text = data.decode("utf-8", "replace")
    yield from check_text(text, words)


# ---- Putting it together --------------------------------------------------

def mask(email):
    name, at, host = email.partition("@")
    return email if not at or FAKE_EMAIL.search(email) else name[:1] + "***@" + host


def tip_files(tips):
    """(blob, path) pairs that are still there at the end of what is being sent."""
    here = set()
    for tip in tips:
        for row in git("ls-tree", "-r", "-z", tip, ok=True).split(b"\0"):
            meta, tab, path = row.partition(b"\t")
            if tab:
                here.add((meta.split()[2].decode(), text_of(path)))
    return here


def tag_texts(tips):
    for tip in tips:
        # A tag can point at another tag, so follow the chain.
        while git("cat-file", "-t", tip, ok=True).strip() == b"tag":
            head, _, message = text_of(git("cat-file", "tag", tip)).partition("\n\n")
            tagger = re.search(r"^tagger (.*) <(.*)>", head, re.M)
            yield tip, tagger.groups() if tagger else None, message
            tip = head.split("\n", 1)[0].split(" ")[1]


def inspect(revs, tips, words, allowed):
    """Return (commit count, file count, identities, findings)."""
    findings, seen, paths, people, count = {}, set(), set(), {}, 0
    now = tip_files(tips)

    def add(level, rule, path, where, reason, commit, gone=False):
        if is_allowed(allowed, rule, path):
            return
        # Newest first, so the first hit for a file and reason is the most recent one.
        findings.setdefault((level, rule, path, reason.split(" (")[0]), (where, reason, commit, gone))

    def add_person(name, email, commit):
        people.setdefault((name, email), commit)
        if words and (words.search(name) or words.search(email)):
            add(STOP, "private-word", "(commit author)", 0, "name or email contains one of your private words", commit)

    blobs = Blobs()
    try:
        for commit, who, message, files in commits(revs):
            count += 1
            add_person(who[0], who[1], commit)
            add_person(who[2], who[3], commit)
            # Sign-off and co-author lines repeat identities on purpose.
            body = re.sub(r"(?im)^(signed-off|co-authored|reviewed|acked|tested)-by:.*$", "", message)
            for level, rule, line, reason in check_text(body, words):
                add(level, rule, "(commit message)", line, reason, commit)
            for mode, blob, path in files:
                if mode in ("000000", "160000"):
                    continue
                paths.add(path)
                if (blob, path) in seen:
                    continue
                seen.add((blob, path))
                for level, rule, line, reason in check_file(mode, blob, path, blobs, words,
                                                            is_allowed(allowed, "big-file", path)):
                    add(level, rule, path, line, reason, commit, (blob, path) not in now)
    finally:
        blobs.close()
    for tag, tagger, message in tag_texts(tips):
        if tagger:
            add_person(tagger[0], tagger[1], tag)
        for level, rule, line, reason in check_text(message, words):
            add(level, rule, "(tag message)", line, reason, tag)
    return count, len(paths), people, findings


def gitleaks(revs):
    """Optional second opinion that knows many more key formats."""
    done = run(["gitleaks", "git", ".", "--redact", "--no-banner", "--log-level=error", "--exit-code=9",
                "--log-opts=" + " ".join(revs)])
    if done.returncode not in (0, 9):
        raise Problem("gitleaks could not finish: " + done.stderr.decode(errors="replace").strip()[-300:])
    return done.returncode == 9


HOOK_HELP = ("Put this line above everything else in the pre-push hook instead:\n"
             "    pushpeek --hook \"$1\" || exit 1\n"
             "If other commands in that hook read the list of refs, as git lfs does, see the README.")


def install_hook():
    if git("config", "--get", "core.hooksPath", ok=True).strip():
        raise Problem("this repository already uses a hook manager (core.hooksPath is set).\n" + HOOK_HELP)
    folder = Path(text_of(git("rev-parse", "--git-path", "hooks")).rstrip("\n"))
    hook, copy = folder / "pre-push", folder / "pushpeek.py"
    script = "'" + copy.resolve().as_posix().replace("'", "'\\''") + "'"
    wanted = ("#!/bin/sh\n# Added by pushpeek. Delete this file to remove it.\n"
              # Run each one first: Windows has a python3 that only opens the app store.
              "for python in python3 python py; do\n"
              '  "$python" -c "" >/dev/null 2>&1 && exec "$python" ' + script + ' --hook "$1"\n'
              "done\n"
              'echo "pushpeek could not run: Python was not found" >&2\n'
              "exit 2\n").encode("utf-8", "surrogateescape")
    if hook.is_symlink() or (hook.exists() and hook.read_bytes() != wanted):
        raise Problem("a pre-push hook already exists, so nothing was changed.\n" + HOOK_HELP)
    folder.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != copy.resolve():
        shutil.copyfile(__file__, str(copy))
    hook.write_bytes(wanted)
    hook.chmod(0o755)
    print("Installed. Every push from this repository is now checked first.")
    print("To remove it, delete " + str(hook))


def report(counts, people, findings, extra, target, strict):
    count, files = counts
    print("pushpeek: %d commit%s and %d file%s would be sent to %s\n"
          % (count, "" if count == 1 else "s", files, "" if files == 1 else "s", target))
    rows = sorted(findings.items(), key=lambda item: (item[0][0] != STOP, item[0][2], item[1][0]))
    for (level, rule, path, _), (line, reason, commit, gone) in rows:
        place = path + (":%d" % line if line else "")
        print("%s  %s\n      %s [%s]" % (level, place, reason, rule))
        if gone:
            print("      changed or deleted later, but still in history at " + commit[:10])
        elif path.startswith("("):
            print("      in " + commit[:10])
    if extra:
        print("STOP  gitleaks found more\n      run `gitleaks git --redact -v` for the details")
    shown = sorted({"%s <%s>" % (name, mask(email)) for name, email in people})
    if shown:
        print("%sNames and emails on these commits:" % ("\n" if rows or extra else ""))
        for person in shown[:10]:
            print("      " + person)
        if len(shown) > 10:
            print("      and %d more" % (len(shown) - 10))
    stops = sum(1 for key in findings if key[0] == STOP) + bool(extra)
    looks = len(findings) - stops + bool(extra)
    print()
    if stops:
        print("STOP: %d thing%s to fix before you push. Deleting a file in a new commit is not enough."
              % (stops, "" if stops == 1 else "s"))
        return 1
    if looks:
        print("%s: %d thing%s to look at." % ("STOP" if strict else "OK to push, but look first",
                                              looks, "" if looks == 1 else "s"))
        return 1 if strict else 0
    print("Nothing private found. That is not a guarantee, so still skim your diff.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pushpeek", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", nargs="?", default=".", help="repository to check (default: here)")
    parser.add_argument("--all", action="store_true", help="check all history, not just unsent commits")
    parser.add_argument("--remote", help="compare with this remote instead of the one git would push to")
    parser.add_argument("--strict", action="store_true", help="also stop on LOOK items")
    parser.add_argument("--gitleaks", action="store_true", help="also run gitleaks, if you have it installed")
    parser.add_argument("--install-hook", action="store_true", help="check before every push in this repository")
    parser.add_argument("--hook", metavar="REMOTE", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="version", version="pushpeek " + __version__)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        try:
            os.chdir(args.path)
        except OSError as error:
            raise Problem(str(error))
        top = text_of(git("rev-parse", "--show-toplevel")).rstrip("\n")
        os.chdir(top)
        if args.install_hook:
            install_hook()
            return 0
        known = []
        if args.hook is not None:
            tips, known = hook_tips(sys.stdin)
            remote = args.hook
        elif args.all:
            tips = text_of(git("for-each-ref", "--format=%(objectname)", "refs/heads", "refs/tags",
                               "refs/remotes")).split()
            tips += text_of(git("rev-parse", "-q", "--verify", "HEAD", ok=True)).split()
            remote = None
        else:
            tips = text_of(git("rev-parse", "-q", "--verify", "HEAD", ok=True)).split()
            remote = args.remote or push_remote()
        if not tips:
            print("pushpeek: nothing to send.")
            return 0
        tips = list(dict.fromkeys(tips))
        revs = list(tips)
        if remote:
            revs += ["--not", "--remotes=" + remote, *known]
        target = "anyone who can see this repository" if args.all else (remote or "a new remote")
        count, files, people, findings = inspect(revs, tips, load_words(), load_allowed(top))
        if not count and not findings:
            print("pushpeek: nothing new to send to " + target + ".")
            return 0
        extra = gitleaks(revs) if args.gitleaks else False
        return report((count, files), people, findings, extra, target, args.strict)
    except Problem as problem:
        print("pushpeek could not run: " + str(problem), file=sys.stderr)
        return 2
    except Exception as error:  # A crash must never look like a finding, or like a pass.
        print("pushpeek could not run: unexpected %s: %s" % (type(error).__name__, error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
