# Contributing

Thank you for helping. Small, focused changes are easiest to review.

## Set up

You need Git and Python 3.9 or later. There is nothing to install.

```sh
git clone https://github.com/L3DS/pushpeek.git
cd pushpeek
python3 -m unittest discover -s tests
```

The tests build many small repositories, so they take a minute or so. To run one group, use `python3 -m unittest tests.test_pushpeek.Finds`.

## Ground rules

- Keep it one file with no dependencies.
- Never print a value that was found. Say where it is instead.
- Use STOP only when a match is almost always a real problem. Use LOOK for the rest. False alarms make people turn the tool off.
- Every new check needs a test that it finds the thing, and one that it leaves a harmless lookalike alone.
- Use made-up data only. Join fake keys from pieces, as the tests do, so other scanners do not flag them.
- If the output changes, redraw the picture with `python3 demo.py --svg docs/demo.svg`.
- Add a line to [CHANGELOG.md](CHANGELOG.md).

## Reporting a bug

Say what you ran, what you expected and what happened. Replace private details with made-up ones. If pushpeek missed a secret, describe its shape and never paste the real one.

## Good places to start

1. Use it on a real Windows project and report anything confusing. So far only the automated tests run there.
2. Add tests for a video tag or PDF field that pushpeek misses.
3. Add made-up examples to `tests/test_accuracy.py` before changing a pattern.
