# Analysis plan and interface

The generated `/app/work/analysis-plan.template.json` is authoritative for actual
source columns. Enable only tables/analyses supported by the case question and
client materials. This document gives a synthetic schema example, not a formal
case answer.

## Minimal synthetic plan

```json
{
  "schema_version": "1.0",
  "settings": {
    "alpha": 0.05,
    "confidence_level": 0.95,
    "bootstrap_samples": 2000,
    "permutation_samples": 5000,
    "random_seed": 20261214
  },
  "tables": [{
    "name": "observed",
    "enabled": true,
    "source": {
      "path": "synthetic.csv",
      "format": "csv",
      "encoding": "utf-8",
      "delimiter": ","
    },
    "units": {"value": "mg"},
    "missing_sentinels": {"value": ["MISSING"]},
    "duplicates": {
      "keys": ["id"],
      "action": "flag",
      "drop_exact_duplicates": false
    },
    "fields": {
      "id": {"kind": "categorical", "unit": ""},
      "group": {"kind": "categorical", "unit": ""},
      "value": {
        "kind": "number", "unit": "mg", "scale": "continuous",
        "decimal_separator": ".", "thousands_separators": []
      }
    }
  }],
  "analyses": [{
    "id": "describe_value",
    "enabled": true,
    "table": "observed",
    "kind": "descriptive",
    "fields": ["value"],
    "missing": "analysis_complete_case",
    "question": "Synthetic: describe the observed value distribution"
  }]
}
```

`source.path` is relative to `/input`; path traversal and symlink escape are
rejected. `source.records_key` uses a dotted path for JSON record arrays.
`fields` must declare every field used by an analysis. `kind` is `number`,
`categorical` or `date`; numeric `scale` may be `continuous` or `ordinal`.
Missing sentinels are only those documented by the case.

`duplicates.action:"exclude_exact"` and `drop_exact_duplicates:true` are both
required for exact-row exclusion. Any other setting flags and includes duplicates.
Same-key conflicts never cause automatic record adjudication. Conversion failures
remain missing and are logged against the original source row.

## Adding inferential analyses

### Independent group comparison

```json
{"id":"group_effect","enabled":true,"table":"observed",
 "kind":"group_comparison","outcome":"value","group":"group",
 "design":"independent","group_order":["A","B"],"test":"auto",
 "alternative":"two-sided","posthoc":null,
 "missing":"analysis_complete_case"}
```

Use `paired_t`, `wilcoxon`, `welch_t`, `student_t`, `mann_whitney`, `anova`,
`welch_anova`, `kruskal`, or `auto` only when compatible with design and group
number. For paired analysis, add `"design":"paired"` and `"pair_id":"id"`.
Exactly one row per pair/group is required. For independent 3+ groups, set
`posthoc:"holm"` only if pairwise inference is part of the case question.
Kruskal effect bootstrap is enabled by default; it can be explicitly disabled
with `bootstrap:false`, in which case the missing interval must remain visible.

### Correlation

```json
{"id":"xy_association","enabled":true,"table":"observed",
 "kind":"correlation","outcome":"value","predictors":["other_numeric"],
 "test":"auto","alternative":"two-sided","use_permutation":false,
 "missing":"analysis_complete_case"}
```

Both fields must be declared numeric with truthful units. `x` may replace the
one-element `predictors` list. Permutation applies to Spearman and records the
asymptotic result separately before replacing the displayed p-value.

### Contingency

```json
{"id":"category_association","enabled":true,"table":"observed",
 "kind":"contingency","outcome":"category_row","group":"category_column",
 "test":"auto","alternative":"two-sided","monte_carlo":true,
 "missing":"analysis_complete_case"}
```

The outcome and group fields define matrix rows and columns. Fixed-margin Monte
Carlo is intended for sparse RxC; it uses the planned seed and plus-one correction.
`fisher_exact` is implemented only for 2x2.

### Regression

```json
{"id":"planned_regression","enabled":true,"table":"observed",
 "kind":"regression","outcome":"value","predictors":["predictor_a","predictor_b"],
 "se_type":"HC3","missing":"analysis_complete_case"}
```

All predictors are numeric, the intercept is automatic, and complete cases are
specific to this predictor/outcome set. Use `se_type:"conventional"` or `HC3`.
Do not select HC3 because it gives a preferred p-value. If case evidence explicitly
requires robustness, setting `heteroscedasticity:true` or
`influence_robust:true` without `se_type` makes the planned default HC3.

## SQLite source

```json
{"name":"sql_observations","enabled":true,
 "source":{"path":"observations.sqlite","format":"sqlite",
           "query":"SELECT id, group_name, value FROM observations"},
 "fields":{"id":{"kind":"categorical"},
           "group_name":{"kind":"categorical"},
           "value":{"kind":"number","unit":"mg"}},
 "missing_sentinels":{},"duplicates":{"keys":["id"],"action":"flag"}}
```

Only SELECT/WITH is accepted, using `mode=ro` and a SQLite authorizer. Quote actual
identifiers based on inventory. Query results—not automatically every database
row—form the analysis population, so the resolved query is part of the evidence.

## Output contract and checks

Direct field mappings and JSON-Schema `properties/required` are preserved.
Unknown required fields are `flag_visible` and force partial output. Results link
to `interpretation.md`, `quality-report.md`, `run-log.json`, `changes.jsonl`,
`scripts/run.py`, actual figures and row-level tables. Never delete or rename an
original contract field just to make completion easier.
