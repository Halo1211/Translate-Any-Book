# Contributing

## Development setup

From the repository folder, create an environment, install TAB in editable mode, and run the test suite:

```text
python -m venv .venv-tab
```

Activate that environment using your operating system's usual method, then run:

```text
pip install -e .
pytest -q
```

## Changes and tests

- Never put real book text in tests. Use synthetic text and synthetic documents only.
- Every bug fix should include a regression test that would have caught the bug.
- Keep language packs in `src/translate_any_book/langpacks/*.yaml`.
- When adding a provider, add its `CliProfile` or supported HTTP kind in `src/translate_any_book/providers.py` and cover its behavior in tests.
- Mark a new provider `untested` until its integration has been verified. Do not imply verification based only on adapter code.
- Keep API secrets out of settings, examples, logs, and test fixtures. Settings use environment variable names.

Please describe what changed and how you checked it in your contribution.
