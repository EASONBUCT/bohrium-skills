---
name: translate-paper
description: Translate a research paper or requested paragraph range into complete, editable bilingual output with stable paragraph/sentence anchors, enforced terminology, and bidirectional checks for numbers, units, formulas, citations, references, negation, qualifiers, and logical relations. Use for literature translation, 双语对照, 长文分段续译, or 译文核验 with actual material under /input. The deterministic runner excludes task.md as source, rejects duplicate/orphan annotations, populates nested output_contract fields, writes honest partial results, and emits Markdown/CSV/JSON under /app/output. Not for slides, note-taking, or reference management.
---

# Paper → verifiable, editable bilingual translation

The agent performs the scientific translation; `run.py` performs deterministic
source selection, ledger creation, terminology gates, alignment, verification,
and export. The script never generates scientific meaning on its own. A fluent
summary is not an acceptable substitute for full translation.

## Runtime and dependencies

- Python 3.8+; only the standard library is used by the runner and tests.
- `pdftotext` on `PATH` is required for direct PDF extraction (`-layout`, 120 s
  timeout). Structured JSON and UTF-8 text/Markdown need no external tool.
- OCR is not silently simulated. For an image-only PDF, use the platform's actual
  render/OCR tools if available and save recognized UTF-8 text as
  `/app/work/ocr.txt`; then rerun. OCR provenance and uncertainty remain visible.
- No network, credentials, GitHub access, Office library, or PDF preview is needed.
  Editable outputs are UTF-8 Markdown and CSV, not Office documents.

## Required two-pass procedure

### 1. Inspect the task, then prepare an honest partial result

Read `/input/case.json` and `/input/task.md` for `case_id`, language direction,
requested range, and **all nested `output_contract` fields**. These instruction
files are not paper content. Identify any case-declared source path and glossary.
Do not infer scientific content from filenames or domain labels.

Run this absolute installed path (not a working-directory-relative script):

```bash
python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output --prepare
```

This writes `/app/work/source_paragraphs.json`,
`/app/work/annotations.template.json`, and initial partial outputs. Check
`result.json.sources.selected` before translating. The ledger covers every parsed
paragraph and carries page/section/kind, exact source hashes, previous-sentence
context, and stable sentence IDs. `task.md`, `case.json`, manifests, glossaries,
and prior outputs cannot become the fallback paper.

### 2. Lock terminology and translate the complete ledger

Review `terminology_candidates` across the whole source before translating. In
`/app/work/annotations.json`, put only selected terms with non-empty targets in
`terminology`; leave automatic candidates in `terminology_candidates` or omit
them. Retain supplied case/glossary locks. Add `first_seen` where useful and known
wrong variants in `forbidden`.

Translate **every** ledger entry: title, abstract, headings, body, captions, table
headers/rows, footnotes, formulas, and references as applicable. Preserve ledger
order and IDs; identical source paragraphs are separate occurrences. Work in
batches for a long paper, carrying the preceding sentence and locked terms, and
save annotations after each batch. Never silently skip references, repeated text,
or a difficult paragraph.

Preferred annotation shape (field names, not a reusable answer):

```json
{
  "source_fingerprint": "COPY_EXACT_VALUE_FROM_TEMPLATE",
  "source_language": "en",
  "target_language": "zh",
  "terminology": [
    {"source": "SOURCE_TERM", "target": "CHOSEN_TARGET", "forbidden": []}
  ],
  "translations": [
    {
      "paragraph_id": "EXACT_LEDGER_ID",
      "translation": "FULL_PARAGRAPH_TRANSLATION",
      "sentences": [
        {"sentence_id": "EXACT_LEDGER_ID.s01", "translation": "SENTENCE_TRANSLATION"}
      ],
      "translation_rationale": "TERM_AND_RELATION_CHOICES",
      "semantic_checks": {
        "negation_scope": true,
        "qualifiers": true,
        "relations": true,
        "pronouns": true
      },
      "notes": ""
    }
  ],
  "unclear": [
    {"para_id": "EXACT_LEDGER_ID", "sentence_id": "EXACT_LEDGER_ID.s01", "note": "REASON"}
  ]
}
```

Copy the fingerprint rather than typing a new one. Fill every sentence translation.
The full paragraph translation must match its ordered sentence translations
(ignoring whitespace); divergent paragraph/sentence content is rejected. For a
one-sentence paragraph the sentence list may be empty. For a multi-sentence
paragraph, either supply every sentence ID or use an empty sentence list and let
the runner infer alignment only when source/target sentence counts match; a count
mismatch stays partial and retains the full paragraph translation once.

