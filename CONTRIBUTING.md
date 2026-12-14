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

- Cover fixes through a normal command or a directly tested package entry point. Use the synthetic PDF to verify
  OCR, crop placement, and whole-book export when changing those paths.

- Never put real book text in tests. Use synthetic text and synthetic documents only.
- Every bug fix should include a regression test that would have caught the bug.
- Keep language packs in `src/translate_any_book/langpacks/*.yaml`.
- When adding a provider, add its `CliProfile` or supported HTTP kind in `src/translate_any_book/providers.py` and cover its behavior in tests.
- Mark a new provider `untested` until its integration has been verified. Do not imply verification based only on adapter code.
- Keep API secrets out of settings, examples, logs, and test fixtures. Settings use environment variable names.

Please describe what changed and how you checked it in your contribution.

## Documentation

- Pictures in `docs/images` are real captures. After changing what a command prints, run a real (or fake-provider)
  translation of `examples/synthetic/field_guide.pdf` and re-make them:
  `python scripts/capture_guide_screens.py --settings <that settings.yaml>`. The script masks user names and paths;
  check every picture before committing.
- `docs/SETTINGS.md` is generated: after editing `src/translate_any_book/settings_help.yaml` run
  `python scripts/gen_settings_doc.py`.
- `tests/test_docs.py` fails when a document mentions a command, option, preset, link or picture that does not
  exist, or when `docs/SETTINGS.md` is out of date.

## Reporting a bug

Open an issue with: what you typed, what TAB printed (run the command again with `TAB_DEBUG=1` for details), your
operating system and `tab --version`. **Never include your book's text, API keys or personal paths.** Security
problems: see [SECURITY.md](SECURITY.md).

