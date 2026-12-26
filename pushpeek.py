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
import io
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zlib
from pathlib import Path

__version__ = "0.2.0"

BIG = 5 * 1024 * 1024
STOP, LOOK = "STOP", "LOOK"

PRIVATE_FILE = re.compile(
    r"(^|/)([^/]*\.env|\.env[.~_-][^/]*|\.envrc|\.dev\.vars|\.netrc|\.pgpass|\.htpasswd|id_(rsa|dsa|ecdsa|ed25519)"
    r"|credentials[^/]*\.json|client_secret[^/]*\.json|service[-_]account[^/]*\.json)$"
    r"|\.(pem|key|ppk|p12|pfx|jks|keystore|kdbx|keychain(-db)?)$"
    r"|\.(sqlite3?|db3?)(-(wal|shm|journal))?$|\.(mdb|accdb|dump|mbox|mbx|pst|olm|msg|emlx?|vcf|vcard)$", re.I)
SAFE_FILE = re.compile(r"(^|/)[^/]*\.env[^/]*[._-](example|sample|template|dist)(\.(md|txt))?$|(^|/)thumbs\.db$", re.I)
DATA_FILE = re.compile(
    r"\.(csv|tsv|xls[xmb]?|ods|numbers|doc[xm]?|odt|rtf|pages|pdf|ppt[xm]?|odp|ics|sql|bak|har)(\.(gz|bz2|xz|zst|zip))?$",
    re.I)


def fake_key(match):
    return match.group().endswith("EXAMPLE")  # the key in Amazon's own documentation


def fake_password(match):
    user, password = match.group(1).lower(), match.group(2)
    if password in {"__PASSWORD__", "[REDACTED]", "YOUR_PASSWORD_HERE"}:
        return True
    return (password.lower() == user or re.search(
        r"^(your[-_]?)?(password|passwd|pass|pwd)$|^(changeme|example)$|[$#%{]\{|[$%]\(|^[{<*]|^\.\.\."
        r"|^\$\w*(pass|pwd|secret|token)\w*$|^\$[a-z_]{0,12}pw$", password, re.I) is not None
            or re.search(r"^\$[A-Z][A-Z0-9_]*$|^%[A-Z_]+%$|^%[sdv]([^0-9a-fA-F]|$)", password) is not None)


# Each pattern has a plain hint that must be present first, which keeps long histories fast.
SECRETS = [
    # The marker alone is common in code, so some key material has to follow it.
    ("private key", "PRIVATE KEY", re.compile(
        r"-{4,5} ?BEGIN (?:[A-Z0-9]{1,20} ){0,6}PRIVATE KEY(?: BLOCK)? ?-{4,5}"
        r"(?:[\s\\nr>#*/]{1,10}(?:Proc-Type|DEK-Info|Comment|Version|Subject):|(?:(?!-{4,5} ?END)[\s\S]){0,120}?"
        r"(?=[A-Z0-9+/]{0,39}[a-z])(?=[a-z0-9+/]{0,39}[A-Z])[A-Za-z0-9+/]{40})"),
     None),
    ("private key", "PuTTY-User-Key-File-", re.compile(r"PuTTY-User-Key-File-\d+: "), None),
    ("AWS access key", "A", re.compile(r"(?<![^\W_])(?:AKIA|ASIA)[A-Z2-7]{16}(?![^\W_])"), fake_key),
    ("GitHub token", "_", re.compile(r"(?<![^\W_])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})"), None),
    ("GitLab token", "glpat-", re.compile(r"(?<![^\W_])glpat-[\w-]{20,}"), None),
    ("Slack token", "xox", re.compile(r"(?<![^\W_])xox[abeoprs]-[A-Za-z0-9-]{20,}"), None),
    ("Stripe live key", "k_live_", re.compile(r"(?<![^\W_])[rs]k_live_[A-Za-z0-9]{20,}"), None),
    ("Anthropic key", "sk-ant-", re.compile(r"(?<![^\W_])sk-ant-[\w-]{24,}"), None),
    ("OpenAI key", "sk-", re.compile(r"(?<![^\W_])sk-(?:proj|svcacct|admin)-[\w-]{24,}"), None),
    ("Google API key", "AIza", re.compile(r"(?<![^\W_])AIza[\w-]{35}"), None),
    ("npm token", "npm_", re.compile(r"(?<![^\W_])npm_[A-Za-z0-9]{36}(?![^\W_])"), None),
    ("password in a link", "://", re.compile(
        r"\b[a-z][a-z0-9+.-]{0,20}://([^\s:/@'\"<>]{0,100}):([^\s/@'\"<>]{3,200})@", re.I), fake_password),
]
EMAIL = re.compile(r"(?<!://)(?<![\w.+-])[\w.+-]{1,64}@(?:[\w-]{1,63}\.){1,8}[a-z]{2,24}\b", re.I)
FAKE_EMAIL = re.compile(r"@(?:[\w-]+\.)*example\.\w+$|\.(?:invalid|test|example|localhost)$|no-?reply|^git@"
                        r"|@[1-9]\d?x\.(?:bmp|tiff?|ico)$|@\d+\.\d+\.\d+\.(?:tgz|tar\.gz|(?:min\.)?[cm]?js\.map)$"
                        r"|\.(?:png|jpe?g|gif|webp|avif|svg|[cm]?js|css|html|json)$", re.I)
GIT_PATH = re.compile(r":[\w.-]+(?:/[\w.-]+)+\.git(?=$|[\s'\"),])")
# Keep the North American exchange checks. Elsewhere require a literal plus and
# 9 to 15 digits. Spaces may be nonbreaking, but must never span lines.
PHONE = re.compile(r"(?<![^\W_])(?<!\d[.-])(?<![.+])"
                   r"(?:(?:1[ .-]?)?\([2-9]\d\d\)[ .-]?[2-9]\d\d[ .-]?\d{4}|(?:1[ .-])?[2-9]\d\d[ .-][2-9]\d\d[ .-]\d{4}"
                   r"|\+1[ .-]?\(?[2-9]\d\d\)?[ .-]?[2-9]\d\d[ .-]?\d{4}"
                   r"|\+[2-9](?:\)?[ .\u00a0\u202f-]?\(?[0-9]){8,14}(?![.-]\d))(?![^\W_])(?!-\w)")
HOME = re.compile(r"(?:/Users/|/home/|\b[A-Za-z]:[\\/]{1,2}[Uu][Ss][Ee][Rr][Ss][\\/]{1,2})(\w[\w.-]*)")
FAKE_HOME = {"user", "username", "you", "yourname", "your-name", "me", "name", "example", "runner", "ubuntu",
             "vscode", "node", "app", "shared", "public", "default", "foo"}
RULES = ("private-file", "secret", "private-word", "big-file", "photo-location", "data-file",
         "email", "phone", "home-path", "outside-link", "identity", "unchecked",
         "pdf-author", "video-location", "video-metadata")


def fake_email(match):
    # An scp-style Git remote has a repository path immediately after the host.
    return FAKE_EMAIL.search(match.group()) or GIT_PATH.match(match.string, match.end())


def fake_phone(match):
    number = match.group()
    if number.startswith("+") and not number.startswith("+1"):
        # A plus also introduces added lines and hunk offsets in a diff.
        if re.fullmatch(r"\+\d{1,3}(?:\.\d{1,3}){3}", number):
            return all(int(part) <= 255 for part in number[1:].split("."))
        before = match.string[max(0, match.start() - 48):match.start()]
        return (re.match(r"\+20\d\d-(?:0[1-9]|1[012])-(?:0[1-9]|[12]\d|3[01]) ", number) is not None
                or re.search(r"@@ -\d+(?:,\d+)? $", before) is not None)
    after = match.string[match.end():match.end() + 2]
    if re.fullmatch(r"\d{3}\.\d{3}\.\d{4}", number) and re.match(r"\.\d", after):
        return True  # first three parts of a longer version number
    return re.sub(r"\D", "", number)[-7:-4] == "555"


