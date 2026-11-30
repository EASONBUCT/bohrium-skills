---
name: kg-builder
description: Build a queryable, evidence-bound graph from the two real papers in the revised JATS input, with source-specific metadata and entities, direct typed relations, conservative alias/non-merge decisions, conflicts, editable exports, and at least three actually executed evidence-backed queries. Use for scientific entity/relation extraction and cross-paper alignment. Do not use for PDF-only parsing, notes, slides, or reference renumbering.
---

# Two independent papers → evidence-bound knowledge graph

The installed skill root is **`/skills/weekly-skill`**. Work under `/app/work`
and deliver under `/app/output`. A `paragraph_id` is the organizer's **JATS
paragraph ID, not a PDF page**. This package has no PDF pages: never invent
`page 1`, rename a JATS ID as a page, or infer missing figures/supplements/data.

## Non-negotiable two-paper rules

1. Read `/input/case.json`, `/input/task.md`, `corpus-manifest.json`,
   `material.json`, `primary-material.json`, and `secondary-material.json`.
   Consult `secondary-publisher.xml` only to check linearized formulas and source
   wording. Actual files, not domain labels, are the evidence.
2. Read both papers. The root `case.json` DOI/title/authors describe only the
   first paper where applicable. **Never copy root or primary metadata to the
   secondary paper.** Use each paper's own manifest/material record.
3. Repeated JSON/Markdown/XML representations of one DOI/hash are one paper, not
   two. Shared generic terminology is not proof that two papers used the same
   physical sample, model instance, dataset, condition, or numeric result.
4. Keep different samples, conditions, experiments, and numbers in separate
   scoped nodes/edges. Never average, concatenate, or otherwise combine them into
   a cross-paper conclusion. Preserve `not reported` and source-internal conflict.
5. Every substantive node **and every edge** needs its own independent
   `source_id + paragraph_id + quote`. The quote is a short (at most 320
   characters) verbatim contiguous span from that exact source paragraph. Do not
   cite a root record, a different paper, or only an endpoint's evidence.

## Build semantic annotations first

Read the actual paragraphs, then write `/app/work/annotations.json` early and
improve it. Use stable IDs so repeated labels cannot be wired to the wrong
sample. The following is a **SYNTHETIC INTERFACE EXAMPLE — NOT AN OFFICIAL CASE,
FORMAL TEST RESULT, OR PRECOMPUTED ANSWER**:

```json
{
  "nodes": [
    {"id": "p-method-a", "label": "Method A", "surface": "Method A",
     "type": "method", "granularity": "concept", "source_id": "primary",
     "paragraph_id": "p1", "quote": "Method A uses Sample X under Condition P."},
    {"id": "p-sample-x", "label": "Sample X", "surface": "Sample X",
     "type": "material", "granularity": "sample", "sample_id": "sample-x-p",
     "condition": "Condition P", "source_id": "primary", "paragraph_id": "p1",
     "quote": "Sample X under Condition P"},
    {"id": "s-method-a", "label": "Method A", "surface": "Method A",
     "type": "method", "granularity": "model_instance",
     "model_instance_id": "trained-secondary-a", "condition": "Condition Q",
     "source_id": "secondary", "paragraph_id": "s1",
     "quote": "Method A uses Sample Y under Condition Q and scored 0.9."},
    {"id": "s-sample-y", "label": "Sample Y", "surface": "Sample Y",
     "type": "material", "granularity": "sample", "sample_id": "sample-y-s",
     "condition": "Condition Q", "numeric_result": {"score": 0.9},
     "source_id": "secondary", "paragraph_id": "s1",
     "quote": "Sample Y under Condition Q and scored 0.9"}
  ],
  "relations": [
    {"id": "p-use", "source_node_id": "p-method-a", "target_node_id": "p-sample-x",
     "type": "uses", "direction": "forward", "condition": "Condition P",
     "source_id": "primary", "paragraph_id": "p1",
     "quote": "Method A uses Sample X under Condition P.",
     "evidence_strength": "direct"},
    {"id": "s-use", "source_node_id": "s-method-a", "target_node_id": "s-sample-y",
     "type": "uses", "direction": "forward", "condition": "Condition Q",
     "numeric_result": {"score": 0.9}, "source_id": "secondary",
     "paragraph_id": "s1", "quote": "Method A uses Sample Y under Condition Q and scored 0.9.",
     "evidence_strength": "direct"}
  ],
  "merges": [],
  "non_merges": [
    {"kind": "same-name-different-object", "nodes": ["p-method-a", "s-method-a"],
     "reason": "Concept name is shared, but the secondary is a separately trained instance under another condition."}
  ],
  "conflicts": [],
  "queries": [
    {"query_type": "neighbors", "node_id": "p-method-a",
     "query": "What does Method A use in the primary paper, under which condition?"},
    {"query_type": "relations", "source_id": "secondary",
     "query": "Which directly evidenced relations are reported in the secondary paper?"},
    {"query_type": "shared_terms",
     "query": "Which shared terms are only cross-paper alignment candidates?"}
  ]
}
```

