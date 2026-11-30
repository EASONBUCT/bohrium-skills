# Entity, relation, scope, and evidence schema

## Entity types

| type | what counts | examples |
|---|---|---|
| researcher | an author or named person/group | "Smith et al." |
| material | a physical material / sample / compound | "perovskite", "MAPbI3" |
| method | a technique, model, or algorithm | "LSTM", "DFT", "MD" |
| task | the problem/goal being addressed | "efficiency prediction" |
| metric | a measured/reported quantity | "PCE", "MAE", "RMSE" |
| conclusion | a claim the paper states as its result | "X outperforms Y" |

`entity` or `term` is permitted only when a narrower source-supported type is
unclear. An entity must actually appear in the cited paper; background knowledge
is not an entity. Keep `surface` verbatim, including linearized sub/superscripts
and Greek letters. A canonical `label` may normalize an alias, but its mention
must retain the verbatim `surface`.

Every substantive node has top-level `source_id`, `paragraph_id`, and `quote`
for immediate inspection, plus a `mentions` array. A merged node has multiple
mentions, each independently traceable. `locator_type` is always
`JATS paragraph_id`, never a PDF page.

```json
{"id": "p-lstm", "label": "long short-term memory", "surface": "LSTM",
 "type": "method", "granularity": "concept", "source_id": "primary",
 "paragraph_id": "p3", "quote": "long short-term memory (LSTM)",
 "locator_type": "JATS paragraph_id",
 "mentions": [{"source_id": "primary", "paragraph_id": "p3",
               "surface": "LSTM", "quote": "long short-term memory (LSTM)",
               "locator_type": "JATS paragraph_id"}]}
```

`source_id` is the canonical ID of the relevant manifest entry; `primary` and
`secondary` are order aliases when available. A DOI alias is resolved to the
same manifest identity. No metadata or evidence is inherited from the root case
or the other paper.

## Scope fields: do not combine different experiments

Use `granularity: concept|sample|model_instance|dataset|condition|result` and,
when reported, `sample_id`, `dataset_id`, `model_instance_id`, `object_id`,
`condition`, `value`, `unit`, `numeric_result`, or `result_scope`. Repeated names
in different samples/conditions require distinct node IDs. Numeric results stay
on the exact source-specific node/edge; never pool, average, or copy them across
papers. Missing values remain missing or `not reported`.

## Relation types

| type | meaning | direction requirement |
|---|---|---|
| uses | a method/material/task is applied | user -> used object |
| compares | two entities are compared | stated direction and condition |
| outperforms | one beats another on a metric | winner -> loser, metric + condition |
| supports | one claim supports another | evidence -> claim |
| contradicts | one claim conflicts with another | use a conflict record for cross-paper claims |
| proposes | a paper/researcher proposes a method/task | proposer -> proposed |

Other explicit verb types such as `improves`, `reduces`, `achieves`, `shows`,
`requires`, `applied_to`, and `increases` are retained when supported.

Rules:

- Only relations with direct textual support. `direct` means stated by the source;
  `inferred` must be labelled and never presented as verbatim fact.
- Co-occurrence, review paraphrase, and speculation are not direct evidence.
- Give stable `source_node_id` and `target_node_id`, especially when a label occurs
  in multiple samples or paragraphs. Both endpoints must belong to the edge's
  `source_id`; use conflict/alignment records instead of a one-paragraph
  cross-paper edge.
- State the applicable condition. If absent, preserve `condition_reported: false`
  and `condition: not reported`; do not borrow a condition from another paper.

Every edge independently carries the following, even when its endpoints cite the
same paragraph:

```json
{"id": "e-primary-1", "source_node_id": "n-method", "target_node_id": "n-sample",
 "type": "uses", "direction": "forward", "condition": "at 300 K",
 "source_id": "primary", "paragraph_id": "p8",
 "quote": "Method M uses Sample S at 300 K.", "evidence_strength": "direct"}
```

The exported edge also has `evidence: [{source_id, paragraph_id, quote, strength,
locator_type}]`. Quotes must be short (at most 320 characters) and verbatim in the
cited JATS paragraph. Invalid/missing evidence is rejected and audited; it is not
replaced with root metadata, `para-?`, a PDF page, or another paper's text.
