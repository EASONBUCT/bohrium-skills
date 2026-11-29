---
name: pdf-parser
description: Extract a real PDF into reading-ordered, page-anchored structure with title, authors, abstract, section hierarchy, verbatim paragraphs, captions, formulas, references, header/footer candidates, and table row/cell data. Use for PDF text extraction, multi-column reading order, structural parsing, table extraction, or OCR fallback. Do not use for semantic summarization or graph construction.
---

# PDF → verifiable structure + editable document

The installed skill is at `/skills/weekly-skill`. The parser performs the real
extraction; do not replace its output with a manually paraphrased article.

## Required procedure

1. Read `/input/case.json` and `/input/task.md` for the requested structures and
   every `output_contract` field. Locate the actual PDF under `/input`.
2. Run:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
   The script uses a normal `pdftotext` reading-order pass for prose and a second
   `-layout` pass only for table cells. A same-page table is replaced rather than
   duplicated; otherwise the layout table is inserted beside its caption. This
   avoids joining left/right columns on the same physical line. Real PDF page
   numbers are retained, and case-supplied title/authors/affiliations take
   precedence over fragile first-page guesses.
3. Inspect `document.md`, `parsed.json`, and `result.json`. Check title/authors/
   abstract, section hierarchy, reading order, captions, formula/reference blocks,
   and table `rows`. Short text repeated across pages is marked as a
   `header_footer` candidate rather than silently mixed into the body.
4. For an empty extraction or a scanned PDF, use the declared PDF rendering/OCR
   tools, record OCR uncertainty, and rerun with the real derived text if the case
   permits. Never invent text, table cells, formula symbols or page positions.

## Outputs

- `document.md`: editable reading-order document with Markdown tables.
- `parsed.json`: metadata, section tree, figures/tables/formulas/references,
  page-anchored blocks, table rows and extraction statistics/errors.
- `result.json`: every original `output_contract` field plus `case_id`, status,
  sources, uncertainty, change log, extraction method and full parse result.

## Verification and limits

- Body prose and table geometry come from separate extraction passes; do not
  append duplicate layout prose.
- Formula and table recognition are structural; the skill does not infer their
  scientific meaning. Unreadable cells remain uncertain.
- Encrypted files, absent text layers, OCR uncertainty and failed tools are
  reported explicitly with `status: partial` where appropriate.

## Reusable resources

`references/` documents reading order, structure, tables and exceptions;
`assets/output.schema.json` describes the machine-readable parse.