class Problem(Exception):
    """The check could not run."""


def run(args, feed=None, timeout=None, env=None):
    """Run a command. It never sees our own standard input, which may hold git's list of refs."""
    source = {"input": feed} if feed is not None else {"stdin": subprocess.DEVNULL}
    try:
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                              env=dict(os.environ, **env) if env else None, **source)
    except FileNotFoundError:
        raise Problem(args[0] + " is not installed")


def git(*args, ok=False, feed=None, env=None):
    done = run(["git", "--no-replace-objects", *args], feed, env=env)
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
        if value and value != ".":  # a branch can follow another branch in this same repository
            return value
    remotes = text_of(git("remote", ok=True)).split()
    return "origin" if "origin" in remotes else (remotes[0] if len(remotes) == 1 else None)


def push_addresses(remote):
    """A remote can push to several places at once."""
    return text_of(git("remote", "get-url", "--push", "--all", remote, ok=True)).splitlines() or [remote]


def hook_tips(lines):
    """Read git's pre-push lines: local ref, local id, remote ref, remote id.

    The local ref can be an expression with spaces in it, so split from the right.
    """
    tips, known = [], set()
    for line in lines:
        line = line.rstrip(b"\r\n")
        if not line:
            continue
        parts = line.rsplit(b" ", 3)
        if len(parts) != 4 or not all(re.fullmatch(rb"[0-9a-f]{40,64}", parts[n]) for n in (1, 3)):
            raise Problem("could not understand what git said it is pushing")
        if parts[1].strip(b"0"):
            tips.append((parts[1].decode(), text_of(parts[2])))
        if parts[3].strip(b"0"):
            known.add(parts[3].decode())
    return tips, known


