# Annotation rules and field semantics

The generated `annotations.template.json` is authoritative for the actual input
columns. This document defines the semantics; it does not supply case answers.

## Table envelope

```json
{"schema_version":"1.0","tables":[{
  "name":"synthetic-table","enabled":true,
  "source":{"path":"table.csv","format":"csv","encoding":"utf-8-sig","delimiter":","},
  "row_id_field":null,"fields":[],
  "duplicates":{"keys":[],"normalize":{"nfkc":true,"trim":true,"casefold":true},
    "action":"flag","drop_exact_duplicates":false}
}]}
```

`source.path` is relative to `/input` and cannot traverse outside it. Supported
source settings include `sheet` for XLSX and dotted `records_key` for JSON. Fields
may be a list or an object keyed by source field name. `type` aliases `kind`.

## Conditional per-metric field rule

```json
{"field":"value","kind":"number","required":true,
 "when":{"metric":"example"},
 "decimal_separator":".","thousands_separators":[],
 "missing_sentinels":["-999"],"nd_sentinels":["ND"],"lod_sentinels":["<LOD"],
 "sentinel_casefold":false,"significant_digits":null,
 "valid_min":"0","valid_max":"20000","qc_min":"0","qc_max":"3000",
 "unit":{"unit_field":"unit","target_unit":"µg/mL",
   "aliases":{"mg/L":"mg/L","µg/mL":"µg/mL"},
   "conversions":{"mg/L":{"factor":"1000","add":"0"},
                  "µg/mL":{"factor":"1","add":"0"}}}}
```

Use disjoint `when` conditions to apply different rules to rows sharing one value
column. `when` uses exact/source-normalized equality, not regular expressions or
fuzzy matching. Every required field must match exactly one rule per row.

`significant_digits`, when requested by the workorder, rounds only after full
Decimal conversion and bound checks. It does not silently round every value.
Decimal exponent output is bounded against impractically large allocations.

For a fixed source unit, replace `unit_field` with `source_unit`. Conversion order
is exactly `(raw+add)*factor`; for example Fahrenheit to Celsius uses `add=-32`
and `factor=5/9` as an explicit Decimal ratio only if supplied by the dictionary.
Do not copy this example into a case without evidence.

A row-unit source column is updated to the target after successful conversion;
`<field>__source_unit`, `<field>__target_unit`, and `<field>__raw` retain the
provenance. Two different target units cannot silently overwrite one unit field.

## Date rule

```json
{"field":"observed_on","kind":"date","required":true,
 "input_formats":["%Y-%m-%d","%Y/%m/%d"]}
```

All formats are tried. Exactly one distinct ISO result is required; different
results are ambiguous. No timezone or locale is invented.

## Status columns

Numeric/date fields add `__raw`, `__status`, `__qc_status`, `__source_unit`, and
`__target_unit`. Statuses include `valid`, `zero`, `missing`, `not_detected`,
`below_lod`, `invalid`, `unit_unknown`, `unclassified`, `out_of_range`, `qc_flag`,
and `ambiguous_date`. Null cleaned measurements always have raw/status evidence.

Duplicate metadata adds `__row_id`, `__duplicate_group`, `__duplicate_status`, and
`__duplicate_reason`. Statuses distinguish `unique`, `missing_key`, `kept_first`,
`exact_duplicate`, `equivalent_after_cleaning`, and `same_key_conflict`.

Exactness is evaluated on normalized raw payload; scientific equivalence is also
checked on cleaned payload. Only source-exact duplicates can be dropped by an
explicit double-opt-in workorder. Equivalence after cleaning is flag-only because
the raw representations still carry distinct provenance.
