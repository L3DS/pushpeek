# pushpeek

**See what your next `git push` would make public, and stop it if it is private.**

![pushpeek stopping a push that contains a deleted .env file, a photo with a location and a key](docs/demo.svg)

You are about to push, or to turn a private repository public. Is there a `.env` in there from three weeks ago? A customer list? A photo that says where you live?

pushpeek reads the exact commits that would be sent, including files you added and later deleted, and tells you in plain words. It is one Python file with no dependencies. Nothing is uploaded. When it finds a key, phone number or email address, it says where and hides the value.

## Who it is for

- Anyone publishing a project for the first time, especially one that started out private.
- People who let AI coding agents commit for them and want a last check before it leaves the computer.
- Freelancers and small teams with client names and exports close to their code.

## Try it

You need Git and Python 3.9 or later.

```sh
git clone https://github.com/L3DS/pushpeek.git
python3 pushpeek/demo.py
```

The demo builds a throwaway repository full of made-up leaks and checks it. You should see the result in the picture above.

On Windows, type `python` instead of `python3`.

Now run it on your own project:

```sh
cd my-project
python3 /path/to/pushpeek/pushpeek.py
```

To get a `pushpeek` command you can use anywhere, install it with [pipx](https://pipx.pypa.io) or [uv](https://docs.astral.sh/uv/):

```sh
pipx install git+https://github.com/L3DS/pushpeek.git
uv tool install git+https://github.com/L3DS/pushpeek.git
```

## Use it

| Command | What it does |
| --- | --- |
| `pushpeek` | Checks the commits your next push of this branch would send |
| `pushpeek --all` | Checks every commit, branch, tag and note in this copy. **Run this before making a repository public** |
| `pushpeek --install-hook` | Checks automatically before every push in this repository |
| `pushpeek --strict` | Also stops on the "look" items |
| `pushpeek --remote NAME` | Compares with a different remote |
| `pushpeek --gitleaks` | Also runs [gitleaks](https://github.com/gitleaks/gitleaks), if you have it, for many more key formats |

The exit code is 0 when nothing needs stopping, 1 for a stop, and 2 if the check could not run.

`--install-hook` copies pushpeek into `.git/hooks`. Add `--strict` or `--gitleaks` to the same command if you want the hook to use them. It will not replace a hook you already have (see [below](#you-already-have-a-pre-push-hook)). To remove it, delete `.git/hooks/pre-push`. To skip it once, use `git push --no-verify`.

## What it checks

| | Finds | Rule name |
| --- | --- | --- |
| **STOP** | Files that usually hold private things, by name: `.env` files, private keys, keychains, databases, mailboxes, contact cards | `private-file` |
| **STOP** | Private keys, common API keys and tokens, and passwords inside links | `secret` |
| **STOP** | Photos that contain a GPS location: JPEG, HEIC, PNG, WebP and TIFF | `photo-location` |
| **STOP** | GPS locations in MP4 and MOV tags | `video-location` |
| **STOP** | Your own private words, such as a client name | `private-word` |
| **STOP** | Files over 5 MB | `big-file` |
| **LOOK** | Spreadsheets, documents, PDFs, SQL exports | `data-file` |
| **LOOK** | Email addresses, North American and international phone numbers | `email`, `phone` |
| **LOOK** | PDF author names and personal video tags | `pdf-author`, `video-metadata` |
| **LOOK** | Archives, PDFs or video tags it could not fully read | `unchecked` |
| **LOOK** | Paths that contain your user name, such as a home folder | `home-path` |
| **LOOK** | Links to files outside the repository | `outside-link` |

It searches commit and tag messages, file names, and branch and tag names too. It also lists the names and emails attached to the commits, with the emails partly hidden, because Git publishes those as well.

### Inside files

- **ZIP and Office** — pushpeek checks the names and contents of files inside archives, including documents, slides, sheets and embedded pictures. It reads common Office XML text across formatting changes. It never writes the contents to disk. The report points to the outer file so that a private member name stays hidden. Allow rules also use that outer path.
- **PDF** — it checks common text strings in plain and Flate-compressed streams and document details such as the author. An author name gets a LOOK even when it matches no other rule.
- **MP4 and MOV** — it reads video tags in chunks, including tags after the footage. A location gets a STOP. Tags that might identify someone or their device get a LOOK. Videos over 5 MiB still get a big-file STOP even when their tags are checked.

A LOOK marked `unchecked` means pushpeek could not finish reading the file. Open it yourself before you push. Use `--strict` to stop on these warnings and other LOOK items.

### Add your own private words

Put one word or phrase per line in `~/.config/pushpeek/words` to use it everywhere, or in `.git/pushpeek-words` for one repository. Git never pushes either file. Capital letters do not matter, and `Project Falcon` also finds `project-falcon` and `ProjectFalcon`. A line that starts with `#` and a space is a comment.

```text
Project Falcon
Blue Kettle Bakery
```

### Allow something on purpose

Add a `.pushpeek-allow` file at the top of the repository. Each line is a rule name and a path. `*` matches anything, including folders.

```text
private-file  tests/certs/*.pem
email         AUTHORS.md
```

This file is public, so do not put private words in it.

## It said STOP. Now what?

**If a real key was found, replace that key first** if it has ever left your computer.

Deleting the file in a new commit is not enough, because the old commit is still sent.

- **In your latest commit only:** fix the file as shown below, then run `git commit --amend`.
- **A few commits back, on a branch you have pushed before:** run `git reset --soft "$(git merge-base HEAD @{upstream})"`. This folds your unsent commits into one set of changes, still staged. Fix the file, then commit.
- **Already pushed, or deep in history:** use [git-filter-repo](https://github.com/newren/git-filter-repo), or start a new repository with a fresh first commit.
- **Your email is showing:** GitHub gives you a [private address](https://docs.github.com/en/account-and-profile/how-tos/email-preferences/setting-your-commit-email-address) to use for commits. Set it, then run `git commit --amend --reset-author` to update your latest commit. Older commits keep the old address unless you rewrite them.

To fix a file:

- If it should not be there at all, run `git rm --cached FILE` and add its name to `.gitignore`.
- If it only needs a line removed, edit it and run `git add FILE`. Without that, the old version is still what gets committed.

Then run `pushpeek` again before you push.

## You already have a pre-push hook

Install the `pushpeek` command. If your hook is a shell script, put this line just below its first line:

```sh
pushpeek --hook "$@" || exit 1
```

Git gives the hook a list of what is being pushed, and it can only be read once. If another command needs it too, as `git lfs pre-push` does, save it first:

```sh
refs=$(cat)
printf '%s\n' "$refs" | pushpeek --hook "$@" || exit 1
printf '%s\n' "$refs" | git lfs pre-push "$@"
```

## Limits

- A clean result is not proof. It finds common patterns, not every secret. An unusual password in a normal file will get past it, and so will AWS secret keys, older OpenAI keys and Slack webhook links.
- Passwords in links are missed if they are under three characters, contain a `/`, or look like a placeholder such as `password` or `changeme`.
- North American numbers need punctuation or a `+1`. For other countries, pushpeek looks for a leading `+` and 9 to 15 digits. Local numbers without a country code, unusual spacing and some numbers that look like IP addresses can slip through. Addresses that resemble asset names or Git remotes may be skipped.
- ZIP checks stop at three layers, 512 entries, 5 MiB per member or 16 MiB expanded in total. Encrypted, broken, oversized or unsupported archives get a warning. It reads stored or Deflate-compressed members. Comments and member names are checked, but it cannot interpret older binary Office files, macros or every way of splitting a word across cells. Corrupt archives may hide entries that are missing from the directory.
- PDFs can hide text in pictures, special fonts and unusual encodings. There is no optical character recognition. Scans without readable text, encrypted PDFs and streams it cannot read get a warning. Even when it finds text, pushpeek cannot tell whether it found every page, attachment or author. Words placed one letter at a time with separate drawing commands can be missed. It reads up to 4 MiB of decoded stream data per PDF.
- Video checks miss faces, signs, speech, text shown on screen, timed GPS tracks and some camera makers' own tags. They read up to 2 MiB of tag values. Photo checks can miss BigTIFF, older PNG layouts and photos inside PDFs.
- It checks commits. It does not check uncommitted files, issues, pull requests or wikis.
- It asks the remote which commits it already has, so it needs the same access as a push. If someone else pushed first, it downloads their new commits to a temporary folder to compare, then deletes them. If the remote does not answer within 15 seconds, the hook checks everything, so it can stop on old history that was already sent, and a plain `pushpeek` uses what your computer last saw and tells you so.
- In a plain bare clone (`git clone --bare`), it can stop on old history that was already sent if someone else pushed first. Push from a normal clone instead.
- `--all` can only read what this copy has. A clone of a single branch does not have the others.
- A plain `pushpeek` checks the current branch. If you push several branches at once, use the hook or `--all`.
- On Windows it has only been run by the automated tests, which also cover macOS and Linux. It has not been tested with the real `git lfs`, or with remotes that ask for a password or passphrase during the check.

## Testing the text checks

Run `python3 -B -m tests.test_accuracy` in the source checkout. The examples in [the test set](tests/test_accuracy.py) are made up. They cover common lookalikes such as software versions and asset names. They are too small to predict the rate of false alarms in your project.

| Examples flagged | 0.1.1 | 0.2.0 |
| --- | ---: | ---: |
| Harmless text | 12 of 35 | 0 of 35 |
| Private examples the previous version caught | 25 of 25 | 25 of 25 |
| International phone numbers | 0 of 15 | 15 of 15 |

## Updating or rolling back

If you installed the hook, run `pushpeek --install-hook` again after updating. Include your previous flags. Each repository keeps its own copy.

To return to the previous release in a source checkout, run `git switch --detach v0.1.1` and use `python3 pushpeek.py`. Reinstall the hook from that copy if needed. Run `git switch main` to return.

## Other good tools

- [gitleaks](https://github.com/gitleaks/gitleaks) and [TruffleHog](https://github.com/trufflesecurity/trufflehog) know far more kinds of keys. Use one of them as well if keys are your main worry.
- [git-privacy-check](https://github.com/Reznov6896/git-privacy-check) goes deeper on private words and can look for the real values in your `.env`.
- [repo-publication-audit](https://github.com/duy90utc528/repo-publication-audit) checks for missing community files such as a license.

pushpeek is for the wider question, "is anything personal about to go out?", with no setup.

## Help out

Bug reports and small fixes are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Never paste a real secret into an issue.

[MIT license](LICENSE)