def ask_remote(address):
    """{ref name: id} for what is at this address right now, or None if it did not answer.

    Remote-tracking branches are only a memory. They are wrong after a remote moves, and they
    describe the fetch address even when pushes go somewhere else.
    """
    try:
        # Git has already applied any address rewriting rules. If they would change it again, we
        # would ask the wrong place.
        if text_of(git("ls-remote", "--get-url", "--", address, ok=True)).rstrip("\n") != address:
            return None
        done = run(["git", "ls-remote", "--", address], timeout=15, env={"GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return None
    if done.returncode:
        return None
    rows = (row.partition(b"\t") for row in done.stdout.splitlines())
    return {text_of(name): i.decode() for i, tab, name in rows if tab}


def here(ids):
    """The ids this repository also has, with the kind of each object."""
    ids = sorted(ids)
    out = git("cat-file", "--batch-check=%(objectname) %(objecttype)", env={"GIT_NO_LAZY_FETCH": "1"},
              feed="".join(i + "\n" for i in ids).encode()) if ids else b""
    rows = (row.decode().split() for row in out.splitlines())
    return {row[0]: row[1] for row in rows if len(row) == 2 and row[1] in ("commit", "tag", "tree", "blob")}


def starts(tips):
    """The commits that these ids lead to."""
    found = (git("rev-parse", "-q", "--verify", tip + "^{commit}", ok=True).decode().strip() for tip in tips)
    return [commit for commit in found if commit]


def meeting_points(heads, others, env=None):
    """Where the history of each head joins the history of the others."""
    found = set()
    for head in heads if others else ():
        found.update(git("merge-base", "--all", head, *others, ok=True, env=env).decode().split())
    return found


def shared_history(remote, address, answer, heads, have):
    """Commits that are inside branches the remote has moved forward since the last fetch.

    Someone else pushed, so the newest ids there mean nothing here yet. Get them into a temporary
    folder, find where the two histories meet, and leave this repository as it was.
    """
    prefix = "refs/remotes/" + remote + "/"
    seen = {"refs/heads/" + name[len(prefix):]: i for i, _, name in refs(prefix)}
    # The main branch counts under any name, because it may have been renamed.
    ahead = [name for name, i in answer.items() if name.startswith("refs/heads/") and i not in have
             and (name in seen or i == answer.get("HEAD"))]
    if not ahead or not heads:
        return set()

    def count(limits):
        lines = heads + ["^" + i for i, kind in here(limits).items() if kind in ("commit", "tag")]
        return int(git("rev-list", "--count", "--stdin", feed="".join(x + "\n" for x in lines).encode()))

    if count(have) == count(set(have) | set(seen.values())):
        return set()  # the remote's newer commits would not change the answer
    objects = os.path.abspath(text_of(git("rev-parse", "--git-path", "objects")).rstrip("\n"))
    if os.pathsep in objects:
        objects = '"' + objects.replace("\\", "\\\\").replace('"', '\\"') + '"'
    with tempfile.TemporaryDirectory() as folder:
        older = os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")
        env = {"GIT_OBJECT_DIRECTORY": folder, "GIT_TERMINAL_PROMPT": "0",
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects + (os.pathsep + older if older else "")}
        try:
            done = run(["git", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "fetch.writeCommitGraph=false",
                        "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", "--",
                        address, *ahead], timeout=60, env=env)
        except subprocess.TimeoutExpired:
            return set()
        return set() if done.returncode else meeting_points(heads, [answer[name] for name in ahead], env)


def already_there(remote, addresses, tips):
    """Ids that every address already has, or None if one of them did not answer."""
    known, heads = None, starts(tips)
    for address in addresses:
        answer = ask_remote(address)
        if answer is None:
            return None
        ids = set(answer.values())
        ids |= shared_history(remote, address, answer, heads, set(here(ids)))
        if known is None:
            known = ids
        else:
            # Two places can be at different points, so keep only what both of them have.
            first = meeting_points(heads, starts(here(known)))
            known = known & ids | meeting_points(first, starts(here(ids)))
    return known


def commits(revs):
    """Newest first. Yields (commit id, [(mode, blob, path)])."""
    # -c lists a merge's own changes only; showRoot covers a user setting that hides first commits.
    out = git("-c", "log.showRoot=true", "-c", "log.showSignature=false", "log", "-z", "-c", "--raw",
              "--no-abbrev", "--no-renames", "--no-relative", "--no-color", "--no-notes", "--no-decorate",
              "--encoding=UTF-8", "--format=%H", "--stdin", feed="".join(rev + "\n" for rev in revs).encode())
    parts, commit, files, i = out.split(b"\0"), None, [], 0
    while i < len(parts):
        part = parts[i].strip(b"\n")
        i += 1
        if part.startswith(b":"):
            # The next part is always the file name, whatever characters it contains.
            parents = len(part) - len(part.lstrip(b":"))
            columns = part.lstrip(b":").split(b" ")
            files.append((columns[parents].decode(), columns[2 * parents + 1].decode(), text_of(parts[i])))
            i += 1
        elif part:
            if commit:
                yield commit, files
            commit, files = part.decode(), []
    if commit:
        yield commit, files


PERSON = re.compile(r"^ ?(?:author|committer|tagger) (.*?) ?<([^>\n]*)> -?\d+ [+-]\d+$", re.M)
TRAILER = re.compile(r"^[A-Za-z-]+-by: *(.*?) *<([^>\n]*)>.*$", re.M)
SIGNATURE = re.compile(r"-----BEGIN (PGP SIGNATURE|SSH SIGNATURE|SIGNED MESSAGE)-----.*?-----END \1-----", re.S)
OBJECT_ID = re.compile(r"^ ?(?:tree|parent|object) [0-9a-f]{40,64}$", re.M)


def without_random_letters(text):
    """Leave out commit ids and signatures, where a short private word can turn up by chance."""
    return SIGNATURE.sub(lambda m: re.sub(r"(?m)^ ?(\S{40,}|\S*=\S*)$", "", m.group()), OBJECT_ID.sub("", text))


def open_note(raw):
    """Split a raw commit or tag into (people, everything else as text)."""
    encoding = re.search(rb"^encoding (\S+)$", raw.partition(b"\n\n")[0], re.M)
    text = ""
    for name in (encoding.group(1).decode("latin-1") if encoding else "utf-8", "utf-8", "latin-1"):
        try:
            text = raw.decode(name)
        except (LookupError, ValueError):
            continue
        if text.startswith(("tree ", "object ")):
            break
    # A merge of a signed tag keeps a copy of that tag in the headers, so read those too.
    head, gap, message = text.partition("\n\n")
    return PERSON.findall(head) + TRAILER.findall(message), PERSON.sub("", head) + gap + message


class BlobStream:
    """A single object from cat-file. Never read into the next object."""

    def __init__(self, pipe, size):
        self.pipe = pipe
        self.remaining = size
        self.prefix = pipe.read(min(size, 8192))
        if len(self.prefix) != min(size, 8192):
            raise Problem("git returned an incomplete file")
        self.photo = None
        self.location = False

    def read(self, size):
        size = min(size, self.remaining)
        head, self.prefix = self.prefix[:size], self.prefix[size:]
        data = head + self.pipe.read(size - len(head))
        if len(data) != size:
            raise Problem("git returned an incomplete file")
        self.remaining -= size
        # Previous releases checked EXIF and XMP in every ftyp file. Keep
        # looking across box boundaries, even when skipping media data.
        if self.photo is not None and not self.location:
            self.photo.extend(data)
            if len(self.photo) >= 262144 or not self.remaining:
                self.location = has_location(self.photo)
                del self.photo[:-65536]
        return data

    def finish(self):
        while self.remaining:
            self.read(65536)
        if self.pipe.read(1) != b"\n":
            raise Problem("git returned an incomplete file")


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

ZIP_DEPTH = 3
ZIP_MEMBERS = 512
ZIP_BYTES = 16 * 1024 * 1024


def is_archive(path, data):
    return (path.lower().endswith((".zip", ".docx", ".xlsx", ".pptx"))
            or data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")))


def zip_member(data, info, end):
    """Read a stored or deflated member. Never trust even a small reported size."""
    import struct
    import zipfile

    at = info.header_offset
    if at < 0 or at + 30 > end:
        raise ValueError
    # The 30-byte local header is followed by the name, extra fields, then data.
    mark, flags, method, name, extra = struct.unpack_from("<4s2xHH16xHH", data, at)
    start = at + 30 + name + extra
    if (mark != b"PK\x03\x04" or flags != info.flag_bits or flags & 0x61
            or method != info.compress_type or start + info.compress_size > end
            or data[at + 30:at + 30 + name].decode("utf-8" if flags & 0x800 else "cp437") != info.orig_filename):
        raise ValueError
    raw = memoryview(data)[start:start + info.compress_size]
    if method == zipfile.ZIP_DEFLATED:
        # ZipFile.read can silently truncate output to the size in the directory.
        stream = zlib.decompressobj(-15)
        raw = stream.decompress(raw, info.file_size + 1)
        if not stream.eof or stream.unused_data:
            raise ValueError
    elif method != zipfile.ZIP_STORED or len(raw) != info.file_size:
        raise ValueError
    if len(raw) != info.file_size or zlib.crc32(raw) != info.CRC:
        raise ValueError
    return bytes(raw)


def office_text(data):
    """Join text split by formatting runs, without building a tree or accepting a DTD."""
    from io import StringIO
    from xml.parsers import expat

    text = StringIO()
    depth = 0
    in_text = False

    def reject(*args):
        raise ValueError

    def start(tag, attributes):
        nonlocal depth, in_text
        in_text = tag.rpartition(":")[-1] in ("t", "v", "instrText")
        depth += 1
        if depth > 128:
            raise ValueError

    def separate(tag):
        nonlocal depth, in_text
        in_text = False
        depth -= 1
        if tag.rpartition(":")[-1] in ("p", "br", "tab", "si", "c", "row"):
            text.write("\n")

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = reject
    parser.StartElementHandler = start
    # Drop layout whitespace between runs. Keep spaces in actual text nodes.
    parser.CharacterDataHandler = lambda part: text.write(part) if in_text or part.strip() else None
    parser.EndElementHandler = separate
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, LookupError) as error:
        raise ValueError from error
    return text.getvalue()


def check_archive(data, words, budget=None):
    """Scan members in memory. All nested archives spend the same allowance."""
    import io
    import struct
    import warnings
    import zipfile

    limited = LOOK, "unchecked", 0, "could not look inside all of this archive within the scan limits"
    damaged = LOOK, "unchecked", 0, "could not look inside a damaged, encrypted or unsupported archive"
    if budget is None:
        budget = {"depth": 0, "members": ZIP_MEMBERS, "bytes": ZIP_BYTES}
    # ZipFile builds the whole directory on open. Bound that allocation even if the
    # directory's own count is wrong. Stored nested ZIPs may also contain this mark.
    if budget["depth"] >= ZIP_DEPTH or len(data) > ZIP_BYTES or data.count(b"PK\x01\x02") > 2 * ZIP_MEMBERS:
        yield limited
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)  # malformed ZIP metadata may include names
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = sorted(archive.infolist(), key=lambda item: item.header_offset)
                end = archive.start_dir
                comment = archive.comment
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, OverflowError, struct.error, UserWarning):
        yield damaged
        return

    # A ZIP reader can accept an empty or truncated directory despite leftover
    # local entries. Report the inconsistency and still scan what is readable.
    footer = len(data) - len(comment) - 22
    if (footer < 0 or data[footer:footer + 4] != b"PK\x05\x06"
            or int.from_bytes(data[footer + 10:footer + 12], "little") != len(entries)
            or (not entries and end != 0) or (entries and entries[0].header_offset != 0)):
        yield damaged
    for text in decode(comment):
        yield from check_text(text, words)
    budget["depth"] += 1
    try:
        for index, info in enumerate(entries):
            if not budget["members"]:
                yield limited
                return
            budget["members"] -= 1
            for text in decode(info.comment):
                yield from check_text(text, words)
            path = info.filename.replace("\\", "/")
            if not path or "\0" in info.orig_filename:
                yield damaged
                continue
            if info.file_size > budget["bytes"] or info.file_size > BIG:
                yield from check_name(path, words, "file name")
                yield from file_kind(path, b"")
                if info.file_size > BIG:
                    yield STOP, "big-file", 0, "archive contains a large file, not searched"
                yield limited
                continue
            # Charge even failed reads, including CRC errors.
            budget["bytes"] -= info.file_size
            boundary = entries[index + 1].header_offset if index + 1 < len(entries) else end
            try:
                raw = zip_member(data, info, min(end, boundary))
            except (ValueError, zlib.error, struct.error):
                yield from check_name(path, words, "file name")
                yield from file_kind(path, b"")
                yield damaged
                continue
            if path.endswith("/") and not raw:
                yield from check_name(path, words, "folder name")
                continue
            mode = "120000" if info.external_attr >> 28 == 10 else "100644"
            yield from check_payload(mode, path, raw, words, budget)
            if re.search(r"(^|/)(word|xl|ppt|docProps)/.*\.xml$", path, re.I):
                try:
                    text = office_text(raw)
                except ValueError:
                    yield damaged
                    continue
                yield from check_text(text, words)
    finally:
        budget["depth"] -= 1


