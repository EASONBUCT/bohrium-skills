# Failure handling decision tree

For each failure, record it in `result.json.uncertainty` or `change_log`, produce what is honestly available, and continue. Never fabricate a missing file, tool, number, or log.

## Paper unreadable

- **PDF encrypted / password-protected** → try `pdftotext -upw` only if a password is given in the case; otherwise record "encrypted, cannot extract" and produce a partial deck from the abstract/metadata if any.
- **Scanned PDF (no text layer)** → run OCR; if OCR output is low-confidence, mark pages `uncertainty: "ocr, low confidence"`.
- **Corrupt PDF** → record the tool error; do not guess content.

## Content-level problems

- **Equation is an image / formula lost** → keep the verbatim image or the paper's LaTeX as-is; mark `uncertainty: "equation reproduced verbatim from image"`.
- **Figure number in text ≠ figure in file** → trust the figure's own caption page; record the mismatch.
- **Ambiguous/illegible number** → mark `uncertainty`, do not re-round or infer.

## Template problems

- **Placeholder insufficient / wrong type** → use the master's blank layout and add minimal text boxes; preserve theme.
- **Fonts missing** → run font-discovery; substitute a coverage-complete sans/serif; record the change.
- **Starting deck given** → edit the given deck; do not start from a blank template.

## Output problems

- **Slide count exceeded** → revise the outline by cutting weak support pages while retaining question/approach/key results/conclusion/limitations and one claim per page. The builder rejects over-cap outlines (and over-cap starting-deck totals) with `slide_count_exceeded`; it never silently truncates the deck while leaving a longer evidence map.
- **Rendering fails (no PDF/PNG)** → keep the editable source deck; record the renderer error; mark previews `missing`.
- **python-pptx unavailable with no supplied master** → the standalone stdlib writer may produce a text/notes-only deck and must report omitted images and unchecked density.
- **python-pptx unavailable or failing with a supplied template/starting deck** → do **not** substitute a generic deck. Keep the outline/evidence/build failure report and mark the deck missing/failed; preserving the organizer's master is mandatory.
- **Render tools unavailable** → `render_report.json` records `skipped`/`failed`, no PDF/PNG paths are claimed, and `write_result.py` forces `status: partial`.

## Budget problems

- Save the outline JSON and `evidence_map.json` first (cheap). Then build the deck. Then render. If time runs out, submit the outline + evidence map as a partial result with an explicit `status: partial`.
