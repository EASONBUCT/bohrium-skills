---
name: research-statistical-analysis
description: Reproducible scientific statistics from CSV/JSON/XLSX or read-only SQLite with missing/duplicate/outlier audits, design-aware hypothesis testing, effect sizes, confidence intervals, runtime figures and cautious interpretation. Use for descriptive statistics, independent or paired group comparisons, ANOVA/Kruskal, correlation, contingency tables or OLS diagnostics. Do not use for experimental design, sample-size estimation, causal claims, statistical significance fishing or manuscript writing.
---

# Scientific data → computable statistics + evidence-bound interpretation

The installed Skill is `/skills/weekly-skill`. Read the actual case, dictionary,
constraints and SQL schema; field names and dataset labels do not prove units or
research design. Never modify `/input`, impute values, infer population statistics,
or run every available test to find a small p-value.

## Two-pass execution

1. Inspect `/input/case.json`, `/input/task.md`, every original
   `output_contract` field, scientific materials and database documentation.
2. Save raw snapshots and the early partial result:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output --prepare
   ```
3. Read `/app/work/source-inventory.json` and `analysis-plan.template.json`.
   SQLite inventory contains actual table/column names. Do not enable a template
   table merely because it exists; distinguish data from metadata and query logs.
4. Create `/app/work/analysis-plan.json` with explicit enabled tables/analyses.
   Declare field kinds, truthful units, missing sentinels and the analysis
   population. Use `source.query` as one read-only SELECT/WITH for SQLite; writes
   and administrative statements are rejected.
5. Execute:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
6. Inspect `result.json`, `statistics.json`, `interpretation.md`,
   `quality-report.json`, the row-level `tables/*analysis-population.csv`, and
   actual PNG files. Require `reconciliation.passed=true` before `complete`.
   Revise a plan only for documented scientific/technical reasons, not because a
   candidate test gave a more desirable p-value. Preserve a partial result when
   assumptions, units, fields, snapshots or output contracts remain unresolved.

## Analysis choices

- **Descriptive**: list only requested fields. Report field-specific analytic and
  missing counts, mean/SD/SE, median/quartiles/IQR, range, moments and outliers.
  NumPy linear/Type-7 quantiles and sample SD with ddof=1 are used.
- **Group comparison**: specify independent/paired design, outcome, group and
  `group_order`. Paired analyses additionally require a unique `pair_id`; missing
  or duplicate pairs fail rather than becoming unpaired observations. Normality
  for paired differences is assessed on those differences, not each original arm.
- **Explicit test versus auto**: obey a method pre-specified by the case. Otherwise
  `test:auto` applies the fixed design/scale/diagnostic decision tree recorded in
  `references/methods.md`; it never compares candidate outcome-test p-values.
  Welch t is the two-group continuous default, not pooled Student t.
- **Multiple groups**: use independent multi-group methods, not repeated uncorrected
  two-sample tests. If requested, `posthoc:"holm"` computes all pairwise tests with
  Holm-adjusted p-values and familywise Bonferroni CIs for both mean/location and
  standardized/rank effects. Interpret adjusted p-values only.
- **Correlation**: give both quantitative fields and explicit x/y roles. Pearson
  targets linear correlation; Spearman targets monotonic association in ranks.
  Neither establishes causation.
- **Contingency**: outcome is the row field and group is the column field. Sparse
  2x2 uses Fisher exact. Sparse RxC requires `monte_carlo:true`; exact RxC Fisher
  is not implemented. Zero-cell odds ratios are not silently continuity-corrected.
- **Regression**: pre-specify numeric outcome and predictors. Conventional OLS or
  planned `HC3` covariance is available; Breusch–Pagan, residual normality and
  influence diagnostics do not automatically switch estimators or imply causality.

## Data-inclusion rules

Missing data use `missing:"analysis_complete_case"` per analysis, not silent
whole-table deletion or zero substitution. Exact-row exclusion requires both
`duplicates.action:"exclude_exact"` and `drop_exact_duplicates:true`; otherwise
exact duplicates are flagged and included. Same-key conflicting rows are retained
and surfaced. IQR and MAD outliers are flags only, never automatic exclusions.
Do not add post-hoc primary/sensitivity datasets based on which is significant.

Every numeric field needs a unit from the case evidence. Use `unitless` only when
that is the documented scale; an unknown unit blocks `complete`. The engine does
not invent unit conversions. See `references/analysis-plan.md` for the full schema.

## Runtime deliverables

- `statistics.json` = `analysis-results.json`: exact machine result object with
  estimates, tests, diagnostics, effect CIs, decision scope and row-table links;
- `interpretation.md`: deterministic prose bound to those structured results,
  distinguishing rejection/non-rejection, practical meaning and causality;
- `tables/*analysis-population.csv`: every original row with raw/clean values,
  missing/conversion and inclusion/duplicate audits;
- `tables/*statistics.csv`: editable scalar exports;
- `figures/*.png`: actual histograms/boxplots, aligned-pair lines, scatterplots,
  contingency counts or regression diagnostics;
- `original/`: byte-identical source snapshots; `scripts/run.py`: actual code;
- `analysis-plan.resolved.json`, `source-inventory.json`, `changes.jsonl`,
  `quality-report.json/md`, `run-log.json`, and contract-complete `result.json`.

Reconciliation rereads row CSVs, recomputes descriptive counts/means, checks source
and code hashes, verifies table/figure existence and no-imputation actions, and
blocks `complete` on inconsistency. Bootstrap uses fixed per-analysis PCG64 seeds;
run-log records actual Python/NumPy/SciPy/Matplotlib use.

## Dependencies and limits

Required runtime is Python, NumPy and Matplotlib. CSV/JSON/JSONL and SQLite need no
additional packages. SciPy is used only for Shapiro–Wilk when already installed;
otherwise Jarque–Bera is explicitly reported as an asymptotic fallback. XLSX needs
preinstalled `openpyxl`; otherwise its analysis is partial. Nonparametric p-values
use documented normal approximations; bootstrap intervals are percentile/Monte
Carlo, not exact. Welch/classical ANOVA effect CIs are within-group bootstrap CIs;
Welch remains inferentially distinct from classical effect labels.

## Minimal synthetic example — not a formal case

For a synthetic `value` column `1, 2, <blank>, 0` with documented unit `mg`, a
single descriptive analysis yields analytic n=3, missing n=1, mean=1 mg and sample
SD=1 mg. The raw blank remains visible; no zero is inserted. Commands are exactly
the two absolute invocations above; the plan example is in
`references/analysis-plan.md`.

Run local synthetic validation with:

```bash
python -m unittest discover -s /skills/weekly-skill/tests -p "test_run.py" -v
```

No test file contains the hidden UCI cases or their answers.
