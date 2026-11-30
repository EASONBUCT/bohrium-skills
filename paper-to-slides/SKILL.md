---
name: paper-to-slides
description: Convert a research paper or supplied research material into an editable academic PPTX using the organizer's actual master/layout/starting deck, with claim-first slides, page-level evidence anchors, non-duplicative native speaker notes, exact figure/number/unit handling, template/font/density audits, and real PDF/PNG render reports. Use for /input/case.json plus /input/task.md jobs whose result.json must echo every original output_contract field and case_id under /app/output. Do not use to invent scientific results, create new scientific figures, or write/polish the paper itself.
---

# Paper → Academic Slides

Turn the **actual supplied source** into a claim-first, editable presentation. Do not merely cut paragraphs into slides. Every content slide needs one claim and a visible paper/material locator; every speaker note should add delivery or backup information rather than repeat the page.

## Runtime contract (authoritative)

1. Read `/input/case.json`, `/input/task.md`, the real paper/material files, and the supplied `.pptx`/`.potx` template or starting deck. Filenames and domain labels are not evidence.
2. Work under `/app/work`; write final editable artifacts, evidence, reports, previews, and `result.json` under `/app/output`.
3. `result.json` must contain **every original `output_contract` field exactly as named**, the real `case_id`, honest `status`, `sources`, `uncertainty`, and `change_log`. The writer also records structured `issues` for missing material, undecidable values, and failures.
4. Save the outline and evidence map before expensive rendering. Improve partial outputs incrementally within the platform budget; never invent data, software state, scores, or native traces.
5. A supplied master or starting deck is a hard constraint. The generic stdlib backend is **never** an acceptable fallback for such an input. If `python-pptx` cannot load it, retain the evidence/build reports and report failure instead of discarding its theme.

## Minimal runtime commands (installed Skill path)

Use these absolute installed paths, not a checkout-relative path:

```bash
mkdir -p /app/work /app/output
python -c "import pptx; print(pptx.__version__)"
# If the preinstalled scientific Python lacks it and package installation is available:
python -m pip install python-pptx

python /skills/weekly-skill/scripts/build_pptx.py \
  --outline /app/work/outline.json \
  --template /input/template.pptx \
  --out /app/output/deck.pptx \
  --evidence-map /app/output/evidence_map.json \
  --report /app/output/build_report.json

python /skills/weekly-skill/scripts/render_preview.py \
  --deck /app/output/deck.pptx \
  --out /app/output/preview \
  --report /app/output/render_report.json

python /skills/weekly-skill/scripts/write_result.py \
  --outline /app/work/outline.json --case /input/case.json --task /input/task.md \
  --output-contract @/app/work/output_values.json \
  --paper /input/paper.pdf --template /input/template.pptx \
  --deck /app/output/deck.pptx --evidence-map /app/output/evidence_map.json \
  --build-report /app/output/build_report.json --render-report /app/output/render_report.json \
  --status complete --change-log "Built from supplied master; see build and render reports" \
  --out /app/output/result.json
```

`/app/work/output_values.json` is a JSON object whose keys are the case's actual `output_contract` names and whose values point to or describe the artifacts just produced. Do not copy schema descriptions as if they were results. `--status complete` is automatically downgraded when required fields, artifacts, build checks, or fresh previews are incomplete. Use `--status partial` or `failed` earlier when appropriate.

For an organizer-provided deck that must be edited/adapted, replace `--template /input/template.pptx` with `--starting-deck /input/starting.pptx` in both build and result commands. Existing slides remain intact unless an outline slide has `target_slide: N`; that slide's title/body/notes are adapted in place. Untargeted outline slides are appended using the starting deck's own layouts. `target_slide` without `--starting-deck` is an error.

## Procedure

### 1. Read and preflight

Record `case_id`, all material paths, template/starting-deck path, audience, time, exact slide limit, software requirements, and `output_contract` names. Resolve the paper from `case.json`, then `task.md`, then actual files under `/input`. Record tool availability and versions. Missing, unreadable, and undecidable inputs are different issues; do not collapse them into a generic success warning.

