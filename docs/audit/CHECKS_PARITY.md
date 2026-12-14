# Parity: legacy_checks.py -> checks.py

`checks.py` ports every check from the battle-tested `legacy_checks.py`
(EN→ID only) and makes them language-pack driven, so the same gate runs for
any language pair. Packs live in `langpacks/<lang>.yaml`; an unknown language
falls back to `langpacks/generic.yaml` (language-independent checks only).

The same checks run before export and contribute findings to `tab audit-book`. Table cells keep their structural
context so dose and unit checks can distinguish quantities from prose.

| # | Legacy check | New check | Improvement |
|---|--------------|-----------|-------------|
| 1 | empty draft -> "terjemahan kosong" | `critical` finding | structured finding `{severity, problem, fix}` |
| 2 | `<60%` length when source >150 chars | `short_ratio` per **target** pack (id 0.6, generic 0.45) | ratio is configurable, not hard-coded -> `high` |
| 3 | `numbers()` list compare + PaCO2 subscript allowance | `numbers()->Counter` multiset + `_canonical` | decimal comma/dot equivalence, thousands separators, ranges `5-10`==`5–10`, superscript/subscript digits normalised -> `high` |
| 4 | `EN_NEG`/`ID_NEG`/`EN_NEG_SOFT`/`NOT_NEG` | pack `negation`/`soft_negation`/`not_negation` regexes | source vs target pack; "negation missing" `critical`, "negation added" `high` |
| 5 | `OPS` table + `DURATION` exclusion | pack `operators` list (pattern+symbol) | per-language operator phrases, "over 20 minutes" still excluded -> `high` |
| 6 | `_english_left()` | `_untranslated()` over pack `function_words` | source vs target function-word ratio, any language pair -> `high` |
| 7 | `terms` identical check | `terms` (identical) + `glossary` (source=>target mapping) | glossary mapping added -> `medium` |
| 8 | `RISK` regex + `risky()` | `risk_score(text, lang)` / `is_risky(text, lang)` using pack `risk_regex` | int score + bool, per-language |
| 9 | `ocr_junk()` | `ocr_junk()` | unchanged (identical logic) |
| 10 | — (new) | unit mismatch (mg↔mcg/µg, mL↔L, mmHg↔kPa) | critical when unit changes next to the same number; dosage unit lost -> `high` |
| 10 | — (new) | duplicated sentence | `medium` |
| 10 | — (new) | markdown structure (bold, links, footnote `[1]`/`^1`) | `low` |
| 10 | — (new) | table rows/cells (from checks_current.py) | rows `high`, cells `medium` |
| 10 | — (new) | URL/email preserved verbatim | `high` |

## Language-pack fields

| field | en | id | generic |
|-------|----|----|---------|
| `short_ratio` | 0.6 | 0.6 | 0.45 |
| `negation` | EN_NEG | ID_NEG | — |
| `soft_negation` | EN_NEG_SOFT | — | — |
| `not_negation` | NOT_NEG | — | — |
| `duration` | DURATION | — | — |
| `operators` | ≤ ≥ > < (EN) | ≤ ≥ > < (ID) | — |
| `risk_regex` | RISK | — | — |
| `function_words` | EN_FUNCTION | ID_FUNCTION | — |

## Notes

- The gas-subscript allowance (`PaCO2`/`SpO2`/`EtCO2` splitting a lone "2")
  is chemistry, not language, so it lives in `checks.py` as `GAS_SUBSCRIPT`
  and applies to every pack.
- Number canonicalisation resolves comma-vs-dot by: both separators -> the
  rightmost is decimal; a single separator followed by exactly 3 digits is
  thousands *unless* the integer part is `0` (so `0.005` stays a decimal).
- `numbers()` keeps the current `(?!\w)` trailing boundary (so ordinals like
  "1st" are not numbers); unit-attached figures such as `12mg` are handled by
  the dedicated dosage check instead.
