# Quality reconciliation and failure handling

## Early and repeat runs

The runner writes an initial partial `result.json` before input enumeration.
`--prepare` also writes raw-byte originals and parseable snapshots. An immutable
copy is never overwritten with different bytes; a rerun with a different source
hash fails instead of silently replacing provenance. Run each changed case in a
fresh output directory unless verifying an identical repeat run.

## Derived quality report

The report does not maintain an independent prose count. It re-reads emitted CSV,
JSONL, `changes.jsonl`, and snapshots to check:

- source rows = emitted rows + explicitly dropped source-exact duplicates;
- CSV and JSONL row counts and ordered `__row_id` values agree;
- every change references a row in the source snapshot;
- every change contains table, row, field, original, cleaned, action, reason,
  rule and source;
- all measurement status cells are included in field-level counts;
- snapshot and raw-copy SHA-256 values agree;
- no action containing imputation is present.

`reconciliation.all_passed=false` always means partial. The Markdown report is a
rendering of the JSON report, not a second set of manually maintained totals.

## Completion states

`complete` means enabled tables were processed, declared contracts were populated,
reconciliation passed, and no unresolved error-severity issue remains. A properly
annotated QC flag, or a warning about equivalent cleaned duplicates, can remain
visible without invalidating completion.

`partial` is required for invalid/ambiguous numeric or date input, unknown units,
physical invalidity, unmatched required field rules, same-key conflicts, missing
keys, empty tables, unreadable sources, no successfully processed tables, failed
reconciliation, or unresolved output-contract fields. These states retain raw
values and actionable issues; they are not silently turned into zero.

## Explicit limitations

The workflow does not infer population statistics, impute, cap, delete outliers,
resolve scientific conflicts, infer unit equivalence, or reconstruct raw
experiments. Automatic encoding and delimiter detection are recorded as structural
uncertainty. XLSX requires an existing `openpyxl`; unsupported or private file
formats need manual conversion with provenance. Permission failures and program
errors must remain visible rather than being described as a scientific result.

## Synthetic regression

`tests/test_run.py` creates local runtime files only under the test directory and
cleans them afterward. It verifies a valid aggregate table, forbidden imputation,
decimal and unit failures, true zero, below-LOD handling, duplicate dispositions,
reconciliation, prepare/process reruns, JSON/JSONL, legacy encoding, direct and
JSON-Schema contracts, and unit-column coherence. All test values are synthetic.
