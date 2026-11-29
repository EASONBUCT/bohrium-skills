# Multi-column reading-order audit

The body pass runs normal `pdftotext`, which avoids the same-physical-line column
joining caused by using `-layout` for prose. The layout pass is retained only for
tables and for an independent multi-column audit.

## Detection and evidence

`audit_reading_order` looks for repeated lines with substantive prose on both
sides of a compatible wide gutter. Numeric table-like rows do not count as prose
evidence. A detected page receives a `reading_order_audit` record with:

- input-relative source and physical PDF page;
- layout line numbers, gutter character positions, and left/right excerpts;
- `multi_column_detected: true`;
- the retained reading-order method and an explicit uncertainty.

This is an audit, not proof that every block is correctly ordered. Character
positions in layout text are not PDF bounding boxes. Inspect the rendered page
before making or claiming a manual correction; do not silently interleave or
reorder columns from the layout text.

## Header/footer

Short paragraph text repeated on at least two pages is marked `header_footer`
after normalization of digits. It remains in `parsed.json` for review and is
omitted from `document.md`. A one-page running header may not be detected and
must be checked against the page render.

## OCR pages

Agent/tool or tesseract OCR has character-level uncertainty. OCR output does not
acquire reliable multi-column ordering merely because text was recognized. A
missing/failed OCR page is partial and must not be filled from task instructions
or surrounding prose.