def is_photo(data):
    return (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[4:8] == b"ftyp"
            or data[:4] == b"RIFF" and data[8:12] == b"WEBP" or data[:4] in (b"II*\0", b"MM\0*"))


def has_location(data, budget=None):
    """True when a photo carries GPS coordinates.

    JPEG, HEIC, PNG, WebP and TIFF wrap the same EXIF block in different ways, so look for the
    block itself and then read it strictly. Random bytes do not pass the checks below.
    """
    for mark, order in ((b"II*\0", "little"), (b"MM\0*", "big")):
        start = data.find(mark)
        rows = [200000]  # rows to read, so that a crafted file cannot keep us here for hours
        while start >= 0 and rows[0] > 0:
            if exif_location(data, start, order, rows):
                return True
            start = data.find(mark, start + 1)
    # Some editors store the location as XMP text instead. All zeros means it was wiped.
    for text in unpack_png_text(data, budget):
        for match in re.finditer(rb"\bGPSL(?:at|ong)itude\s{0,9}(?:=\s{0,9}[\"']|>)([^\"'<]{0,60})", text):
            if re.search(rb"[1-9]", match[1]):
                return True
    return False


def is_video(path, prefix):
    """Recognize renamed movies too. HEIF and AVIF photos also start with ftyp."""
    if path.lower().endswith((".mp4", ".mov", ".m4v", ".qt", ".3gp", ".3g2")):
        return True
    if prefix[4:8] in (b"moov", b"mdat"):
        return prefix[:1] == b"\0"
    brand = prefix[16:20] if prefix[:4] == b"\0\0\0\1" else prefix[8:12]
    return prefix[4:8] == b"ftyp" and brand in (
        b"qt  ", b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42",
        b"avc1", b"M4V ", b"3gp4", b"3gp5", b"3gp6", b"MSNV", b"dash")


def video_tag(key, data, words, form=1):
    """Only inspect metadata values. Movie frames can contain any sequence of bytes."""
    key = key.lower().removeprefix(b"com.apple.quicktime.")
    location = False
    if key == b"loci":
        # 3GPP name, role, then longitude, latitude and altitude in fixed point.
        name, sep, rest = data[6:].partition(b"\0")
        if not sep or len(rest) < 13:
            raise ValueError
        location = any(rest[1:9])
        # A place name and optional notes can remain after the coordinates are removed.
        data = name + b"\n" + rest[13:].partition(b"\0")[2]
    if form == 2 or data.startswith((b"\xfe\xff", b"\xff\xfe")):
        text = data.decode("utf-16" if data.startswith((b"\xfe\xff", b"\xff\xfe")) else "utf-16-be")
    else:
        text = data.decode("utf-8", "replace")
    text = text.strip("\0 \r\n\t")
    if key in (b"\xa9xyz", b"location.iso6709", b"location"):
        # ISO 6709 has two signed coordinates and an optional altitude. Ignore wiped pairs.
        pair = re.search(r"[+-]\d{1,6}(?:\.\d+)?[+-]\d{1,7}(?:\.\d+)?", text)
        if pair:
            location = re.search("[1-9]", pair.group())
        elif text:
            key = b"location.name"
    if key in (b"xmp_", b"xml "):
        location = has_location(data)
    if location:
        yield STOP, "video-location", 0, "video contains a GPS location"
    if not text:
        return
    if key in (b"\xa9art", b"\xa9aut", b"\xa9cmt", b"\xa9des", b"\xa9nam", b"\xa9cpy", b"\xa9wrt",
               b"\xa9mak", b"\xa9mod", b"\xa9dir", b"\xa9ope", b"\xa9hst", b"\xa9src", b"\xa9inf",
               b"aart", b"auth", b"perf", b"cprt", b"desc", b"titl", b"name", b"apid",
               b"artist", b"author", b"creator", b"owner", b"copyright", b"comment", b"description",
               b"title", b"displayname", b"make", b"model", b"serialnumber", b"location.name", b"loci",
               b"director", b"producer", b"publisher", b"keywords", b"information"):
        yield LOOK, "video-metadata", 0, "video tags may identify a person, place or device"
    for level, rule, _, reason in check_text(text, words):
        yield level, rule, 0, "video tag: " + reason


def check_video(stream, size, words):
    """Walk QuickTime and MP4 boxes in one pass, even when moov follows a large mdat."""
    at, boxes_left, bytes_left = 0, 50000, 2 * 1024 * 1024

    def read(count, discard=False):
        nonlocal at
        data = bytearray()
        while count:
            chunk = stream.read(min(65536, count))
            if not chunk:
                raise ValueError
            at += len(chunk)
            count -= len(chunk)
            if not discard:
                data.extend(chunk)
        return bytes(data)

    def value(end):
        nonlocal bytes_left
        bytes_left -= end - at
        if bytes_left < 0:
            raise ValueError
        return read(end - at)

    def boxes(end, meta=False):
        nonlocal boxes_left
        # MP4 meta starts with version and flags. QuickTime starts with the first child size.
        if meta and end - at < 4:
            raise ValueError
        first = read(4) if meta else b""
        if first == b"\0" * 4:
            first = b""
        while first or at < end:
            start = at - len(first)
            boxes_left -= 1
            if boxes_left < 0 or end - start < 8:
                raise ValueError
            length = int.from_bytes(first or read(4), "big")
            first = b""
            kind = read(4)
            if length == 1:
                if end - at < 8:
                    raise ValueError
                length = int.from_bytes(read(8), "big")
            elif length == 0:
                length = end - start
            stop = start + length
            if not at <= stop <= end:
                raise ValueError
            yield kind, stop
            if at < stop:
                read(stop - at, discard=True)

    found_movie = False

    def walk(end, depth=0, meta=False):
        nonlocal found_movie
        if depth > 12:
            raise ValueError
        keys = []
        for kind, stop in boxes(end, meta):
            if kind == b"moov":
                found_movie = True
            if kind in (b"moov", b"trak", b"udta", b"meta", b"mdia"):
                yield from walk(stop, depth + 1, kind == b"meta")
            elif kind == b"keys":
                if stop - at < 8:
                    raise ValueError
                count = int.from_bytes(read(8)[4:], "big")
                if count > 4096:
                    raise ValueError
                for _, key_end in boxes(stop):
                    if len(keys) >= count or not 0 < key_end - at <= 4096:
                        raise ValueError
                    keys.append(value(key_end))
                if len(keys) != count:
                    raise ValueError
            elif kind == b"ilst":
                # iTunes uses four-letter names. QuickTime uses one-based indices into keys.
                for key, item_end in boxes(stop):
                    if key[:1] == b"\0":
                        index = int.from_bytes(key, "big")
                        if not 1 <= index <= len(keys):
                            raise ValueError
                        key = keys[index - 1]
                    for tag, tag_end in boxes(item_end):
                        if tag == b"data":
                            if tag_end - at < 8:
                                raise ValueError
                            form = int.from_bytes(read(8)[:4], "big")
                            if form in (0, 1, 2) and key != b"covr":
                                yield from video_tag(key, value(tag_end), words, form)
            elif kind.startswith(b"\xa9") or kind in (b"name", b"loci", b"XMP_", b"xml ", b"auth",
                                                     b"perf", b"cprt", b"desc", b"titl"):
                data = value(stop)
                # Older QuickTime strings have a two-byte length and a language code.
                if kind.startswith(b"\xa9") and len(data) >= 4 and int.from_bytes(data[:2], "big") == len(data) - 4:
                    data = data[4:]
                elif kind in (b"auth", b"perf", b"cprt", b"desc", b"titl") and data.startswith(bytes(4)):
                    data = data[6:]
                yield from video_tag(kind, data, words)
            elif kind == b"uuid":
                if stop - at < 16:
                    raise ValueError
                if read(16) == bytes.fromhex("be7acfcb97a942e89c71999491e3afac"):
                    yield from video_tag(b"XMP_", value(stop), words)
            elif kind == b"cmov":
                raise ValueError  # compressed movie header

    try:
        if size < 8:
            raise ValueError
        seen = set()
        for finding in walk(size):
            if finding not in seen:
                seen.add(finding)
                yield finding
        if not found_movie:
            raise ValueError
    except ValueError:
        yield LOOK, "unchecked", 0, "could not check all video tags, malformed or too complex"


