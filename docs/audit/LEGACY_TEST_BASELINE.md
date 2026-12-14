# Legacy test baseline (observed)
- Date: 2026-12-14
- Code: source-only snapshot of the predecessor
- Interpreter: legacy project's own `.venv` Python
- Command: `python -m pytest -q -p no:cacheprovider`
- Result: **141 passed, 2 subtests passed, 5 warnings, 0 failed** in 1074.75 s (17 min 54 s)
- Warnings: `SyntaxWarning: invalid escape sequence '\.'` in `msb/export.py` (e.g. line 2321), which are harmless today but will become errors in future Python versions.
- Legacy dependencies: PyMuPDF>=1.24.3,<2; beautifulsoup4>=4.12,<5; requests>=2.32,<3; PyYAML>=6,<7.

The results record the predecessor's test coverage. The current release checks its own command paths with
synthetic fixtures. [Current parity matrix](FEATURE_PARITY_MATRIX.md)
