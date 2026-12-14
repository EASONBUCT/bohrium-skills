---
name: research-data-cleaner
description: Clean scientific aggregate tables from an explicit data dictionary, unit/QC rules and cleaning workorder while preserving raw values, field-level provenance and report-to-table reconciliation. Use for missing/sentinel classification, Decimal unit conversion, real-key duplicate audits, invalid/QC flags and reproducible CSV/JSON cleaning. Do not use for statistical imputation, population inference, raw experimental reconstruction, figure design or manuscript writing.
---

# Scientific tables → cleaned data + reconciled quality evidence

The installed Skill is `/skills/weekly-skill`. Read the real case materials; never
treat `/input/task.md` as scientific data or infer scientific semantics from a
column name. Work only under `/app/work` and write final artifacts to `/app/output`.
Never modify `/input`.

## Required two-pass procedure

1. Read `/input/case.json`, the actual `task.md`, every `output_contract` field,
   the data dictionary, per-metric unit/QC rules and the explicit cleaning
   workorder. Identify aggregate tables rather than reconstructing raw experiments.
2. Inventory the actual inputs and save an early partial result:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output --prepare
   ```
   Read `/app/work/source-inventory.json` and `annotations.template.json`.
   Candidate JSON files may be dictionaries rather than data tables; enable only
   sources supported by the workorder.
3. Create `/app/work/annotations.json` from the template. Set each intended table
   to `"enabled": true` and replace its field rules using the supplied semantics.
   Do not enable a rule merely because its template was generated.
4. Run:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
5. Inspect `result.json`, `quality-report.md`, `changes.jsonl` and the emitted
   cleaned rows. `reconciliation.all_passed` must be true. Correct a rule only
   when the case evidence supports the correction, then rerun. Preserve a partial
   result when a scientific/material issue cannot be resolved.

## Annotation rules that must not be guessed

- **Fields**: use `kind: number`, `date`, or `text`. Use disjoint `when` equality
  conditions for per-metric rules in long tables. Multiple matches and unmatched
  required rules are auditable errors.
- **Numbers**: declare `decimal_separator` and, only when documented,
  `thousands_separators`. Declare `missing_sentinels`, `nd_sentinels` and
  `lod_sentinels` from the dictionary. Empty, missing, not detected, below LOD,
  invalid and true zero are different states. Numeric `<threshold` is censored
  evidence, not a measurement.
- **Units**: provide either `source_unit` or `unit_field`, plus `target_unit`,
  `aliases` and `conversions`. Every conversion requires Decimal-compatible
  `factor` and `add`; the exact order is `output=(raw+add)*factor`. Bounds apply
  after conversion. Unknown units prevent completion. A converted unit column is
  updated to the target unit while source units remain in audit columns.
- **Bounds**: `valid_min/valid_max` identify physical invalidity;
  `qc_min/qc_max` identify retained QC flags. Neither automatically caps,
  deletes or imputes a value.
- **Dates**: provide explicit `datetime.strptime` `input_formats`. Ambiguous or
  invalid dates are flagged rather than silently normalized.
- **Duplicates**: annotate real `keys`; NFKC/trim/casefold apply to key matching,
  not to silently rewriting source text. The default is flag-only. Only
  source-exact duplicates may be dropped, and only with both
  `action: drop_exact` and `drop_exact_duplicates: true`. Same-key conflicts and
  equivalent-after-cleaning records with different raw representations remain.

No population statistics, mean/median imputation, model-based imputation,
unit-equivalence inference, conflict adjudication or outlier deletion are allowed.
Explicit workorder instructions take precedence over generic expectations within
these safety constraints.

## Outputs

For each table, `tables/<table>/` contains editable `cleaned.csv`, `cleaned.jsonl`,
`original.snapshot.json`, and `resolved-rules.json`. Raw bytes are retained under
`original/` with SHA-256 verification. Global artifacts are:

- `changes.jsonl`: one record per action, with table, row, field, original,
  cleaned, action, reason, rule and source;
- `quality-report.json` and `quality-report.md`: field/status/duplicate counts,
  issues, limitations and independent reconciliation checks;
- `run-log.json`: actual arguments, runtime, versions and events;
- `result.json`: every declared contract field, `case_id`, honest status, sources,
  uncertainty, table artifacts and change records;
- `source-inventory.json` and `annotations.template.json` for the two-pass audit.

CSV and JSONL cleaning counts are re-read from the emitted files. Source rows must
reconcile with emitted rows plus explicitly dropped exact duplicates. Every
change row ID must exist in its snapshot, and any imputation action fails the
self-check. Handled QC flags can coexist with `complete`; unresolved invalid,
unit, range, duplicate-conflict, empty-input or contract issues produce `partial`.

## Dependencies and limits

Core execution uses the Python standard library. XLSX/XLSM is optional and only
supported when `openpyxl` is already installed; otherwise the result identifies
the dependency failure. CSV/TSV/TXT, JSON and JSONL are supported. Legacy XLS,
scalar JSON record arrays and unsupported formats produce explicit limits.
Encoding/delimiter fallback detection is structural evidence, not proof of
scientific correctness.

## Minimal synthetic example — not an official case

Given a synthetic CSV containing `1 mg/L`, `-999`, `ND`, `<LOD`, and `0`, the Agent
annotates `value` as a number with decimal separator `.`, missing sentinel `-999`,
row unit field `unit`, target unit `µg/mL`, alias `mg/L`, and conversion
`{factor:"1000", add:"0"}`. After the two commands above, `1 mg/L` becomes
`1000` with unit `µg/mL`; the other values remain null with their respective
`missing`, `not_detected`, `below_lod`, and `zero` statuses. Raw values and rules
remain in the snapshots and change log. See `tests/fixtures/synthetic_aggregate.csv`.

Run the dependency-free synthetic regression suite with:

```bash
python -m unittest discover -s /skills/weekly-skill/tests -p "test_*.py" -v
```

Detailed field rules are in `references/rules-and-schema.md`; failure and
reconciliation criteria are in `references/quality-and-failure.md`.