def unpack_png_text(data, budget=None):
    """Scan one compressed chunk at a time, even in a ZIP full of pictures."""
    yield data
    at = 8
    while data[:4] == b"\x89PNG" and at + 8 <= len(data):
        size, kind = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8]
        if kind in (b"iTXt", b"zTXt"):
            _, _, rest = data[at + 8:at + 8 + size].partition(b"\0")
            if kind == b"iTXt":
                packed, rest = rest[:1] == b"\1", rest[2:].split(b"\0", 2)[-1]
            else:
                packed, rest = True, rest[1:]
            if packed:
                try:
                    limit = min(1 << 20, budget["bytes"]) if budget is not None else 1 << 20
                    if not limit:
                        budget["partial"] = True
                        return
                    decoder = zlib.decompressobj()
                    text = decoder.decompress(rest, limit)
                    if budget is not None:
                        budget["bytes"] -= len(text)
                        if not decoder.eof:
                            budget["partial"] = True
                    if b"GPSL" in text:
                        yield text
                except zlib.error:
                    if budget is not None:
                        budget["bytes"] -= limit
                        budget["partial"] = True
        at += 12 + size


def exif_location(data, start, order, budget):
    def number(at, size):
        return int.from_bytes(data[at:at + size], order)

    def entries(offset):
        at = start + offset
        count = number(at, 2)
        if offset < 8 or count > 256 or at + 2 + 12 * count > len(data):
            return
        budget[0] -= count
        for row in range(at + 2, at + 2 + 12 * count, 12):
            yield number(row, 2), number(row + 2, 2), number(row + 4, 4), number(row + 8, 4)

    pointer = [value for tag, kind, count, value in entries(number(start + 4, 4))
               if tag == 0x8825 and kind in (4, 13) and count == 1]
    for tag, kind, count, value in entries(pointer[0]) if pointer else ():
        # Latitude or longitude: three fractions. All zeros on top means it was wiped.
        if tag in (2, 4) and kind in (5, 10) and count == 3:
            if any(number(start + value + 8 * n, 4) for n in range(3)):
                return True
    return False


PDF_LIMIT = 4 * 1024 * 1024  # total decoded stream bytes, including uncompressed streams
PDF_TOKEN = re.compile(rb"%[^\r\n]*|<<|>>|[<(\[\]]|/?[^\s\x00()<>\[\]/%]+")
PDF_ESCAPE = re.compile(rb"\\([0-7]{1,3}|\r\n|.)|[()]", re.S)
PDF_INFO = {b"/Author", b"/Title", b"/Subject", b"/Keywords", b"/Creator", b"/Producer"}


def pdf_string(data, start):
    """Read a hex or balanced literal string. Return its bytes and the next offset."""
    limit = min(len(data), start + 256 * 1024)
    if data[start] == ord("<"):
        end = data.index(b">", start, limit)
        digits = b"".join(data[start + 1:end].split())
        raw = bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode("ascii"))
    else:
        raw, depth, pos = bytearray(), 1, start + 1
        escapes = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f",
                   b"\r": b"", b"\n": b"", b"\r\n": b""}
        for match in PDF_ESCAPE.finditer(data, pos, limit):
            raw.extend(data[pos:match.start()])
            pos = match.end()
            value = match[1]
            if value is None:
                depth += 1 if match[0] == b"(" else -1
                if not depth:
                    end = match.start()
                    break
                raw.extend(match[0])
            elif value[:1] in b"01234567":
                raw.append(int(value, 8) & 255)
            else:
                raw.extend(escapes.get(value, value))
        else:
            raise ValueError
        raw = bytes(raw)
    return raw, end + 1


def pdf_stream(buf, pos, attrs, remaining):
    """Return decoded bytes (None for unsupported streams) and the offset after endstream."""
    eol = re.match(rb"[ \t]*(?:\r\n?|\n)", buf[pos:pos + 64])
    if not eol:
        raise ValueError
    pos += eol.end()
    # A literal string can itself contain "endstream". Prefer a direct length.
    length = re.search(rb"/Length\s+(\d{1,9})\b(?!\s+\d+\s+R\b)", attrs)
    if length:
        end = pos + int(length[1])
        marker = re.match(rb"(?:\r\n?|\n)?endstream\b", buf[end:end + 12])
        if not marker:
            raise ValueError
        after = end + marker.end()
    else:
        end = buf.index(b"endstream", pos)
        after = end + len(b"endstream")
    body = buf[pos:end]
    if re.search(rb"/Subtype\s*/Image\b", attrs):
        return None, after
    if re.search(rb"/Filter\b", attrs):
        if not re.search(rb"/Filter\s*(?:/FlateDecode\b|\[\s*/FlateDecode\s*\])", attrs):
            return None, after
        # Stop the whole scan on a failed or over-budget inflate. Even failed
        # attempts can cost the entire budget and a zero max_length is unlimited.
        inflater = zlib.decompressobj()
        body = inflater.decompress(body, remaining + 1)
        if not inflater.eof or inflater.unused_data.strip():
            raise ValueError
    if len(body) > remaining:
        raise ValueError
    return body, after


def check_pdf(data, words, budget=None):
    """Read common PDF strings without rendering pages or following object references."""
    unchecked = LOOK, "unchecked", 0, "PDF not checked in full, open it and check"
    if len(data) > BIG or not data.startswith(b"%PDF-"):
        yield unchecked
        return
    texts = []
    readable = author = False
    partial = not data.rstrip().endswith(b"%%EOF")
    remaining, tokens, streams = PDF_LIMIT, 150000, 1024
    if budget is not None:
        remaining = min(remaining, budget["bytes"])

    def read(buf, inside=False):
        nonlocal readable, author, partial, remaining, tokens, streams
        pos = header = 0
        previous, parts, runs = b"", [], []
        while True:
            match = PDF_TOKEN.search(buf, pos)
            if not match:
                if len(runs) > 1:
                    texts.append("".join(runs))
                return
            tokens -= 1
            if tokens < 0:
                raise ValueError
            token, pos = match[0], match.end()
            if token.startswith(b"%"):
                continue
            if token.startswith(b"/") and b"#" in token:
                token = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), token)
            if token in (b"BT", b"ET", b"Td", b"TD", b"T*", b"Tm", b"'", b'"'):
                # Keep the individual strings too, so joining doesn't erase boundaries.
                if len(runs) > 1:
                    texts.append("".join(runs))
                runs.clear()
            if token == b"/Encrypt":
                partial = True
                return
            if token == b"obj":
                header = pos
            elif token == b"stream" and not inside:
                streams -= 1
                if streams < 0:
                    raise ValueError
                attrs = buf[header:match.start()]
                try:
                    body, pos = pdf_stream(buf, pos, attrs, remaining)
                except (ValueError, zlib.error):
                    # A damaged compressed stream may already have inflated to the cap.
                    if budget is not None:
                        budget["bytes"] -= remaining
                    raise
                header = pos
                if body is None:
                    partial = True
                    continue
                remaining -= len(body)
                if budget is not None:
                    budget["bytes"] -= len(body)
                try:
                    if re.search(rb"/Type\s*/Metadata\b", attrs):
                        texts.append(body.decode("utf-8"))
                    else:
                        read(body, True)
                except ValueError:
                    partial = True
            elif token in (b"(", b"<"):
                raw, pos = pdf_string(buf, match.start())
                if not inside and previous not in PDF_INFO:
                    previous = token
                    continue  # binary strings, e.g. trailer IDs
                versions = decode(raw)
                value = versions[-1] if versions else ""
                if not versions or "\ufffd" in value or re.search(r"[\x00-\x08\x0e-\x1f]", value):
                    partial = True
                if previous in PDF_INFO:
                    texts.append(value)
                    if previous == b"/Author" and (value.strip() or not versions):
                        author = True
                else:
                    parts.append(value)
            elif token in (b"Tj", b"TJ", b"'", b'"') and inside:
                # TJ arrays can split even a single word at kerning adjustments.
                text = "".join(parts)
                runs.append(text)
                if text.strip():
                    texts.append(text)
                    readable = True
                parts.clear()
            elif token == b"[" or token == b"ET":
                parts.clear()
            elif previous in PDF_INFO and token != b"null":
                partial = True  # indirect metadata
            previous = token

    try:
        read(data)
    except (ValueError, zlib.error):
        partial = True
    if author:
        yield LOOK, "pdf-author", 0, "PDF contains an author name"
    for level, rule, _, reason in check_text("\n".join(texts), words):
        yield level, rule, 0, reason
    if partial or not readable:
        yield unchecked


