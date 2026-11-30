---
name: pdf-parser
description: Extract a real PDF into reading-ordered, page-anchored structure with title, authors, abstract, section hierarchy, verbatim paragraphs, captions, formulas, references, header/footer candidates, and table row/cell data. Use for PDF text extraction, multi-column reading-order audit, conservative cross-page table reconstruction, merged-header extraction, or OCR fallback. Do not use for semantic summarization or graph construction.
---

# PDF → verifiable structure + editable document

The installed skill is at `/skills/weekly-skill`. The parser performs real
extraction from the supplied PDF; do not replace its output with a manually
paraphrased article. It uses only the Python standard library plus the existing
`pdftotext`, `pdftoppm`, and `tesseract` executables.

## Required procedure

1. Read `/input/case.json` and `/input/task.md` for the requested structures and
   every `output_contract` field. Locate actual PDFs under `/input`. These task
   files define the request; **neither root nor nested `task.md` is paper
   content**.
2. Run:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
   Discovery keeps input-relative paths, so same-named PDFs in different
   directories are all parsed. A normal `pdftotext` reading-order pass supplies
   prose and a second `-layout` pass supplies table geometry. A same-page table
   is replaced rather than duplicated. Real PDF page numbers and case-supplied
   metadata are retained.
3. Inspect `document.md`, `parsed.json`, and `result.json`. Check title/authors/
   abstract, section hierarchy, captions, formula/reference blocks, table `rows`,
   `reading_order_audit`, `ocr_audit`, `character_fidelity_audit`, errors, and
   uncertainty. Short text repeated across pages is marked `header_footer`, not
   silently mixed into body.
4. Never invent text, table cells, header spans, formula symbols, OCR confidence,
   or page positions. Preserve an empty or partial result when the evidence does
   not support more.

## Scanned PDFs and real agent/tool OCR

With no usable text layer, the script first checks
`/app/work/ocr_pages.json` (equivalently, `WORK/ocr_pages.json` for a custom
`--work`). This is an override for **real text already recognized by an available
agent or OCR tool**, not an answer layer. If it is absent, the script attempts
OCR only when both `pdftoppm` and `tesseract` are available.

If tesseract is unavailable, render pages with `pdftoppm` when available, inspect
those actual pages with an available vision/OCR capability, and write:

```json
{
  "pages": [
    {"page": 1, "text": "Verbatim OCR text for physical PDF page 1"},
    {"page": 2, "text": "Verbatim OCR text for physical PDF page 2"}
  ]
}
```

Then rerun the same parser command. A top-level list of the same page objects is
also accepted. With multiple PDFs, every record (or the top-level object) must
include `source` (or `file`/`pdf`) set to the input-relative PDF path; this avoids
applying one scan's OCR to another. Page numbers are one-based and unique, text
must be a non-empty string, and pages beyond the inferred PDF page count are
rejected. Missing pages stay blank rather than shifting subsequent text to the
wrong page.

Every OCR block is marked for character-level review. `ocr_audit` records the
method, source, supplied/expected/missing pages, and uncertainty. Missing or
unverifiable page coverage, malformed overrides without successful tesseract
fallback, unavailable OCR, and failed OCR produce `status: partial` with an
explicit error. A complete set of OCR pages may be `complete`, but its OCR
uncertainty remains visible. Do not copy `/input/task.md` into `ocr_pages.json`.

## Cross-page tables and merged headers

A table is merged across a page boundary only when all of these hold:

- the fragments are on consecutive pages of the same PDF;
- both have immediately governing captions with the same explicit table number;
- their reconstructed column counts agree; and
- the later caption says `continued`/`cont'd`/`续表` **or** the first header row is
  identical after whitespace/case normalization.

Thus identical headers alone do not merge `Table 1` with `Table 2`. A confirmed
repeated header is emitted once. The merged `table_data` entry retains `page`
(first page), `pages`, and `continuation_provenance`: original fragment block IDs,
page numbers, row ranges, caption IDs/text, and the evidence used for the merge.
Continuation captions remain inspectable in `blocks`.

For a confidently aligned two-row layout header, `table_data` adds `header_rows`,
`header_confidence: high`, `merged_headers` (text, start/end column, colspan), and
`column_paths`. Original `rows` are not padded, repeated, or rewritten. If a
possible merged header cannot be aligned confidently, the entry instead has
`header_confidence: unresolved` and an explicit `uncertainty`; no spanning cells
are invented.

## Formula and special-character fidelity

`character_fidelity_audit` includes every formula and any other block containing
U+FFFD, an unexpected control code point, or a private-use glyph. Each record
retains the exact extracted text, source, physical page, block ID, explicit
formula number when present, and zero-based Unicode offsets/code points for
suspect characters. `review_required` also marks the block, adds an anchored
error, and makes the result `partial`; the glyph is preserved rather than
replaced by a guess. `no_suspect_unicode_detected` is only a code-point screen,
not proof of correct PDF font mapping or rendered appearance.

## Reading-order audit and outputs

`reading_order_audit` reports pages where the independent layout pass finds
repeated prose on both sides of a compatible wide gutter. It includes page,
source, line/boundary evidence, and an uncertainty stating that detection does
not prove reading order. The normal `pdftotext` order is retained; inspect the
rendered page before claiming any further correction.

- `document.md`: editable reading-order document with Markdown tables.
- `parsed.json`: metadata, section tree, figures/tables/formulas/references,
  page/block anchors, `table_data`, extraction statistics, reading-order/OCR/
  character-fidelity audits, errors, and notes.
- `result.json`: every original `output_contract` field plus `case_id`, status,
  sources, uncertainty, change log, extraction method, blocks, and audits.

## Verification and limits

Formula and table recognition are structural, not scientific interpretation.
Unreadable cells and OCR glyphs remain uncertain. Encrypted/corrupt files, failed
tools, absent text layers, and incomplete OCR are reported honestly. Run the
standard-library regression suite with:

```bash
python -m py_compile /skills/weekly-skill/scripts/run.py
python -m unittest discover -s /skills/weekly-skill/tests -v
```

The tests cover duplicate PDF names, OCR override/failure and page validation,
formula replacement-glyph fidelity and clean-formula controls, the synthetic
two-column Method/A/B/C table regression, conservative continued table merging
and non-merging, merged-header paths, and multi-column audit.

## Minimal synthetic example (illustrative, not a formal case)

Place a one-page text PDF containing `1 Introduction`, one paragraph, and a
three-row numeric table under `/input`, then run the command above. The expected
artifacts are `document.md`, `parsed.json`, and `result.json`; the table has a
`rows` array and every block has a real page and block ID. A blank image-only PDF
without OCR tools or valid `ocr_pages.json` instead returns `partial` with an OCR
uncertainty and never substitutes task instructions.
