# Changelog

## Unreleased

- Works on Windows. The hook now skips the Windows `python3` shortcut that only opens the app store.

## 0.1.0 - 2026-12-25

First version.

- Checks the exact commits a push would send, including files deleted later.
- Stops on private files, common keys, photos with a GPS location, your own private words and files over 5 MB.
- Points out documents, email addresses, phone numbers, home folder paths and outside links.
- Lists the names and emails that commits would publish.
- Can run before every push with `--install-hook`.
