# Failure handling decision tree

For each failure, record it in `result.json.uncertainty`, `errors`, `notes`, or an
audit; produce what is honestly available and continue with other inputs. Never
fabricate text, a tool result, OCR confidence, or a log.

## PDF-level problems

- **Encrypted/password-protected** → use a password only if the case supplies it;
  otherwise return `status: partial` and the tool error.
- **No usable text layer** → first validate optional `WORK/ocr_pages.json` from a
  real agent/tool OCR pass. If absent, try `pdftoppm` + `tesseract` when both are
  installed. OCR text is always marked for character-level review.
- **Invalid OCR override** → report invalid JSON, missing/empty text, invalid or
  duplicate pages, out-of-range pages, or ambiguous multi-PDF source. Tesseract
  may still be used if actually available; otherwise the result is partial.
- **Incomplete OCR override** → retain supplied pages at their real one-based
  numbers, leave missing pages blank, list `missing_pages`, and return partial.
  If the physical page count cannot be inferred, coverage is explicitly
  unverified and the result is partial.
- **Corrupt PDF/tool failure** → retain the actual error; do not substitute
  `task.md` or any other instruction file for paper content.
- **Duplicate PDF names** → discovery uses full input-relative paths, not a
  basename dictionary; same-named files in separate directories both run.

## Layout problems

- **Likely multi-column prose** → inspect `reading_order_audit` evidence and its
  uncertainty. Normal pdftotext order is retained; the layout audit alone does
  not prove or repair order.
- **Header/footer candidate** → repeated short text is marked for review rather
  than silently included in the editable body.
- **Cross-page table** → merge only with the caption/number/width plus continued
  or repeated-header evidence documented in `table-extraction.md`.
- **Merged header** → emit paths/spans only for confident two-row geometry;
  otherwise preserve original rows and record unresolved uncertainty.
- **Image-only table** → without real OCR text, no cells can be reconstructed.

## Content problems

- **Formula glyphs, Greek letters or numbers are illegible** → preserve actual
  extracted glyphs and record uncertainty; never re-round or infer content.
- **No PDF or eligible non-task text input** → return partial with empty parse
  outputs and an explicit uncertainty.

## Budget problems

The parser writes deterministic artifacts without model calls. If an agent runs
out of review time, keep the partial parse and state that OCR, reading order or
header geometry remains unreviewed; do not claim verification that did not run.
