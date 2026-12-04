## What and why

<!-- What does this change, and why? Link the issue it addresses (e.g. "Fixes #12"). -->

## How it was tested

<!-- Unit tests added or changed? For changes to planning, sources, citations or fetching: tried on a running box
     (e.g. `python dev/e2e_box.py "QUESTION"` or `python dev/live_suite.py --only ...`), with before/after results. -->

## Checklist

- [ ] `python -m pytest -q dev/tests` passes and `ruff check .` is clean
- [ ] notebook rebuilt (`python dev/build_nb.py`) if `dev/notebook/` or `dev/box/` changed
- [ ] `box_client.py` still runs on the standard library alone (`python -I box_client.py --help`)
- [ ] every URL the box fetches still goes through `safety.check_url`
- [ ] docs and `CHANGELOG.md` (*Unreleased*) updated for user-visible changes