Use types such as `researcher|material|method|task|metric|conclusion`; `entity`
or `term` is acceptable only when the source does not support a narrower type.
A node `surface` must occur in its cited paragraph. Prefer an exact source span
as the label too. Relation direction and type must follow the text. Do not turn
co-occurrence, speculation, or a review attribution into direct evidence.
For genuinely unreported conditions use an empty/`not reported` condition; never
fill one from another paper.

### Conservative alignment records

Keep `merges` empty unless positive identity evidence exists. A valid merge uses
concept-level members of one type, a justification, and independent evidence in
**each** source:

```json
{"kind": "abbreviation", "canonical": "long short-term memory",
 "reason": "Both papers explicitly define LSTM as the same method concept.",
 "members": [{"node_id": "p-lstm-concept"}, {"node_id": "s-lstm-concept"}],
 "evidence": [
   {"source_id": "primary", "paragraph_id": "p2", "quote": "long short-term memory (LSTM)"},
   {"source_id": "secondary", "paragraph_id": "s2", "quote": "long short-term memory (LSTM)"}
 ]}
```

This second JSON is also a **synthetic schema example, not an official result**.
`alias|abbreviation|same-identifier|explicit-identity` are acceptable merge kinds.
The runner rejects merges of samples/instances/datasets/results, conflicting
conditions or values, ambiguous members, and same-paper formats masquerading as
cross-paper evidence. Rejections become explicit non-merges. Record same-name
objects and unresolved aliases in `non_merges`; record contradictory reported
claims in `conflicts`, retaining both original edges and their separate evidence.

## Execute and inspect

Run exactly this absolute entry point:

```bash
python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
```

`queries` in annotations are **query specifications only**. The script executes
them against the constructed graph and discards any supplied result/evidence.
It also runs per-source inventories, a relation query, and a shared-term candidate
query. Verify that at least three queries have `executed: true`, non-empty results,
and quote evidence; inspect empty results honestly rather than inventing answers.

Before finishing, inspect `/app/output/graph.json` and `result.json`:

- both independent papers have their own metadata, nodes and relations;
- every quote occurs in its cited source paragraph and every endpoint resolves
  in that same paper (use explicit IDs when labels repeat);
- `merges`, `rejected_merges`, `non_merges`, `conflicts`, uncertainty and change
  records are present, with no combined sample/condition/numeric conclusion;
- at least three actual queries contain result subgraphs plus source-specific
  `source_id + paragraph_id + quote` evidence;
- every original `case.json.output_contract` field and `case_id` is present in
  `result.json`. A rejected annotation or missing requirement means `partial`,
  not a false `complete` claim.

## Outputs

- `graph.json`: full editable semantic graph, papers, independent evidence,
  queries/subgraphs, applied and rejected merges, non-merges, conflicts and audit.
- `graph.graphml`: editable directed graph for yEd/Gephi/Cytoscape-compatible tools.
- `nodes.csv` and `edges.csv`: editable tables retaining JSON evidence fields.
- `queries.json`: actually executed query records and evidence.
- `result.json`: all original output-contract fields plus case/status/sources,
  uncertainty, changes, graph, queries, alignment decisions and artifact paths.

The deterministic extractor is only a fallback; agent-curated semantic nodes and
relations are required for a rich result. The exporter never converts mere
co-occurrence into an edge. If evidence is absent or invalid, save the honest
partial graph and identify the manual review location.

## Reusable resources

- `references/entity-relation-schema.md`: node/edge/scope/evidence fields.
- `references/alignment-rules.md`: positive merges, non-merges and conflicts.
- `references/exception-handling.md`: partial-output and failure decisions.
- `assets/graph.schema.json`: graph serialization schema.
- `tests/test_two_papers.py`: synthetic regression tests for root metadata leakage,
  repeated formats, false merges, invalid evidence, editable exports and real query
  execution. These are not official cases or prepared answers.
