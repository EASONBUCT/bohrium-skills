# Failure handling and manual takeover

Fail closed, keep whatever is honestly available, and record the failure in
`result.json.uncertainty`, per-assertion `quality`, or `change_log`. Never replace
a failure with an invented assertion, quote, source, score, identifier, or tool
log. `result.json` is written as `partial` before extraction so an unexpected
failure still leaves a parseable handoff.

## Document/material failures

| condition | behavior and takeover |
|---|---|
| No readable material | `status: unable_to_determine`, empty nanopublication array, explicit uncertainty. This is not a negative scientific finding. |
| PDF tool unavailable, encrypted/inaccessible PDF, or extraction error | Record the actual failure class and affected path. Continue with other readable material; if some assertions remain usable, status is `partial`. |
| Scanned PDF / no text layer | Record `No text layer detected`; do not guess content. If the platform provides OCR, inspect page images and OCR output manually. Only bind quotes to text actually loaded from the case material; unverifiable OCR assertions remain unsupported/partial. |
| Two-column order or line ordering appears wrong | Do not silently repair the quote. Use a rendered page to establish reading order and exact page; otherwise mark the affected assertion `needs_review`. |
| Figure/table evidence | Record the real figure/table number and caption location when available. Do not reconstruct unreadable values from an image. Cross-caption assertions need all necessary fragments and may remain `needs_review`. |
| Very long paper / budget exhaustion | Prioritize the sections requested by the task, save the partial JSON, and list uncovered sections in `uncertainty`. Do not claim complete coverage. |
| Malformed JSON candidate | Continue to other material and record that no paragraph text was found; do not treat arbitrary metadata JSON as paper paragraphs. |

The bundled script uses `pdftotext` when available. OCR, image rendering, and
column repair are agent/platform operations, not silently claimed capabilities of
the script.

## Assertion and evidence failures

| condition | required handling |
|---|---|
| Compound/coordinated/causal assertion | Split only into independently checkable statements with the correct subject and shared qualifiers. If that cannot be done safely, keep `compound` + `needs_review`. |
| Too broad / qualifier dropped | Restore condition, scope, population, comparator, unit, time, polarity, or modality. If the scope cannot be established, do not emit a complete claim. |
| Passive or unclear direction | Check agent and patient against the quote. The script flags `be + participle + by`; it never auto-reverses. |
| Relation outside controlled vocabulary | Use `unmapped`, retain `predicate_verbatim`, and review. Do not choose `causes` merely because no other relation fits. |
| Missing quote | `unsupported` with `missing-evidence-quote`; assertion text is not copied into evidence. |
| Quote not in material | `quote-not-found` and `unsupported`; check the real text rather than asking the model to invent a closer quote. |
| Quote absent at supplied location | `quote-not-found-at-location`; do not relocate silently even if the quote occurs elsewhere. |
| Repeated/ambiguous quote | Add source/page/paragraph/character locator; otherwise `ambiguous-evidence-location`. |
| Multi-sentence or whole-paragraph quote | Verify that every sentence is necessary. Trim to the shortest sufficient contiguous source text; unresolved minimality keeps the record in review. |
| Direct/inferred status missing | `unknown` strength and `needs_review`. |
| Inference rationale missing | `missing-inference-rationale`; internal validation reports an error because an inference must be reproducible. |
| Evidence conflicts with assertion | Preserve raw evidence, mark `conflict`, and explain; never silently edit either side. |
| Hedging or negation not retained | Restore `modality`/`polarity`; otherwise the quality warning forces review. |

## Source/provenance failures

- Missing title/authors/year/version/DOI/other external ID → `未报告` plus an
  uncertainty entry. Never guess or “complete” metadata from a similar paper.
- Multiple manifest records → select using explicit `source_id` or actual
  evidence path. If selection is ambiguous, mark `missing-source` /
  `multiple-source-match`; do not copy the first paper's metadata onto another.
- One assertion supported by multiple papers → split by paper. The script flags
  `multiple-evidence-sources` rather than presenting mixed provenance as one
  chain.
- OCR-derived or manually transcribed metadata must be identified as such by the
  agent in `uncertainty`; content hashes are included only for files actually
  readable by the script.

## Contract and validation failures

- `case_id` comes only from `case.json`; if absent it is `null` and uncertainty
  says so. Do not substitute a filename or made-up case number.
- Every requested `output_contract` field is retained, including fields inside a
  JSON-Schema-style `properties`/`required` contract. Known aliases receive real
  outputs; unknown keys stay `null` or type-empty (`[]`/`{}`), appear in
  `missing_output_contract_fields`, and force `partial`.
- `validation_report.json.errors` means the serialization/invariant contract did
  not pass. Keep the JSON for diagnosis, set `partial`, repair the identified
  field, and rerun. The normal run exits `2` on internal validation failure;
  `--validate-only` exits `1` for an invalid existing file.
- Unexpected exceptions produce `result.json.status: partial` with the exception
  class/message and no fabricated results. The handoff location is `/app/output`;
  the agent should report the failure rather than claiming completion.
