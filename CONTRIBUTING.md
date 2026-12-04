# Contributing

Thank you for helping! Seekr turns questions into cited reports from the live web. The most valuable contributions
are often not code: a report that cites the wrong thing, a good source it missed, or a public page it can't read, each
described clearly, is what makes it better.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Ways to help

- **Report research quality.** Use the *Research quality* issue form. Include the question, the date you asked it,
  the sentence that's wrong, and the `intent`, `skipped` and `citation_check` parts of the bundle's `meta.json`.
- **Report a page that can't be read.** Use the *Page can't be read* form with the URL (public, no login) and the
  methods the ladder tried. Sites change their protection often, so these reports go stale quickly: send them soon.
- **Report a bug** (a crash, a hang, a wrong option) with the *Bug report* form. Include the command, the client's
  output, the relevant part of the Kaggle log and both version numbers.
- **Improve the documentation.** If something was unclear to you, it's unclear to others too.
- **Contribute code.** See below.

## Before you write code

For anything larger than a small fix, please open an issue first and describe the problem and your idea. This avoids
work that can't be merged. For example, a change that makes research faster but cites less reliably won't be accepted
as a default.

## Development setup

See [docs/development.md](docs/development.md). In short:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q dev/tests && ruff check .
```

## Rules of the codebase

- **Measure, then change.** Changes to planning, source selection, citations, sampling or the fetch ladder need a
  measurement on a running box (`dev/e2e_box.py`, `dev/live_suite.py`, `dev/agent_check.py`). Put the numbers in the
  pull request and, where they decided the code, in a comment.
- **The model writes, checks verify.** Citations that point at no source are removed, and figures are looked up in the
  pages they cite. Don't weaken a check to make a report look better.
- **Never edit the `.ipynb` by hand.** Edit `dev/notebook/` or `dev/box/`, run `python dev/build_nb.py`, and commit
  both. CI checks that they match.
- **The client stays standard-library only.** `box_client.py` must run on any PC with Python 3.10+ and nothing
  installed.
- **Every fetched URL is checked.** Anything the box fetches (pages, redirects, images) goes through
  `safety.check_url`, so the API can't be used to read the Kaggle machine's private addresses.
- **Be a polite client.** Per-site pacing, backoff and the engine breaker stay on. Don't add features whose purpose
  is to overload sites or to get past logins and paywalls.
- **Test what you add.** Every new check, parser, branch or loop gets a focused test in `dev/tests/`. The tests run
  offline: fake search, fake pages, fake model.
- **Keep changes focused.** One topic per pull request, with no unrelated renames or reformatting.

## Pull request checklist

- [ ] `python -m pytest -q dev/tests` passes and `ruff check .` is clean
- [ ] the notebook is rebuilt (`python dev/build_nb.py`) if `dev/notebook/` or `dev/box/` changed
- [ ] `python -I box_client.py --help` still runs (standard library only)
- [ ] the docs are updated for any user-visible change, and `CHANGELOG.md` has an entry under *Unreleased*
- [ ] for changes to research or fetching: tried on a running box, with before/after results

## Commit messages

Use a short summary in the imperative ("State the question before the sources too"), then a blank line and the why,
if it isn't obvious.

## License

By contributing, you agree that your contributions are licensed under the project's
[Apache License 2.0](LICENSE).
