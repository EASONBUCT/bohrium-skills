---
name: nanopub
description: Split real paper conclusions into atomic, independently checkable assertions; verify minimal verbatim evidence and exact page/paragraph/character locations; preserve relation direction, qualifiers, paper/author/year/version identifiers, direct-vs-inferred support, and confidence rationale; export validated JSON plus result.json with the original output_contract and case_id. Use for assertion decomposition, evidence binding, provenance tracing, nanopublication-style JSON export, or assertion validation. Not for citation management, knowledge-graph visualization, or signed RDF/Trusty URI publication.
---

# Paper → atomic assertions + verified evidence + provenance

The agent selects and semantically reviews the assertions. `run.py` performs
repeatable source loading, relation normalization, quote/location verification,
quality checks, deduplication, JSON serialization, and contract preservation.
It never treats assertion text itself as evidence and never guesses a DOI, year,
version, page, or unsupported fact.

## Required workflow

1. **Read the actual case.** Read `/input/case.json` and `/input/task.md`; note
   the exact `case_id`, every `output_contract` key, the requested scope, and the
   real paper/material paths. Do not infer content from filenames or labels.
2. **Read the evidence rules.** Follow `references/evidence-rules.md` and
   `references/nanopub-schema.md`. Inspect the actual text/PDF, including
   conditions, comparators, population, units, hedges, and negation. For a PDF,
   record a page only when it comes from a real form-feed/page boundary or the
   original structured input.
3. **Write `/app/work/annotations.json`.** Supply the complete requested set as
   `{"assertions": [...]}`. Each item needs `text`, `subject`, `predicate`,
   `object`, `qualifiers`, and `evidence`. Use the controlled predicates below.
   One item must be independently true/false: split coordinated results and
   causal/compound claims; do not emit a dependent fragment with a missing
   subject. Keep the qualifier on every split assertion.
   - `predicate`: `improves`, `reduces`, `increases`, `uses`, `measures`,
     `supports`, `contradicts`, `equals`, `produces`, `causes`,
     `associated_with`, `predicts`, `requires`, `contains`, `part_of`, `treats`,
     `prevents`, `binds`, `inhibits`, `activates`, `evaluates`, `achieves`,
     `proposes`, `reports`, `has_property`. Use `unmapped` rather than forcing a
     poor mapping; this makes the record `needs_review`.
   - `qualifiers`: retain applicable `condition`, `scope`, `population`,
     `intervention`, `comparator`, `metric`, `value`, `unit`, `time`, `setting`,
     `polarity` (`affirmed|negated`), and `modality`
     (`observed|suggested|hypothesized`). Never turn “may” or “associated with”
     into an unqualified causal claim.
   - Check **subject → object direction** against the quote. `associated_with`
     and `equals` are symmetric; the others are directional. Rewrite a passive
     claim into an active triple only when the quote explicitly identifies the
     agent; the script deliberately does not auto-reverse passives.
   - `evidence` is a list of `{quote, paragraph_id/page/section/source_file,
     strength, rationale}`. Copy the **shortest sufficient verbatim** fragment;
     retain all qualifiers needed to make the claim true. `strength` is `direct`
     for an explicitly stated claim or `inferred` for a reasoning step. Every
     inferred fragment requires a quote-specific rationale. A unique quote may
     omit a locator, but supplying one is preferred; ambiguous quotes require
     one. Do not quote a whole paragraph when one sentence suffices.
   - `confidence` is `{level: high|medium|low, rationale: ...}`. Explain
     extraction fidelity (exact quote, semantic alignment, inference, conflict),
     not the probability that the paper's science is true.
4. **Run from any working directory using the absolute installed path:**
   ```bash
   python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
   ```
   Python 3.9+ and the standard library suffice for JSON/text. PDF extraction
   additionally uses the preinstalled `pdftotext`; its failure is reported, not
   replaced with guessed text. Annotations are authoritative: when present, no
   duplicate sentence-fallback records are added.
5. **Inspect and repair.** Read `/app/output/validation_report.json` and each
   `quality` entry. Fix wrong quotes/locations, non-atomic claims, missing
   qualifiers, poor relation mappings, and missing inference rationales in
   `annotations.json`, then rerun. Use `--validate-only
   /app/output/nanopubs.json` for an independent structural/invariant check.
