# `nanopub/v3` field dictionary

Canonical output is UTF-8 JSON in `nanopubs.json`; the same nanopublication array
is embedded in `result.json`. This is a nanopublication-style evidence structure,
not signed RDF or a Trusty URI. The authoritative machine schema is
`assets/nanopub.schema.json` (JSON Schema Draft 07).

## Root

```json
{
  "schema": "nanopub/v3",
  "workflow_version": "3.0.0",
  "case_id": "SYNTHETIC-ONLY-20-001",
  "sources": [],
  "nanopublications": [],
  "stats": {"assertions": 0, "direct": 0, "inferred": 0, "needs_review_or_unsupported": 0},
  "validation": {"valid": true, "errors": [], "warnings": [], "assertions_checked": 0}
}
```

The example identifier is synthetic. `sources` is always an array, including for
one paper. `stats.assertions` must equal the array length. Empty exports are valid
serializations but do not imply a successful extraction.

## Assertion

Required fields:

| field | definition |
|---|---|
| `text` | One natural-language assertion that can independently be judged true/false within its qualifiers. |
| `subject` | Entity the claim is about; do not silently substitute a sample, comparator, or experimental agent. |
| `predicate` | Controlled relation below. `unmapped` is a review state, not a verified relation. |
| `predicate_verbatim` | Relation wording supplied/extracted before normalization. |
| `object` | Related entity, outcome, property, or value phrase. Do not pack a second independent claim here. |
| `qualifiers` | Conditions and scope without which the assertion would be broader or false. |
| `direction` | `subject_to_object`, or `symmetric` only for `associated_with` and `equals`. |
| `atomicity` | `atomic` or `compound`; compound records require review/splitting. |

Qualifier keys are `condition`, `scope`, `population`, `intervention`,
`comparator`, `metric`, `value`, `unit`, `time`, `setting`, `polarity`, and
`modality`. `polarity` is `affirmed|negated`; `modality` is
`observed|suggested|hypothesized`. Defaults in exported records are explicit;
when the source contains hedging or possible negation that was not retained, a
quality issue is added. Do not infer a numeric comparator or causal scope that
the paper did not state.

### Controlled relation vocabulary

| predicate | directional interpretation |
|---|---|
| `improves` | Subject improves on / outperforms object under the stated metric and comparator. |
| `reduces` | Subject decreases object; preserve baseline, unit, and condition when stated. |
| `increases` | Subject increases object; preserve baseline, unit, and condition when stated. |
| `uses` | Subject applies/employs object. |
| `measures` | Subject quantifies object. |
| `supports` | Subject provides evidence for object; not a causal synonym. |
| `contradicts` | Subject conflicts with object. |
| `equals` | Symmetric identity/equivalence within the stated scope. |
| `produces` | Subject yields object. |
| `causes` | Subject leads to object only when causality is stated or a labeled inference is justified. |
| `associated_with` | Symmetric association/correlation; never automatically causal. |
| `predicts` | Subject predicts object in the stated data/scope. |
| `requires` | Subject requires object. |
| `contains` | Container/source subject contains object. |
| `part_of` | Component subject belongs to whole object (opposite direction from `contains`). |
| `treats` | Treatment subject is stated to treat condition object; not automatically proof of efficacy. |
| `prevents` | Subject prevents object within the stated model/study. |
| `binds` | Subject binds object. |
| `inhibits` | Subject inhibits object. |
| `activates` | Subject activates object. |
| `evaluates` | Subject evaluates object. |
| `achieves` | Subject attains object/value under stated conditions. |
| `proposes` | Subject proposes object; this describes a proposal, not its validation. |
| `reports` | Subject reports object; do not upgrade a report to a demonstrated effect. |
| `has_property` | Subject has the property/description in object; avoid when a more specific relation applies. |
| `unmapped` | No adequate controlled mapping; always `needs_review`. |

