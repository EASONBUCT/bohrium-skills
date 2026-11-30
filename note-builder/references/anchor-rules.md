# Evidence anchoring and validation rules

Every paper-card field, section note, finding, and knowledge entry must point to
a specific source paragraph—not merely to the paper as a whole.

## Anchor record

```json
{
  "section": "2.1 Data",
  "section_path": ["2 Methods", "2.1 Data"],
  "page": 3,
  "paragraph_id": "p7",
  "quote": "A verbatim contiguous span from p7"
}
```

- `section` is the exact immediate heading; `section_path` preserves all parent
  headings and removes ambiguity between repeated subsection titles.
- `page` is the physical 1-based PDF page index for PDF extraction, or supplied
  source-page metadata for structured input. Omit it when unavailable. Never
  invent a printed page number or confuse it with an unverified PDF index.
- `paragraph_id` identifies the exact extracted paragraph. `anchor` remains as a
  compatibility alias in runtime notes.
- `quote` is a short contiguous verbatim span, long enough to support and locate
  the attached statement. Whitespace may be normalized for comparison; wording,
  numbers, punctuation, symbols, and case may not be silently rewritten.
- A figure/table claim should anchor to its extracted caption or source record;
  never reconstruct a missing visual value.

## Granularity matches claim strength

- A direct finding → exact paragraph + verbatim supporting sentence/span, with
  its section path and page when available.
- A section summary → that exact section + a representative verbatim source span.
- A paper-level question → the section and paragraph where the question is
  actually stated.
- `未报告` / `无法判断` → no invented anchor; record the missing evidence and use
  an honest partial result when required coverage is absent.

## Validation and failure semantics

For each note the runtime checks all of the following against the **same**
source paragraph:

1. the paragraph ID exists (or an absent ID resolves uniquely by quote/location);
2. the quote is a verbatim span of that paragraph;
3. a supplied section/path equals the paragraph's actual section/path;
4. a supplied page equals that paragraph's actual source page.

`evidence_map` records `source_section`, `source_section_path`, `source_page`,
`source_file`, `evidence_valid`, and specific `validation_errors`. Invalid
quotes are preserved unchanged for inspection. The runtime never replaces a bad
quote with a source prefix and then revalidates the replacement, never moves an
invalid anchor to a more convenient section, and never clears a page mismatch.
A missing quote may receive a deterministic exact source span, but semantic
support still requires agent review.

Any missing or invalid required note evidence produces `status: "partial"` and a
corresponding `uncertainty` entry. OCR-derived locations should also carry an
explicit low-confidence uncertainty.