class Words:
    """Your own private words, found in most of the ways they are written."""

    def __init__(self, words):
        # "Project Falcon" also finds project-falcon, project_falcon, ProjectFalcon and a line break between.
        self.patterns = [re.compile(r"[\s_.-]{0,20}".join(re.escape(part) for part in re.split(r"[\s_.-]+", word)
                                                          if part), re.I)
                         for word in sorted(words, key=len, reverse=True)]

    def find(self, text):
        """Yield (start, end). Not inside a longer word, but AcmeCorp, acme_2 and Acme2 all count."""
        def letter(at):  # Japanese and similar scripts have no spaces, so only cased letters join up
            return 0 <= at < len(text) and text[at].lower() != text[at].upper()

        for pattern in self.patterns:
            for match in pattern.finditer(text):
                a, b = match.span()
                before = not letter(a - 1) or not letter(a) or text[a - 1].islower() and text[a].isupper()
                after = (not letter(b) or not letter(b - 1) or text[b - 1].islower() and text[b].isupper()
                         or text[b].isupper() and letter(b + 1) and text[b + 1].islower())
                if before and after:
                    yield a, b


def plain(text):
    """One spelling for accented letters, which can be stored in two ways."""
    return unicodedata.normalize("NFC", text)


def read_list(path):
    try:
        return path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise Problem(str(path) + " is not saved as UTF-8 text")


def load_words():
    """Kept outside the files git tracks."""
    home = Path(os.path.expanduser("~")) / ".config"
    places = [home / "pushpeek" / "words",
              Path(os.environ.get("XDG_CONFIG_HOME") or home) / "pushpeek" / "words",
              Path(text_of(git("rev-parse", "--git-common-dir")).rstrip("\n")) / "pushpeek-words"]
    words = set()
    for place in places:
        if place.is_file():
            for line in read_list(place):
                line = plain(line.strip())
                if re.search(r"\w", line) and not line.startswith("# "):
                    words.add(line)
    return Words(words) if words else None


def is_allowed(allowed, rule, path):
    return any(rule == r and fnmatch.fnmatchcase(path, p) for r, p in allowed)


def load_allowed(top):
    """Lines of `rule  path-pattern` in .pushpeek-allow at the top of the repository."""
    allowed = []
    path = Path(top or ".") / ".pushpeek-allow"
    if not top or not path.is_file():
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
        return match.string.count("\n", 0, match.start()) + 1

    for label, hint, pattern, is_fake in SECRETS:
        if hint in text:
            for match in pattern.finditer(text):
                if not (is_fake and is_fake(match)):
                    yield STOP, "secret", line(match), "looks like a real " + label
                    break
    spelled = plain(text) if words else ""
    for start, _ in words.find(spelled) if words else ():
        yield STOP, "private-word", spelled.count("\n", 0, start) + 1, "contains one of your private words"
        break
    for rule, label, hint, pattern, is_fake in (
            ("email", "email address", "@", EMAIL, fake_email),
            ("phone", "phone number", "", PHONE, fake_phone),
            ("home-path", "home folder path with a user name", "", HOME, lambda m: m.group(1).lower() in FAKE_HOME)):
        if hint in text:
            hits = (m for m in pattern.finditer(text) if not is_fake(m))
            first = next(hits, None)
            if first:
                count = 1 + sum(1 for _ in hits)
                more = " (%d in this file)" % count if count > 1 else ""
                yield LOOK, rule, line(first), label + more


