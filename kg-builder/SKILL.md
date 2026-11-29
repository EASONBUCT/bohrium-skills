---
name: kg-builder
description: Build a queryable, evidence-bound graph from the two real papers in the JATS-style input, with source-specific entities, direct typed relations, alias/merge decisions, conflicts, and at least three evidence-backed queries. Use for scientific entity/relation extraction and cross-paper alignment. Do not use for PDF-only parsing, notes, slides, or reference renumbering.
---

# Two papers → evidence-bound knowledge graph

The installed skill is at `/skills/weekly-skill`. Positions are JATS
`paragraph_id` values, never invented PDF page numbers.

## Required procedure

1. Read `/input/case.json`, `/input/task.md`, `corpus-manifest.json`,
   `material.json`, `primary-material.json`, `secondary-material.json`, and the
   publisher XML when needed for inline formulas. Keep the two papers' identities,
   samples, conditions and conclusions separate.
2. Read both papers and write `/app/work/annotations.json` with the semantic graph:
   ```json
   {"nodes":[{"label":"...","type":"material|method|task|metric|conclusion|researcher",
     "source_id":"...","paragraph_id":"...","quote":"verbatim span"}],
    "relations":[{"source":"...","target":"...","type":"uses|compares|supports|contradicts|...",
     "direction":"forward","condition":"...","source_id":"...","paragraph_id":"...",
     "quote":"direct supporting span","evidence_strength":"direct"}],
    "merges":[{"term":"...","canonical":"...","reason":"...","source_id":"..."}],
    "conflicts":[{"term":"...","reason":"distinct samples/conditions/objects; do not merge"}]}
   ```
   Every relation must have direct textual support. Co-occurrence, speculation and
   review attributions are not direct relations. Do not merge same-named physical
   samples, model instances, datasets or conditions across papers without evidence.
3. Run:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
4. Inspect `graph.json` and `result.json`: every node/edge has its own
   `source_id + paragraph_id + quote`, relation endpoints resolve within the
   correct source, merge/conflict decisions are preserved, and at least three
   actual queries return nodes and evidence. Empty or unsupported edges must not
   be hidden behind a `complete` claim.

## Outputs

- `graph.json`: papers, nodes, typed/directed edges, queries, merges, conflicts,
  and counts.
- `result.json`: every original `output_contract` field plus `case_id`, status,
  sources, uncertainty, change log, graph, queries and alignment decisions.

## Verification and limits

- The deterministic verb extractor is only a fallback; agent-curated semantic
  nodes/relations are required for a rich result.
- The exporter never turns mere co-occurrence into a relation. If no direct
  relation is found, the empty edge set and uncertainty are reported honestly.
- Shared generic terminology is a candidate alignment, not proof of identity.

## Reusable resources

`references/` contains the entity/relation schema, alignment rules and exceptions;
`assets/graph.schema.json` documents graph serialization.
