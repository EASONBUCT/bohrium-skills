---
name: note-builder
description: Convert a real paper into section-aligned structured notes, a five-field paper card, searchable knowledge points, and paragraph/page/figure anchors with verbatim evidence. Use for literature summarization, research-question/data/method/findings/limitations extraction, or reusable paper notes. Do not use for knowledge graphs or citation renumbering.
---

# Paper → section-aligned, fielded, anchor-linked notes

The installed skill is at `/skills/weekly-skill`. Execute the case; do not create
another skill and never modify `/input`.

## Required procedure

1. Read `/input/case.json` and `/input/task.md` for the requested fields, question
   boundary and every `output_contract` field. Inspect the real paper under
   `/input`; supported material includes paragraph JSON/JATS-like JSON, PDF, DOCX,
   TXT, Markdown, and long text nested inside `case.json`.
2. Read the paper section by section. Write `/app/work/annotations.json` with
   semantic content rather than relying on extractive fallback sentences:
   ```json
   {"section_summaries":[{"section":"Results","summary":"faithful synthesis",
     "purpose":"...","method":"...","result":"...","conclusion":"...",
     "limitations":"..."}],
    "card":{"research_question":{"text":"..."},"data":{"text":"..."},
      "method":{"text":"..."},"findings":{"text":"..."},"limitations":{"text":"..."}},
    "knowledge_points":[{"concept":"...","statement":"...","section":"Results",
      "paragraph_id":"...","quote":"verbatim source span"}]}
   ```
   Use the paper's exact section names. Preserve conditions and negative or
   inconclusive results; mark unreported fields instead of inventing them.
3. Run:
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
4. Open the generated notes and check that every key statement has the correct
   anchor, all five card fields are populated or explicitly unreported, and the
   section order matches the paper. Review `evidence_map`: every anchor and quote
   is checked against the real paragraph, and invalid evidence makes the result
   partial. If `diagnostics` reveals missing material, revisit `/input` before finishing.

## Outputs

- `notes.md`: editable, readable notes following the paper's own structure.
- `notes.json`: title, abstract, five-field card, section notes and deduplicated
  searchable knowledge points with anchors.
- `result.json`: every original `output_contract` field plus `case_id`, status,
  sources, uncertainty, change log, notes content and input diagnostics.

## Verification and limits

- Quotes must support the attached statement; a paraphrase and its source quote
  are kept distinct. Do not merge conflicting findings into one conclusion.
- The deterministic fallback only proposes candidate sentences and anchors; the
  agent must supply the faithful synthesis for a complete result.
- Scanned/encrypted PDFs, absent text layers, missing figures and unsupported
  fields are explicitly partial; use the declared OCR tools when available and
  never infer unreadable values.

## Reusable resources

`references/` defines fields, anchor rules and exception handling;
`assets/note.schema.json` documents the structured output.
