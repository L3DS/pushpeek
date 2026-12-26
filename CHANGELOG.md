# Changelog

## Unreleased

## 0.2.0 - 2026-12-26

- Check names and contents inside ZIP archives and Office documents without extracting files to disk.
- Read common PDF text, compressed streams and author details. Flag unreadable files, encrypted content and scans without readable text.
- Stream MP4 and MOV tags, including locations after large media blocks.
- Recognize international phone numbers and reduce false alarms on asset names, Git addresses, version numbers and explicit password placeholders.
- Fixed cases found in independent testing. ZIP comments, indented Office text, adjacent PDF strings, escaped author names, UTF-16 video tags and addresses in line comments are now checked. A damaged directory or a video with only a header gets a warning.
- Mask addresses in file names even when they look like assets. Fall back to readable text when a commit gives a broken encoding.
- Run `pushpeek --install-hook` again with your usual flags to update an installed hook.
- Added `./check`, which runs what CI runs, and rules for coding agents in `AGENTS.md`.

## 0.1.1 - 2026-12-25

A separate Claude agent, given only the public repository, tried to get made-up private data past the tool. This release fixes what it proved.

**If you use the 0.1.0 hook, replace it:** delete `.git/hooks/pre-push` and run `pushpeek --install-hook` again. If you added the line to your own hook, change `"$1"` to `"$@"`.

Pushes that skipped the check:

- Pushing from an expression with a space in it, or a branch name with a full-width space.
- A control character in one file name hid other files in the same commit.
- A separate push address, or a remote that had moved, made unsent commits look sent. pushpeek now asks every address it would push to.
- Tags on a file or folder, text after "Reviewed-by:", signed tag text inside merges, and other unusual parts of a commit.
- An empty `core.hooksPath` made `--install-hook` install a hook that never ran.

Found now, missed before:

- Private words in more spellings, in branch, tag and link names, and in Latin-1 text. Keys in file, branch and tag names.
- Notes in `--all`. A copy without full history is now refused instead of passed.
- More private file types, private key formats, phone number styles, home folder paths and text encodings.

Other fixes:

- Private values and control codes in names and remote addresses are hidden when printed.
- Fewer false stops: wiped photo locations, certificates, Amazon's sample key, placeholder passwords, Keynote files and `Thumbs.db`.
- Two kinds of crafted file no longer hang the check.
- `--strict` and `--gitleaks` are kept when used with `--install-hook`.
- The hook keeps working after the project folder moves, and in bare repositories.

New:

- Finds GPS locations in HEIC, PNG, WebP and TIFF photos, not only JPEG, and in XMP text.
- Does not stop on a photo whose location was wiped to zeros.
- Works on Windows. The hook now skips the Windows `python3` shortcut that only opens the app store.

## 0.1.0 - 2026-12-25

First version.

- Checks the exact commits a push would send, including files deleted later.
- Stops on private files, common keys, photos with a GPS location, your own private words and files over 5 MB.
- Points out documents, email addresses, phone numbers, home folder paths and outside links.
- Lists the names and emails that commits would publish.
- Can run before every push with `--install-hook`.