### 2. Parse the paper and lock the evidence inventory

- Use `pdftotext -layout` for text and `pdftoppm` for source-page inspection/crops. OCR a scanned PDF and mark OCR uncertainty; do not infer illegible values.
- Inventory every used figure/table/equation/section as `{ref, kind, page, caption, quote, data_or_illustration}`. `quote` should be the exact supporting sentence or caption excerpt. Keep page numbers tied to the original PDF/material.
- Preserve figure identity: a cropped image's outline `image_ref` must equal the corresponding figure evidence `ref`. Do not relabel subfigures, swap axes, turn a schematic into experimental evidence, or attribute prior work to this paper.
- Transcribe numbers, signs, ranges, uncertainty, significant figures, units, method/model names, and hedge strength verbatim. Never re-round. The builder keeps strings unchanged and reports both numeric tokens and number-plus-unit measurements not found verbatim in an evidence quote/caption; investigate every such warning against the source. This catches unit changes even when the digits still match.

### 3. Build the narrative and page outline

Narrative order is research question/gap → this work's approach → grouped key evidence → conclusion → stated limitations. Separate own results from background and other groups' results.

Each outline slide contains:

- `index`, one concise `claim`, and at most 5 preferred / 6 maximum short `bullets`;
- `evidence`: specific `ref`, `kind`, original `page`, and preferably exact `caption`/`quote`;
- `layout`: `title`, `section`, `bullets`, `bullets_figure`, `figure`, or `table`;
- `transition`, non-duplicative `speaker_note`, `emphasis`, and 1–2 `backup_evidence` items;
- when used, `image` plus `image_ref`; when adapting a starting deck, optional `target_slide`.

Title/section pages may use section/material evidence. A content page without evidence is incomplete. Keep question, approach, key results, conclusion, and limitations within the slide cap; revise the outline rather than allowing silent truncation. See `references/mainline-extraction.md`, `references/page-structure.md`, and `references/evidence-mapping.md`. The schemas are `assets/outline.schema.json` and `assets/evidence-map.schema.json`.

### 4. Build inside the supplied master/layout/starting deck

The builder semantically scores layout names and placeholders instead of assuming fixed layout indices. It preserves slide size, masters, layouts, theme parts, logos, and footers; fills existing title/body placeholders where possible; adds minimal theme-inheriting text boxes only when necessary; fits images with aspect ratio preserved; and adds visible `Evidence: ref (paper p. N)` anchors plus figure captions.

It accesses `notes_slide` directly so native notes parts are actually created. A note judged duplicative is omitted and replaced only with available transition/emphasis/backup evidence—never new scientific claims. Build output includes `build_report.json` with backend, warnings, numeric-fidelity audit, template-part hashes, font discovery when `fc-list` exists, and heuristic density/bounds checks. These heuristics do **not** replace visual inspection.

If `python-pptx` is unavailable and no master was supplied, the standalone stdlib backend writes editable text and native notes. It reports omitted images and does not pretend to be template-compliant.

### 5. Render and inspect real previews

`render_preview.py` uses a fresh isolated LibreOffice profile, verifies `%PDF` and PNG signatures, canonicalizes pages as `preview/page_01.png`, and writes persistent `render_report.json`. It records tool paths/versions, hashes, PDF page count when `pdfinfo` exists, PDF font embedding when `pdffonts` exists, and PDF/PNG page-count mismatches. Stale previews from an earlier run are removed before conversion.

Open and inspect **every rendered page**, not just the PPTX: title/body overflow, tiny text, clipping, aspect ratio, figure identity, evidence anchors, footer/logo collisions, font substitution, and blank/garbled glyphs. Fix the outline/layout and rerender if needed. If LibreOffice or rasterization is unavailable/fails, keep the PPTX and reports, set `status: partial`, and explicitly say previews are missing. Never create placeholder images or claim visual checks that did not occur. `--require-render` is available for automation that must reject incomplete previews.

### 6. Assemble and audit the result

