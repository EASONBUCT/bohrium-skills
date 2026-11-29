# Table extraction and reconstruction

`scripts/run.py` uses a separate `pdftotext -layout` pass for table geometry. It
splits aligned rows on wide gutters and numeric cell boundaries, replaces a
same-page reading-pass table instead of duplicating it, and otherwise inserts the
layout table beside its caption. The original reconstructed `rows` remain the
source of the Markdown and JSON table output.

## Cross-page continuation

`merge_continued_tables` is deliberately conservative. It requires consecutive
pages in one PDF, immediately governing captions with the same explicit table
number, equal reconstructed column counts, and either:

- a later caption containing an explicit continuation marker (`continued`,
  `cont'd`, `续表`, etc.); or
- an identical repeated header after whitespace/case normalization.

A repeated header is emitted once. `continuation_provenance` records each
fragment's original block ID, page, row range and caption, plus continued-caption,
matching-caption and repeated-header evidence. Different table numbers, missing
captions, incompatible widths and non-adjacent pages are not merged.

## Merged/multi-level headers

When two leading rows and at least two data rows have compatible widths,
`detect_merged_header` aligns the actual layout-line cell positions. It emits a
header only if every parent has child columns, at least one parent spans multiple
columns, and parent centers agree with the proposed child groups. The
`table_data` representation contains:

- `header_rows: 2` and `header_confidence: high`;
- `merged_headers`: parent text, zero-based start/end columns and colspan;
- `column_paths`: parent/leaf label paths for each reconstructed column.

The original rows are never padded or rewritten with repeated parent labels. If
the leading rows suggest a merged header but positions do not support this
mapping, `header_confidence: unresolved` and `uncertainty` are emitted instead.
No blank cells or spans are inferred.

## Limits

Text-only geometry cannot reliably reconstruct every spanning cell, image-only
table, vertical merge or borderless multi-level header. Keep the original rows,
page/block provenance and uncertainty; verify doubtful structure against a real
`pdftoppm` page render rather than guessing.
