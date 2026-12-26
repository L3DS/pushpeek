# pushpeek

Read `README.md` and `CONTRIBUTING.md` first. The ground rules in `CONTRIBUTING.md` apply to agents too.

- This repository is public. Never put a real name, address, key, home folder path or private word in a file, commit message or test. Use made-up data.
- Work on a branch named `type/short-topic`, one change per commit. Run `./check` before you push.
- Add a line under Unreleased in `CHANGELOG.md` for a change someone would notice.
- To undo a change, `git revert <commit>` on a branch, then `./check`. Never force-push. A release that is already out is fixed with a new one.
