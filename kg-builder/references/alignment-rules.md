# Conservative cross-paper alignment rules

A shared surface form is a **candidate**, not an identity conclusion. Keep concept
aliases aligned only with positive evidence; keep samples, trained model instances,
datasets, conditions, and numeric results paper-specific.

## Merge only with positive identity evidence

A merge request contains at least two unambiguous members, one canonical label,
one entity type, a reason, a supported kind, and verbatim evidence:

```json
{"kind": "abbreviation", "canonical": "long short-term memory",
 "reason": "Both papers explicitly define LSTM as the same method concept.",
 "members": [{"node_id": "p-lstm"}, {"node_id": "s-lstm"}],
 "evidence": [
   {"source_id": "primary", "paragraph_id": "p2", "quote": "long short-term memory (LSTM)"},
   {"source_id": "secondary", "paragraph_id": "s2", "quote": "long short-term memory (LSTM)"}
 ]}
```

Allowed kinds are `alias`, `abbreviation`, `same-identifier`, and
`explicit-identity`. Cross-paper merges need independent evidence in each canonical
source. A quote is checked against its own JATS paragraph. Same-paper JSON/XML/
Markdown representations, duplicate DOI/hash records, or identical full text under
two aliases do not constitute cross-paper evidence.

On a valid merge, the retained node contains all original `mentions`,
`merged_from`, `merge_justification`, and `source_ids`; incident edge IDs are
remapped. The separate edges still retain their own conditions, samples, and
numbers. A concept merge does not license merging experimental conclusions.

## Always reject or keep separate

- `granularity` is `sample`, `model_instance`, `dataset`, `condition`, or `result`.
- Member types, conditions, object identifiers, numeric results, or result scopes
  conflict.
- Members are ambiguous or missing, or positive evidence/justification is absent.
- Evidence covers only one paper for a claimed cross-paper merge.
- Identity rests only on a generic word such as "deep learning", "LSTM", or
  "graphene", or on two formats of the same paper.

Rejected requests are written to `rejected_merges` and `non_merges`, never silently
dropped. Explicit unresolved records use:

```json
{"kind": "same-name-different-object", "nodes": ["p-lstm-instance", "s-lstm-instance"],
 "reason": "Separately trained models on different datasets; do not merge."}
```

The runner also emits `shared-term-not-proven-identical` non-merges for common
cross-paper surface forms that were not validly merged. This is a review queue,
not an assertion that every shared term is a different concept.

## Conflicts and numeric results

Record contradictory reported claims in `conflicts` with node/edge IDs where
possible and independent evidence. Keep both underlying edges; do not average
numbers, merge conditions, select a winner without a source, or delete one side.
Use `not reported` for missing values and distinguish source-internal conflicts
from cross-paper disagreement.