Check that `result.json` contains all contract fields and the matching `case_id`; sources include actual paper/material and template/starting-deck paths; artifacts include the editable deck, evidence map, build report, and render report. `write_result.py` rejects cross-case ID mismatches, inserts missing required fields as `null` with a partial status, and reads build/render reports so failed/skipped work cannot be relabeled complete.

## Definition of done

- [ ] Mainline follows the paper's own contribution, not paragraph order.
- [ ] Every content slide has one claim, a specific evidence locator, and correct figure/table identity.
- [ ] Numbers, units, methods, result ownership, and hedges match the source exactly.
- [ ] Native notes exist and add transition/emphasis/backup information without repeating the slide.
- [ ] The supplied master/starting deck, slide size, theme, layouts, and footer survive; no content silently exceeds the slide cap.
- [ ] PPTX is editable; fresh PDF and per-page PNG renders exist and every page was inspected when tools are available.
- [ ] Build/render/font/density warnings are resolved or honestly disclosed.
- [ ] `result.json` has every original contract field + `case_id` + honest status/sources/uncertainty/change_log.

## Failure handling

See `references/exception-handling.md`. In particular: encrypted/corrupt PDF, OCR uncertainty, missing figures, unresolved `image_ref`, missing fonts, insufficient placeholders, slide-cap overflow, and unavailable renderers must remain visible in reports. A generic deck is not a valid recovery from a broken supplied master. Save partial artifacts early and identify exactly what is missing, undecidable, or failed.

## Resources

- `references/page-structure.md` — one-claim pages, density, layout and overflow.
- `references/mainline-extraction.md` — own-work mainline and fidelity rules.
- `references/evidence-mapping.md` — evidence locators, figure identity and notes.
- `references/template-constraints.md` — masters, starting decks, fonts and density checks.
- `references/exception-handling.md` — failure decision tree.
- `assets/outline.schema.json`, `assets/evidence-map.schema.json` — reusable contracts.
- `scripts/build_pptx.py`, `scripts/render_preview.py`, `scripts/write_result.py` — implementation.
- `tests/test_scripts.py` — standard-library synthetic regression and failure-path tests; not formal case answers. Self-check: `python -m unittest discover -s /skills/weekly-skill/tests -v` (real-backend tests skip cleanly if `python-pptx` is unavailable).

## Minimal example — 示例 / synthetic, not a formal case answer

Synthetic `/app/work/outline.json` (one slide; the template path below is an illustrative placeholder):

```json
{
  "case_id": "example-001",
  "paper_title": "示例：一种合金的热导率",
  "audience": "领域同行",
  "time_minutes": 5,
  "max_slides": 3,
  "slides": [{
    "index": 1,
    "claim": "示例：该合金热导率在 300–700 K 单调下降",
    "bullets": ["MD 预测 12.3→8.1 W/m·K", "实验偏差在 5% 内"],
    "evidence": [{
      "ref": "Fig. 3", "kind": "figure", "page": 5,
      "caption": "温度-热导率曲线",
      "quote": "示例源句：在 300–700 K 内，MD 预测由 12.3 降至 8.1 W/m·K；实验偏差在 5% 内。",
      "data_or_illustration": "experimental"
    }],
    "transition": "从研究问题进入关键结果",
    "speaker_note": "先引导听众比较两条曲线，再说明一致性判据。",
    "emphasis": "指出趋势和实验一致性，不逐条念页面",
    "backup_evidence": ["Fig. 3 caption: 温度-热导率曲线"],
    "layout": "bullets"
  }]
}
```

Illustrative build/render calls (the installed paths are exact; input names are synthetic):

```bash
python /skills/weekly-skill/scripts/build_pptx.py --outline /app/work/outline.json --template /input/example-template.pptx --out /app/output/deck.pptx
python /skills/weekly-skill/scripts/render_preview.py --deck /app/output/deck.pptx --out /app/output/preview --report /app/output/render_report.json
```

Illustrative output is **one** editable slide, `evidence_map.json`, build/render reports, and—only if the real renderers succeed—`preview/deck.pdf` plus `preview/page_01.png`. This example is not a fixed-case result or a scientific claim.