6. **Deliver honest outputs.** Confirm `/app/output/nanopubs.json` and
   `/app/output/result.json` parse as JSON. `result.json` must contain the actual
   `case_id`, an `output_contract` copy, every requested contract field,
   `sources`, `uncertainty`, `change_log`, `validation`, and
   `nanopublications`. Both field mappings and JSON-Schema-style `properties`/
   `required` contracts are recognized. Unknown contract fields are left `null`
   (or type-empty `[]`/`{}`), listed in `missing_output_contract_fields`, and
   force `partial`; never fill them with plausible text. If time is short, keep
   the parseable partial files and state exactly what remains unverified.

## SYNTHETIC minimum annotation example — not a real paper finding

The following is an **interface example only**. `Method A`, the value, and the
sentence are fictional. A runnable, explicitly synthetic 20-assertion fixture is
in `examples/synthetic-20/`; none of it may be presented as an official case or
real scientific result.

```json
{
  "example_status": "SYNTHETIC — fictional, not real paper findings",
  "assertions": [{
    "text": "Method A reduced error by 10% under Condition X in synthetic Experiment 1.",
    "subject": "Method A",
    "predicate": "reduces",
    "object": "error by 10%",
    "qualifiers": {
      "condition": "under Condition X",
      "scope": "synthetic Experiment 1",
      "polarity": "affirmed",
      "modality": "observed"
    },
    "evidence": [{
      "quote": "In synthetic Experiment 1, Method A reduced error by 10% under Condition X.",
      "paragraph_id": "syn-p01",
      "strength": "direct",
      "rationale": "The full synthetic sentence states the atomic relation and condition."
    }],
    "confidence": {
      "level": "high",
      "rationale": "Synthetic direct statement; direction and condition were checked against the quote."
    }
  }]
}
```

## Outputs and status

- `nanopubs.json`: canonical `nanopub/v3`; root `sources`,
  `nanopublications`, `stats`, and `validation`. Each record has stable `id` and
  `identifier`, atomic assertion/triple/qualifiers/direction, evidence list,
  full paper provenance, support status, quality issues, and confidence rationale.
- Verified evidence includes `source_file`, available page/section/figure/table,
  `paragraph_id`, and zero-based half-open `char_start`/`char_end` offsets into
  the loaded paragraph. Matching is exact or whitespace-only normalized; the
  exported quote always preserves the raw source spelling and line breaks.
- `support_status`: `direct`, `inferred`, `needs_review`, `unsupported`, or
  `conflict`. Unsupported/conflicting records remain visible and are not counted
  as verified findings.
- `result.json.status`: `complete` only when annotations exist, all evidence and
  invariants pass, and no quality issue remains; `partial` for usable but
  incomplete/review-needed output or deterministic fallback;
  `unable_to_determine` when no readable material supports an assertion.
- `validation_report.json`: reproducible errors/warnings and assertion count.
  Normal semantic failures still produce valid JSON; exit `2` means internal
  serialization validation failed. `--validate-only` returns `1` for an invalid
  file.

Without annotations, source-sentence candidates are provided only as a
**partial deterministic fallback**. They require agent review; they are not a
claim that every sentence is a key conclusion. Use `--no-fallback` to disable.

## Failure boundaries and self-check

- No text layer, inaccessible/encrypted PDF, ambiguous evidence, contradictory
  evidence, missing metadata, and multiple-paper ambiguity are explicit in
  `uncertainty`/`quality`. See `references/exception-handling.md`.
- Missing source metadata is serialized as `未报告`; source content hashes and
  manifest/case metadata paths support traceability without invented IDs.
- The script verifies textual occurrence and structural invariants, not semantic
  truth. The agent must check that the quote actually entails the assertion and
  that splitting did not change direction or qualifier scope.
- Run the development tests (23 tests; optional JSON Schema test skips when the
  external package is absent):
  ```bash
  NANOPUB_TEST_TMP=/app/work/nanopub-tests python -m unittest discover -s /skills/weekly-skill/tests -p "test_*.py" -v
  ```

## Resources

- `scripts/run.py` — single CLI, deterministic fallback, verifier, validator.
- `references/nanopub-schema.md` — field dictionary and controlled vocabulary.
- `references/evidence-rules.md` — atomicity, minimality, direction, and support.
- `references/exception-handling.md` — failure decisions and manual takeover.
- `assets/nanopub.schema.json` — Draft-07 JSON Schema matching `nanopub/v3`.
- `examples/synthetic-20/` — clearly fictional reusable 20-assertion input.
- `tests/test_run.py` — positive, negative, failure, contract, and sample tests.