Aliases normalize tense only where the mapping is meaning-preserving (for
example `reduced` → `reduces`). Passive `be + participle + by` is **not**
automatically reversed: it is marked `unmapped` plus
`possible-passive-direction`, so an agent must check the true agent and patient.

## Evidence

`evidence` is always an array. Multiple fragments are allowed only when each is
necessary and the collection is sufficient.

| field | definition |
|---|---|
| `quote` | Minimal sufficient source fragment. After verification it is the raw source substring, including original whitespace. |
| `location` | Structured locator, below. |
| `strength` | `direct`, `inferred`, or `unknown`. `unknown` forces review; it is not indirect evidence. |
| `rationale` | Why the fragment supports the assertion. Mandatory and specific for `inferred`; arithmetic/order/comparison steps must be explicit. |
| `verification` | `verified`, `verbatim`, match type/count, and normalization. Only exact or whitespace-only matching can verify a quote. |

Verified `location` fields:

- `source_file`: path relative to `/input` (never a guessed external location).
- `source_id`: copied from structured material when present; selects the matching manifest record in multi-paper input.
- `paragraph_id`: original structured ID or deterministic generated ID.
- `char_start`, `char_end`: zero-based, half-open offsets into the loaded
  paragraph, so `paragraph_text[char_start:char_end] == quote`.
- `page`, `section`, `figure`, `table`: copied only when present in structured
  input or a real PDF/form-feed boundary. No page is invented for ordinary text.

A wrong supplied location is not silently repaired by finding the quote
elsewhere. Multiple matches without a unique locator produce
`ambiguous-evidence-location`. Multi-sentence/whole-paragraph evidence produces a
minimality warning and requires review.

## Provenance / source

Every nanopublication embeds its paper record and `source_id`:

- `title`, `authors` (array), `year`, `version`, `doi`, `arxiv_id`, `pmid`, `url`;
- `data_source`, `source_files`, and `content_sha256` (per readable input file);
- `license`, `metadata_source`, and optional `source_path_hint` used to select a
  manifest record.

Values come from `corpus-manifest.json` or `case.json`. Unreported fields are
`未报告`; no external identifier is guessed. `source_id` is supplied or a stable
local hash and must not be represented as a DOI. With multiple manifest records,
evidence/source hints must select the correct paper; ambiguity produces a quality
issue rather than copying the first paper's metadata.

## Support, quality, confidence, publication info

- `support_status`: `direct` (all required evidence direct), `inferred` (at
  least one labeled inference with rationale), `needs_review`, `unsupported`, or
  `conflict`. Any quality issue downgrades an otherwise supported record to
  `needs_review` and confidence to `low`.
- `quality`: array of `{code, message}` giving reproducible reasons such as
  `possible-compound-assertion`, `quote-not-found-at-location`,
  `missing-inference-rationale`, or `uncontrolled-predicate`.
- `confidence`: `{level: high|medium|low, rationale}`. Confidence describes
  extraction/support fidelity, never scientific truth. Automatic text matching
  alone does not justify a claim of semantic correctness.
- `publication_info`: workflow `generated_by` and `workflow_version`. It does not
  impersonate the authors or assign a publication timestamp/license.
- `extraction_mode`: `agent_annotation`, `deterministic_fallback`, or `mixed`.

Exact duplicate assertion + qualifier + source records are merged; distinct
quotes/locations are retained. IDs are sequential (`np-0001`…) and the
`identifier` is a stable SHA-256-derived `urn:np:…` local identifier, not a
resolvable signed nanopublication URI.

## `result.json` contract

`result.json` preserves the original `output_contract` object and actual
`case_id`, supplies known field aliases (`nanopublications`, `assertions`,
`evidence`, `sources`, `status`, `uncertainty`, `change_log`, etc.), and embeds
validation. Both direct field mappings and JSON-Schema-style `properties` plus
`required` are recognized. Unknown contract keys remain present with `null` or a
type-compatible empty array/object, are listed in `missing_output_contract_fields`,
and force `partial`. This is deliberate: a missing requested field must not be
filled with a plausible but unverified value.