Apply terminology identically in titles, abstracts, body, captions, tables, and
conclusions. Preserve values, signs, precision, decimal separators, ranges, units,
math, citation markers, and figure/table/equation identifiers. Check both
directions: added target-side facts are errors too. Preserve negation scope,
hedging, quantifiers, restrictions, cause, concession, conditions, and referents.
`semantic_checks` is required only for detected applicable cue classes; `true`
means the agent actually reviewed scope/direction, not merely that cue counts match.
Provide a rationale for every translated paragraph. See
`references/translation-rules.md` and `references/verification-rules.md`.

### 3. Run final verification and repair to closure

```bash
python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
```

Inspect `result.json` and `review_queue.json`. Edit `annotations.json` and rerun
the same command for each missing/extra token, terminology violation, duplicate or
orphan ID, missing rationale, pending semantic review, or alignment failure. Do
not edit generated verification results to force success. A source-fingerprint
mismatch invalidates stale annotations and requires regeneration/retranslation.

## Outputs and completion contract

All paths below are under `/app/output`:

- `result.json` — `case_id`, honest `status`, sources/evidence, uncertainty,
  changes, statistics, contract fields, and populated standard result content.
- `translation.json` — complete editable structured bilingual data, stable source
  anchors and hashes, terminology occurrence verification, sentence pairs,
  coverage ledger, per-check missing/extra inventories, and review queue.
- `bilingual.md` — human-editable side-by-side paragraph/sentence table with
  anchors, rationale, and verification state.
- `bilingual.csv` — spreadsheet-editable UTF-8-SIG rows with the same stable IDs,
  source locations, source/target text, and verification state.
- `review_queue.json` — separate `failed_checks` and `pending_checks` with the
  closest paragraph/sentence anchor and actionable reason.

`status: complete` requires a non-empty source, exact one-to-one output IDs, no
untranslated paragraph/sentence, no duplicate/orphan annotation, no failed or
pending check, locked terminology satisfied at every occurrence, sentence
alignment, rationale, and applicable semantic review. Any failed required check,
unresolved `unclear`, or unpopulated required contract field yields `partial`.
Preparation-only output is always partial. `null` verification means not run or
awaiting review, never passed.

The runner recursively materializes known nested `output_contract` aliases rather
than merely copying an empty template. Standard fields are also present at the top
level. If a required field has no honest known mapping, its exact path appears in
`unpopulated_contract_fields`, its value is `null`, and status remains partial.
`runtime.argv` and `runtime.command` record the absolute Python executable, script,
input, work, and output paths actually used.

## Exceptions, limits, and maintenance

- A PDF text layer can still have bad cross-page/column reading order. Inspect the
  ledger and flag unresolved order/OCR/image-only formulas or tables in `unclear`;
  structural coverage is relative to the selected extracted source, not a claim
  that OCR is infallible.
- Cue-based negation/qualifier/relation checks are conservative screens, not a
  semantic proof. Manual scientific review remains necessary. Plain-text formula
  recognition and author-year citation parsing have documented pattern limits.
- Only one primary source is selected deterministically unless the case explicitly
  identifies another. Review `sources.candidates_not_selected` for supplements.
- Full decision tree: `references/exception-handling.md`. Output structure:
  `assets/translation.schema.json`.

## Marked minimal example and self-check

`examples/minimal-synthetic.md` contains an explicitly marked **synthetic** input,
annotations, absolute commands, and schematic output. It is not an official case,
prepared answer, whiteboard, or benchmark result.

Run the standard-library synthetic regression suite (substantive success and
failure paths) with:

```bash
python -m unittest discover -s /skills/weekly-skill/tests -p "test_*.py" -v
```

## Resources

- `scripts/run.py` — executable deterministic pipeline.
- `references/translation-rules.md` — coverage, anchors, terminology, translation.
- `references/verification-rules.md` — bidirectional and semantic gates.
- `references/exception-handling.md` — source, OCR, annotation, and budget failures.
- `assets/translation.schema.json` — v3 structured output schema.
- `examples/minimal-synthetic.md` — marked minimal workflow example.
- `tests/test_run.py` — synthetic regressions; no official case data or answers.