def decode(data):
    """The ways to read a file as text. Empty for a binary file."""
    for mark, encoding in ((b"\xff\xfe\0\0", "utf-32"), (b"\0\0\xfe\xff", "utf-32"),
                           (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(mark):
            return [data.decode(encoding, "replace")]
    start = data[:8000]
    if b"\0" in start:
        # Western text in UTF-16 or UTF-32 has its zero bytes in a regular pattern.
        lanes = [start[n::4].count(0) * 4 / len(start) for n in range(4)]
        for encoding, want in (("utf-16-le", (0, 1, 0, 1)), ("utf-16-be", (1, 0, 1, 0)),
                               ("utf-32-le", (0, 1, 1, 1)), ("utf-32-be", (1, 1, 1, 0))):
            if all(lane > 0.7 if zero else lane < 0.1 for lane, zero in zip(lanes, want)):
                return [data.decode(encoding, "replace")]
        return []
    try:
        return [data.decode("utf-8")]
    except UnicodeDecodeError:
        # Either an older encoding, or UTF-8 with a damaged spot. Try both.
        return [data.decode("utf-8", "replace"), data.decode("latin-1")]


def is_harmless(path, data):
    """Some files share an ending with private ones."""
    if re.search(r"\.key$", path, re.I) and data[:2] == b"PK":
        return True  # a Keynote presentation, which is reported as a document
    if re.search(r"\.msg$", path, re.I) and data[:4] != b"\xd0\xcf\x11\xe0":
        return True  # not an Outlook message; robotics projects use this ending for plain text
    return (re.search(r"\.(pem|key)$", path, re.I) is not None and b"PRIVATE KEY" not in data
            and re.search(rb"-----BEGIN (?:TRUSTED )?(?:CERTIFICATE|PUBLIC KEY|RSA PUBLIC KEY)", data) is not None)


def check_name(name, words, what):
    for level, rule, _, reason in check_text(name, words):
        if rule != "home-path":
            yield level, rule, 0, what + " " + re.sub("^looks", "has what looks",
                                                      re.sub("^(email|phone)", r"contains: \1", reason))


def check_file(mode, blob, path, blobs, words, big_ok):
    yield from check_name(path, words, "file name")
    size = blobs.size(blob)
    over = size > BIG and not big_ok
    if over:
        if PRIVATE_FILE.search(path) and not SAFE_FILE.search(path):
            yield STOP, "private-file", 0, "this kind of file usually holds keys or personal data"
        movie = mode != "120000" and is_video(path, b"")
        scope = "only video metadata checked" if movie else "not searched"
        yield STOP, "big-file", 0, "%d MB, %s; big files stay in history forever" % (size // 1048576, scope)
        if not movie:
            if is_archive(path, b""):
                yield LOOK, "unchecked", 0, "could not look inside this large archive"
            elif path.lower().endswith(".pdf"):
                yield LOOK, "unchecked", 0, "large PDF not checked"
            return

    pipe, actual = blobs.ask("--batch", blob)
    stream = BlobStream(pipe.stdout, actual)
    try:
        prefix = stream.prefix
        movie = mode != "120000" and is_video(path, prefix)
        # A name alone must not hide a renamed text file, photo or archive.
        if movie and not over and prefix[4:8] != b"ftyp":
            movie = not (is_archive(path, prefix) or prefix.startswith(b"%PDF-") or is_photo(prefix)
                         or decode(prefix))
        if movie:
            if not over:
                yield from file_kind(path, prefix)
            if is_photo(prefix):
                stream.photo = bytearray()
            yield from check_video(stream, actual, words)
        else:
            yield from check_payload(mode, path, stream.read(actual), words, None, big_ok, named=True)
    finally:
        stream.finish()
    if stream.location:
        yield STOP, "photo-location", 0, "video contains photo GPS metadata"


def check_payload(mode, path, data, words, budget=None, big_ok=False, named=False):
    """Use the same checks for a Git file and for each archive member."""
    if not named:
        yield from check_name(path, words, "file name")
    yield from file_kind(path, data, mode)
    if len(data) > BIG and not big_ok:
        yield STOP, "big-file", 0, "large archive member, not searched"
        yield LOOK, "unchecked", 0, "could not look inside this large archive member"
        return
    if mode == "120000":
        target = text_of(data)
        goes = posixpath.normpath(posixpath.join(posixpath.dirname(path), target.replace("\\", "/")))
        if goes.startswith(("/", "../")) or goes == ".." or re.match(r"[A-Za-z]:", target):
            yield LOOK, "outside-link", 0, "link to a place outside this repository"
        yield from check_text(target, words)
        return
    if is_archive(path, data):
        yield from check_archive(data, words, budget)
    if path.lower().endswith(".pdf") or data[:1024].lstrip().startswith(b"%PDF-"):
        yield from check_pdf(data, words, budget)
    if is_video(path, data):
        yield from check_video(io.BytesIO(data), len(data), words)
    if is_photo(data) and has_location(data, budget):
        yield STOP, "photo-location", 0, "photo contains the GPS location where it was taken"
    if budget is not None and budget.pop("partial", False):
        yield LOOK, "unchecked", 0, "could not look inside all photo metadata in this archive"
    for text in decode(data):
        yield from check_text(text, words)


def file_kind(path, data, mode="100644"):
    if mode == "120000":
        return
    private = PRIVATE_FILE.search(path) and not SAFE_FILE.search(path)
    if private and not is_harmless(path, data):
        yield STOP, "private-file", 0, "this kind of file usually holds keys or personal data"
    elif data[:1] == b"\x30" and (b"\x02\x01\x00" in data[2:7] or b"\x02\x01\x01\x04" in data[2:8]) and re.search(r"\.(der|key)$", path, re.I):
        yield STOP, "secret", 0, "looks like a real private key"
    if DATA_FILE.search(path) or private and data[:2] == b"PK":
        yield LOOK, "data-file", 0, "document or data export, open it and check"


# ---- Putting it together --------------------------------------------------

def mask(email):
    name, at, host = email.partition("@")
    return email if not at else name[:1] + "***@" + host


def show(text, words):
    """Make a name safe to print: no private values and no terminal control codes."""
    text = plain(text)
    for _, hint, pattern, _ in SECRETS:
        text = pattern.sub("***", text) if hint in text else text
    text = EMAIL.sub(lambda m: mask(m.group()), text)
    text = PHONE.sub(lambda m: m.group() if fake_phone(m) else "***", text)
    text = HOME.sub(lambda m: m.group() if m[1].lower() in FAKE_HOME else m.group()[:-len(m[1])] + "***", text)
    for _ in range(len(text) if words else 0):
        spot = next(words.find(text), None)
        if not spot:
            break
        text = text[:spot[0]] + "***" + text[spot[1]:]
    return "".join(c if c.isprintable() else c.encode("unicode_escape", "surrogatepass").decode() for c in text)


def hide(remote, words):
    """A remote can be an address with a password in it."""
    return show(re.sub(r"//[^/]*@", "//***@", remote), words)


def tree_files(tree):
    for row in git("ls-tree", "-r", "-z", tree).split(b"\0"):
        meta, tab, path = row.partition(b"\t")
        if tab:
            mode, _, blob = meta.decode().split()
            yield mode, blob, text_of(path)


class Check:
    def __init__(self, words, allowed):
        self.words, self.allowed = words, allowed
        self.count, self.paths, self.people, self.findings = 0, set(), set(), {}
        self.seen, self.now, self.blobs = set(), set(), Blobs()

    def add(self, level, rule, path, where, reason, commit="", gone=False):
        if not is_allowed(self.allowed, rule, path):
            # Newest first, so the first hit for a file and reason is the most recent one.
            self.findings.setdefault((level, rule, path, reason.split(" (")[0]), (where, reason, commit, gone))

    def note(self, blob, place):
        """Read a whole commit or tag, not only its message."""
        people, text = open_note(self.blobs.read(blob))
        for name, email in people:
            self.people.add((name, email))
            for level, rule, line, reason in check_text(name + "\n" + email, self.words):
                if level == STOP:
                    self.add(level, rule, "(commit author)", 0, "name or email " + reason, blob)
        unsigned = without_random_letters(text)
        for level, rule, line, reason in [*check_text(text, None), *check_text(unsigned, self.words)]:
            if level == STOP:
                self.add(level, rule, place, 0, reason, blob)
        # Sign-off and co-author lines are listed as people instead.
        for level, rule, line, reason in check_text(TRAILER.sub("", unsigned), None):
            if level == LOOK:
                self.add(level, rule, place, 0, reason, blob)

    def file(self, mode, blob, path, commit, gone=False):
        if mode in ("000000", "160000"):
            return
        self.paths.add(path)
        if (blob, path) in self.seen:
            return
        self.seen.add((blob, path))
        for level, rule, line, reason in check_file(mode, blob, path, self.blobs, self.words,
                                                    is_allowed(self.allowed, "big-file", path)):
            self.add(level, rule, path, line, reason, commit, gone)

    def everything(self, tips, known):
        """tips are (id, ref name). Returns the commits to read, as git log arguments."""
        commits_to_read, kinds = [], here({tip for tip, _ in tips})
        for tip, name in tips:
            for level, rule, _, reason in check_name(re.sub("^refs/(heads|tags|remotes)/", "", name), self.words,
                                                     "branch or tag name"):
                self.add(level, rule, "(branch or tag name)", 0, reason)
            kind = kinds.get(tip)
            while kind == "tag" and tip not in known:
                # A tag can point at another tag, so follow the chain.
                self.note(tip, "(tag message)")
                tip = re.match(rb"object ([0-9a-f]+)", self.blobs.read(tip)).group(1).decode()
                kind = here([tip]).get(tip)
            if tip in known:
                continue
            if kind == "commit":
                commits_to_read.append(tip)
                self.now.update((blob, path) for _, blob, path in tree_files(tip))
            elif kind == "tree":
                for mode, blob, path in tree_files(tip):
                    self.file(mode, blob, path, tip)
            elif kind == "blob":
                self.file("100644", tip, "(file behind a tag)", tip)
            else:
                raise Problem("git could not find " + tip[:10])
        revs = commits_to_read and commits_to_read + ["^" + i for i, kind in here(known).items()
                                                      if kind in ("commit", "tag")]
        for commit, files in commits(revs) if revs else ():
            self.count += 1
            self.note(commit, "(commit message)")
            for mode, blob, path in files:
                self.file(mode, blob, path, commit, (blob, path) not in self.now)
        return revs


def gitleaks(revs):
    """Optional second opinion that knows many more key formats."""
    if not revs:
        return False
    # Edge commits describe the same range in far fewer words.
    rows = git("rev-list", "--boundary", "--stdin", feed="".join(r + "\n" for r in revs).encode()).decode().split()
    limits = [r for r in revs if r[0] != "^"] + ["^" + r[1:] for r in rows if r[0] == "-"]
    done = run(["gitleaks", "git", ".", "--redact", "--no-banner", "--log-level=error", "--exit-code=9",
                "--log-opts=" + " ".join(limits)])
    if done.returncode not in (0, 9):
        raise Problem("gitleaks could not finish: " + done.stderr.decode(errors="replace").strip()[-300:])
    return done.returncode == 9


HOOK_HELP = ("If pushpeek added it, delete it and run this again. If not, and it is a shell script,\n"
             "put this line just below its first line:\n"
             "    pushpeek --hook \"$@\" || exit 1\n"
             "If other commands in that hook read the list of refs, as git lfs does, see the README.")


def install_hook(options):
    # An empty value counts too: git then looks for hooks in the project folder.
    if git("config", "--get", "core.hooksPath", ok=True):
        raise Problem("this repository already uses a hook manager (core.hooksPath is set).\n" + HOOK_HELP)
    folder = Path(text_of(git("rev-parse", "--git-path", "hooks")).rstrip("\n"))
    hook, copy = folder / "pre-push", folder / "pushpeek.py"

    def script(flags):
        return ("#!/bin/sh\n# Added by pushpeek. Delete this file to remove it.\n"
                # Run each one first: Windows has a python3 that only opens the app store.
                "for python in python3 python py; do\n"
                '  "$python" -c "" >/dev/null 2>&1 && exec "$python" "$(dirname "$0")/pushpeek.py"%s --hook "$@"\n'
                "done\n"
                'echo "pushpeek could not run: Python was not found" >&2\n'
                "exit 2\n" % "".join(" " + flag for flag in flags)).encode()

    ours = [script(f) for f in ([], ["--strict"], ["--gitleaks"], ["--strict", "--gitleaks"])]
    if hook.is_symlink() or (hook.exists() and hook.read_bytes() not in ours):
        raise Problem("a pre-push hook already exists, so nothing was changed.\n" + HOOK_HELP)
    folder.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != copy.resolve():
        shutil.copyfile(__file__, str(copy))
    hook.write_bytes(script(options))
    hook.chmod(0o755)
    print("Installed. Every push from this repository is now checked first.")
    print("To remove it, delete " + str(hook))


def report(check, extra, target, strict):
    count, files, findings = check.count, len(check.paths), check.findings
    print("pushpeek: %d commit%s and %d file%s would be sent to %s\n"
          % (count, "" if count == 1 else "s", files, "" if files == 1 else "s", target))
    rows = sorted(findings.items(), key=lambda item: (item[0][0] != STOP, item[0][2], item[1][0]))
    for (level, rule, path, _), (line, reason, commit, gone) in rows:
        place = show(path, check.words) + (":%d" % line if line else "")
        print("%s  %s\n      %s [%s]" % (level, place, reason, rule))
        if gone:
            print("      changed or deleted later, but still in history at " + commit[:10])
        elif path.startswith("(") and commit:
            print("      in " + commit[:10])
    if extra:
        print("STOP  gitleaks found more\n      run `gitleaks git --redact -v` for the details")
    shown = sorted({"%s <%s>" % (show(name, check.words), show(email, check.words)) for name, email in check.people})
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


def refs(*wanted):
    rows = git("for-each-ref", "--format=%(objectname) %(objecttype) %(refname)", *wanted).splitlines()
    return [(row.split(b" ", 2)[0].decode(), row.split(b" ", 2)[1], text_of(row.split(b" ", 2)[2])) for row in rows]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pushpeek", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", nargs="?", default=".", help="repository to check (default: here)")
    parser.add_argument("--all", action="store_true", help="check all history, not just unsent commits")
    parser.add_argument("--remote", help="compare with this remote instead of the one git would push to")
    parser.add_argument("--strict", action="store_true", help="also stop on LOOK items")
    parser.add_argument("--gitleaks", action="store_true", help="also run gitleaks, if you have it installed")
    parser.add_argument("--install-hook", action="store_true", help="check before every push in this repository")
    parser.add_argument("--hook", nargs="+", metavar="REMOTE", help=argparse.SUPPRESS)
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
        # A bare repository has no files of its own, but it can still push.
        top = text_of(git("rev-parse", "--show-toplevel", ok=True)).rstrip("\n")
        if top:
            os.chdir(top)
        else:
            git("rev-parse", "--git-dir")
        if args.install_hook:
            install_hook(["--" + name for name in ("strict", "gitleaks") if getattr(args, name)])
            return 0
        words, known, remote = load_words(), set(), None
        if args.hook:
            tips, known = hook_tips(sys.stdin.buffer)
            remote = args.hook[0]
            # If the remote does not answer, check everything rather than trust an old memory of it.
            known |= (already_there(remote, args.hook[1:2] or push_addresses(remote), {i for i, _ in tips})
                      or set()) if tips else set()
        elif args.all:
            if git("rev-parse", "--is-shallow-repository").strip() == b"true":
                raise Problem("this copy does not have the full history. Run `git fetch --unshallow` first.")
            tips = [(i, name) for i, _, name in refs() if name != "refs/stash"]
            tips += [(i, "") for i in text_of(git("rev-parse", "-q", "--verify", "HEAD", ok=True)).split()]
        else:
            branch = text_of(git("symbolic-ref", "-q", "HEAD", ok=True)).strip()
            tips = [(i, branch) for i in text_of(git("rev-parse", "-q", "--verify", "HEAD", ok=True)).split()]
            if tips and git("config", "--type=bool", "--get", "push.followTags", ok=True).strip() == b"true":
                tips += [(i, name) for i, kind, name in refs("--merged=HEAD", "refs/tags") if kind == b"tag"]
            remote = args.remote or push_remote()
            answer = already_there(remote, push_addresses(remote), {i for i, _ in tips}) if remote and tips else set()
            if answer is None:
                print("Could not reach %s, so this uses what your computer last saw there." % hide(remote, words))
                moved = git("config", "--get-all", "remote." + remote + ".pushurl", ok=True)
                answer = set() if moved else {i for i, _, _ in refs("refs/remotes/" + remote + "/")}
            known = answer
        if not tips:
            print("pushpeek: nothing to send.")
            return 0
        target = "anyone who can see this repository" if args.all else hide(remote, words) if remote else "a new remote"
        check = Check(words, load_allowed(top))
        try:
            revs = check.everything(list(dict.fromkeys(tips)), known)
        finally:
            check.blobs.close()
        if not (check.count or check.paths or check.people or check.findings):
            print("pushpeek: nothing new to send to " + target + ".")
            return 0
        return report(check, gitleaks(revs) if args.gitleaks else False, target, args.strict)
    except Problem as problem:
        print("pushpeek could not run: " + str(problem), file=sys.stderr)
        return 2
    except Exception as error:  # A crash must never look like a finding, or like a pass.
        print("pushpeek could not run: unexpected %s: %s" % (type(error).__name__, error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
