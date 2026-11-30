# Failure handling decision tree

Deliver every usable artifact, record the failure at the closest stable anchor,
and keep `status: partial`. Never fabricate a translation, terminology rendering,
source location, tool result, score, or successful check.

## Input and extraction problems

- **`task.md` is not a paper** → use it only for the task and `output_contract`.
  It is excluded from text fallback and rejected as `--source-text`.
- **No usable source / empty source / missing `case.json`** → write the partial
  JSON/Markdown/CSV artifacts and a specific `failed_checks` reason. Do not use the
  task prose as substitute scientific content.
- **No text layer (scanned PDF)** → the script reports missing/failed `pdftotext`.
  Use the environment's OCR/render tools if available, save actual recognized text
  as `/app/work/ocr.txt`, and rerun. The source method then identifies agent-supplied
  OCR and emits an OCR fidelity warning. Do not guess unreadable values.
- **PDF extraction fails and OCR is unavailable** → keep the partial result with the
  extraction error and selected PDF path. An old `extracted.txt` is not reused after
  a failed extraction.
- **Formula/table is an image** → retain its source locator, translate only readable
  surrounding text, and add `unclear` with `para_id`; do not reconstruct pixels into
  facts. Multi-column reading order that cannot be established also belongs here.
- **Several possible source files** → prefer the case-declared source, then the
  deterministic structured/PDF/text selection. Review `sources.selected` and
  `candidates_not_selected`; use `--source-text` only for a real plain-text/OCR
  rendition, not for task instructions.
- **Reference list unparseable or language-mixed source** → translate the readable
  source-language material, preserve other-language/citation text as appropriate,
  and flag the unresolved anchors.

## Annotation and terminology problems

- **Malformed/missing `annotations.json`** → no translations are invented. The
  result is partial, all affected segments remain listed, and editable partial
  artifacts are still written.
- **Stale `source_fingerprint`** → translations are not applied. Regenerate the
  source ledger and retranslate changed anchors.
- **Duplicate annotation ID** → neither conflicting value is applied (no
  last-write-wins). Remove duplicates and rerun. Orphan paragraph/sentence IDs are
  errors; map them back to the ledger rather than dropping source paragraphs.
- **Source-provided duplicate IDs** → the loader retains both and assigns `~2`, etc.
  Translate each assigned ID; identical text is still not deduplicated.
- **Term rendering uncertain** → use a clearly provisional single rendering and add
  `unclear`, or leave the supplied target empty so `unresolved` blocks completion.
  Never alternate renderings silently.
- **Sentence alignment mismatch** → the paragraph translation is retained once and
  source sentence anchors remain visible. Fill every `sentence_id` and rerun; do not
  copy the full paragraph translation into every sentence.

## Verification and budget problems

- **Missing or extra number/unit/formula/citation/cue** → inspect `missing` and
  `extra`, correct the translation, and rerun. Setting a semantic review to `true`
  does not override a deterministic mismatch.
- **Failed semantic review** → correct the relation or flag `unclear`; do not change
  the recorded failure to obtain a complete status.
- **Unknown nested `output_contract` field** → populate it with an honest value if
  its semantics are clear. Otherwise the script writes `null`, records the exact
  contract path in `unpopulated_contract_fields`, and keeps partial status.
- **Time/budget pressure** → always run `--prepare` first to save a partial result.
  Translate in ledger batches and save `annotations.json` after each batch. A final
  run writes all currently usable outputs and precise untranslated IDs. Partial,
  checkable work is preferable to a rushed but unmarked omission.
- **Unexpected internal exception** → the entry point attempts a minimal partial
  `result.json` with the exception type/message and absolute runtime command, then
  exits non-zero. No scientific content is added by this fallback.
