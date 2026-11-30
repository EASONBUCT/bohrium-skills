# Failure handling decision tree

Record failures in `result.json.uncertainty`, `change_log`, or `evidence_audit`;
produce the honest partial graph and continue. Never fabricate paper content,
nodes, edges, query results, scores, or tool logs.

## Corpus and metadata problems

- **Missing manifest/material** → use only existing readable evidence, state which
  source is missing, and mark the result partial when two papers are unavailable.
- **Root metadata confusion** → root DOI/title/authors are never a secondary-paper
  default. Use each paper's own manifest/material metadata; leave unknown fields
  blank.
- **Repeated paper formats** → duplicate DOI/hash manifest entries are grouped as
  representations of one source. Identical full text under two aliases is flagged
  as one paper, not independent cross-paper evidence.
- **Missing JATS paragraph ID** → do not invent `para-?` or `page 1`; the paragraph
  cannot support a substantive node/edge until its organizer ID is located.
- **Linearized formulas/sub-superscripts** → quote verbatim and consult publisher
  XML only for disambiguation. No image pixels, supplementary attachments, or
  underlying clinical/experimental values are supplied; do not infer them.

## Extraction and evidence problems

- **Entity absent from the cited text** → reject it; background knowledge is not an
  entity.
- **Missing/wrong/overlong quote or source/paragraph** → reject and audit the
  annotation. Never repair it with root metadata, the first paper, an endpoint's
  evidence, or an unrelated paragraph prefix.
- **Ambiguous repeated endpoint label** → reject the relation and request stable
  `source_node_id`/`target_node_id`; do not pick the first sample.
- **Cross-paper endpoints with one paragraph of evidence** → reject the edge and
  use an alignment/conflict record with independent evidence instead.
- **Co-occurrence, speculation, or review paraphrase** → exclude as a direct edge.
  The fallback requires both labels and a supported verb in one source sentence.
- **Direction unclear** → retain only if explicitly marked unknown and uncertain;
  do not guess a scientific direction.
- **Condition/value not reported** → keep `condition_reported: false`/`not reported`
  or missing numeric fields; never borrow from the other paper.

## Alignment and conflict problems

- **Alias ambiguity** → keep separate and add `non_merges`; do not guess-merge.
- **Instance/sample/dataset/condition/result merge request** → reject it and record
  the reason in `rejected_merges` and `non_merges`.
- **Conflicting relations** → keep both source-specific edges and a `conflicts`
  record; do not silently drop one or combine their conditions/numbers.

## Query problems

- Annotation `queries` are specifications, not answers. Supplied results/evidence
  are discarded; the runner executes against the final graph.
- **No match** → preserve `executed: true`, empty result arrays, and zero counts.
  Do not invent evidence. The overall status is partial unless at least three
  executed queries have actual results and evidence.
- **Unknown query type** → execute as an explicit empty result, then replace it with
  a supported `source_nodes`, `relations`, `neighbors`, `label`, or `shared_terms`
  specification. No hardcoded answer is accepted.

## Contract, export, and budget problems

- Retain every original `output_contract` field and `case_id` in `result.json`, with
  honest null/empty values for unfinished fields. Do not claim `complete` after
  rejected substantive evidence or missing two-paper/query requirements.
- Save `graph.json` first among deliverables, then editable `graph.graphml`,
  `nodes.csv`, `edges.csv`, `queries.json`, and `result.json`. All positions remain
  JATS paragraph IDs, not PDF pages.
- If time runs out, run the script on the best valid annotations already saved and
  deliver `status: partial` with explicit uncertainty and manual-review locations.
