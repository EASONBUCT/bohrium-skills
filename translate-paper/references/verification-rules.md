# Verification rules ("关系准" / "可核验")

`scripts/run.py` checks each paragraph and, when aligned, each sentence. Every
check compares **source → target and target → source**. `missing` records omitted
content; `extra` records additions. A target-side addition is not treated as an
improvement merely because all source tokens are present.

## Deterministic inventories

- **numbers** — signed values, precision, decimal separators, scientific notation,
  and range endpoints/range markers. Matching uses occurrence multisets, so a lost
  repeated value is visible. Do not reformat `3.0` as `3` or change decimal commas.
- **units** — SI and common laboratory units, including `%`, `nm`, `µm`, `mol/L`,
  `°C`, and `Pa`. Keep units verbatim; `µ` and `μ` are normalized only as micro
  signs. Converted values or units require a separate human check and cannot pass
  the exact preservation gate.
- **formulas** — inline/display TeX, equation/align environments, and simple plain
  text assignments. Keep formulas in the translation; whitespace is collapsed for
  comparison, but symbols, scripts, and operators are not rewritten.
- **citations** — numeric brackets and author-year markers. Preserve the marker at
  the same claim and sentence. The bibliography itself is not a source of new
  claims.
- **figure/table/equation references** — identifiers are compared canonically, so
  `Figure 2` → `图 2` is valid while `Figure 2` → `图 3` fails.
- **negation, qualifiers, relations** — ordered cross-language cue inventories
  cover negation (`not all`, `no significant difference`), hedges, approximations,
  quantifiers, restrictions, comparisons, exceptions, cause, concession, and
  conditions. Paired Chinese concession markers such as `尽管…但…` count as one
  relation. Cue equality is a screening check only.

The legacy booleans (`numbers_ok`, `units_ok`, `formulas_ok`, `citations_ok`,
`figure_table_refs_ok`, `negation_ok`, `qualifiers_ok`, `relations_ok`) mirror the
corresponding entries in `checks`. `missing_tokens` and `extra_tokens` aggregate
all categories. `null` means the check was not run or manual review is pending;
it never means success.

## Required semantic review

Cue matching cannot prove scope, antecedents, or logical direction. When cues are
present, the agent must supply applicable `semantic_checks`:

- `negation_scope`: the same proposition and quantity are negated;
- `qualifiers`: hedging, quantity, approximation, and restriction strength remain;
- `relations`: cause/concession/condition point in the same direction;
- `pronouns`: the referent is correct or explicitly listed in `unclear`.

A known failure is `failed`; a missing review is `pending`. Both make the final
result `partial`. Every translated paragraph also needs `translation_rationale`.

## Terminology and structural gates

- A locked source term must have its chosen target in every aligned occurrence,
  including titles, captions, and table content. `forbidden` alternatives and
  unresolved supplied terms are failures.
- The output ID sequence must exactly match the source ledger. Duplicate or orphan
  annotation IDs are rejected rather than silently overwritten. Untranslated
  paragraphs/sentences remain anchored and listed.
- `coverage.ok`, `verification[*].status`, `failed_checks`, and `pending_checks`
  determine `result.json.status`. It is `complete` only when all required gates
  pass; no narrative override is allowed.

## Unclear handling and repair loop

Put ambiguous terms, unresolved pronouns, unparseable formulas, OCR doubts, and
image-only content in `unclear` with `para_id`, optional `sentence_id`, and a note.
A provisional rendering must be identified there. After every run, inspect
`review_queue.json`, edit `/app/work/annotations.json`, and rerun the same absolute
command. Do not edit verification booleans directly and do not claim completion
while the queue contains required work.
