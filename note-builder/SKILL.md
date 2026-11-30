---
name: note-builder
description: Convert a real paper into hierarchy-preserving structured notes, a research-question/data/method/conditions/findings/conclusion/limitations card, deduplicated searchable knowledge entries, and validated paragraph/section/page anchors with verbatim evidence. Use for literature summarization, structured extraction, or reusable editable paper notes. Do not use for knowledge graphs or citation renumbering.
---

# Paper → section-aligned, fielded, anchor-linked editable notes

The installed skill is `/skills/weekly-skill`. Execute the supplied case; do not
create another skill, modify `/input`, or use prepared answers. Python 3 and the
standard library are sufficient for JSON/DOCX/text. PDF text extraction uses the
preinstalled `pdftotext` when available.

## Required procedure

1. Read `/input/case.json` and `/input/task.md` for the question boundary and
   every original `output_contract` field. **`task.md` is never scientific source
   material.** Inspect the real paper under `/input`; supported inputs include
   nested paragraph/section JSON, PDF, DOCX, TXT, Markdown, and long paper text
   embedded in `case.json`. Use the actual section titles, nesting, and order—not
   a generic IMRaD template.
2. Save a deterministic partial result early with this **absolute invocation**:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
3. Read the real paper section by section and inspect `/app/output/notes.json`
   for extracted paragraph IDs, physical PDF page indices, and section paths.
   Write `/app/work/annotations.json` containing faithful synthesis and explicit
   supporting evidence:
   ```json
   {
     "section_summaries": [{
       "section": "2.1 Exact subsection title",
       "section_path": ["2 Exact parent title", "2.1 Exact subsection title"],
       "summary": "Faithful synthesis of this section",
       "purpose": "...", "data": "...", "method": "...",
       "conditions": "...", "result": "...", "conclusion": "...",
       "limitations": "...", "transition": "What the next section carries forward",
       "paragraph_id": "source-paragraph-id", "page": 3,
       "quote": "A verbatim contiguous span from that exact paragraph"
     }],
     "card": {
       "research_question": {"text": "...", "section_path": ["1 Exact title"], "paragraph_id": "p1", "page": 1, "quote": "..."},
       "data": {"text": "...", "section_path": ["2 Exact title", "2.1 Exact subsection title"], "paragraph_id": "p4", "page": 3, "quote": "..."},
       "method": {"text": "...", "section_path": ["2 Exact title"], "paragraph_id": "p3", "page": 2, "quote": "..."},
       "conditions": {"text": "Dataset/split/model/environment assumptions needed by the method or finding", "section_path": ["2 Exact title"], "paragraph_id": "p3", "page": 2, "quote": "..."},
       "findings": {"text": "Result with its scope and conditions; preserve negative and inconclusive results", "section_path": ["3 Exact title"], "paragraph_id": "p8", "page": 5, "quote": "..."},
       "conclusion": {"text": "The paper's own conclusion, no stronger than its evidence", "section_path": ["4 Exact title"], "paragraph_id": "p10", "page": 6, "quote": "..."},
       "limitations": {"text": "Author-stated limitation or explicitly 未报告", "section_path": ["4 Exact title"], "paragraph_id": "p10", "page": 6, "quote": "..."}
     },
     "knowledge_points": [{
       "concept": "Preferred label", "aliases": ["Abbreviation", "Alias"],
       "type": "concept", "statement": "One searchable, non-duplicative claim",
       "section_path": ["3 Exact title"], "paragraph_id": "p8", "page": 5,
       "quote": "Verbatim support from p8"
     }]
   }
   ```
   `type` is `concept`, `variable`, `method`, or `conclusion`. Use exact unique
   `section_path` values. A section title alone is accepted only when it uniquely
   identifies one section. Do not use list position to attach a named annotation
   to a different section. Omit `page` when the source has no page metadata;
   never guess one. Keep aliases in one entry, but keep different conditions,
   conflicts, and negative results as separate statements.
4. Repeat the same absolute invocation to merge the annotations, deduplicate
   alias-equivalent duplicate statements, validate evidence, and populate every
   declared contract field.
5. Open `/app/output/notes.md`, `notes.json`, and `result.json`. Check:
   - the `section_path`, `parent_id`, order, and nested `section_hierarchy` match
     the paper, including nonstandard headings and container sections;
   - all seven card fields are populated with source-supported content or
     explicitly marked unreported, and conditions remain attached to findings;
   - every card, section, and knowledge note has a verbatim quote checked against
     the **same paragraph, section, and supplied page**;
   - `evidence_map` and `coverage` contain no invalid evidence for a `complete`
     result; unmatched annotations, uncertain/unverified card candidates, missing
     fields, or missing/invalid evidence make the result honestly `partial`;
   - every original `output_contract` key is present and populated, `case_id` is
     retained, and `uncertainty` identifies missing evidence or unreadable input.

## Outputs

- `/app/output/notes.md`: editable Markdown with the paper hierarchy, all fields,
  searchable entries, source locations, and visible verbatim quotes.
- `/app/output/notes.json`: complete editable structured notes, nested hierarchy,
  seven-field card, deduplicated entries, coverage, and evidence map.
- `/app/output/knowledge_index.json`: stable IDs, labels, aliases, search text,
  and source locations for retrieval and comparison.
- `/app/output/result.json`: every original `output_contract` field plus
  `case_id`, honest status, sources, uncertainty, change log, editable notes
  content, and diagnostics.

## Verification and limits

- A paraphrase and its supporting quote are distinct. Validation does not repair
  an invalid quote, move it to another paragraph, or hide a section/page
  mismatch. A later pass cannot launder an invalid anchor into a valid one.
- Deterministic sentences are candidates, not a substitute for reading. A card
  annotation that changes text without supplying evidence remains partial.
- Do not merge conflicting findings or discard method conditions. Distinguish
  the paper's claims from background and other authors' results.
- Scanned/encrypted PDFs, absent text layers, missing figures, unsupported
  fields, and unmatched sections are explicitly partial. Use declared OCR tools
  when available, identify unreadable locations, and never infer missing values.

## Minimal synthetic example — EXAMPLE ONLY

**This is an interface illustration, not an official case, prepared formal
answer, captured benchmark result, or scientific claim.** Given a synthetic
`/input/material.json` containing section `2 Evaluation`, paragraph `demo-p2`,
page 2, and the exact sentence `The demo retains the source span.`, an annotation
fragment is:

```json
{"knowledge_points": [{"concept": "Source span", "aliases": ["Evidence quote"],
  "type": "concept", "statement": "The demo retains a checkable source span.",
  "section_path": ["2 Evaluation"], "paragraph_id": "demo-p2", "page": 2,
  "quote": "The demo retains the source span."}]}
```

Invoke only the installed absolute entry point:

```bash
python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
```

Illustrative output shape (**example only**; the one-entry fragment is partial
because it does not establish all required fields):

```json
{"case_id": "synthetic-example", "status": "partial",
 "notes_file": "notes.md", "knowledge_index_file": "knowledge_index.json",
 "uncertainty": ["required fields not reported or not extracted: …"]}
```

## Reusable resources and maintenance

- `references/note-fields.md`: field dictionary and hierarchy/deduplication rules.
- `references/anchor-rules.md`: anchor format and validation semantics.
- `references/exception-handling.md`: partial-result and failure behavior.
- `assets/note.schema.json`: structured-output schema.
- `tests/test_run.py`: synthetic regression tests for hierarchy, alias dedup,
  contract population, assignment-text exclusion, and invalid-evidence handling.
  The tests use only synthetic data and are not official benchmark outputs.
