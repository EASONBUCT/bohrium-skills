# Translation and alignment rules

## 1. Source boundary and full coverage ("段落全")

- Read the actual selected paper. `task.md`, `case.json` metadata, manifests,
  schemas, glossaries, and prior outputs are **never** translation source text.
- Translate every entry in `/app/work/source_paragraphs.json`, including the
  title, abstract, section headings, body, figure/table captions, table headers,
  table rows, footnotes, and reference entries when present. Do not select only
  the interesting passages.
- Keep one output per source `paragraph_id`, in ledger order. Never deduplicate
  equal text: two identical paragraphs remain two anchored source occurrences.
  Do not merge or split source paragraphs in the answer.
- Preserve the supplied `source_fingerprint`. If the source changes, stop and
  regenerate the ledger rather than applying stale translations.
- For long papers, work in batches but retain every ID. Save `annotations.json`
  after each batch. Repeated IDs, unknown IDs, missing IDs, and blank sentences
  are errors or incomplete work, not a continuation strategy.

## 2. Stable paragraph and sentence anchors ("可核验")

- Use `paragraph_id` exactly as supplied. Source-provided duplicate IDs are
  disambiguated as `original~2`, `original~3`, etc.; use those assigned IDs.
- Use every `sentence_id` (`paragraph_id.s01`, `.s02`, ...). Each source sentence
  stores exact character offsets and a SHA-256 hash; do not renumber it.
- Preferred: provide one translation per `sentence_id` and also the full paragraph
  translation. The full paragraph must equal the ordered sentence translations
  (ignoring whitespace); a divergence is a coverage error. A one-sentence paragraph
  can use only its paragraph translation.
  If sentence annotations are omitted, the script may infer ordinal alignment only
  when source and target sentence counts are equal. A mismatch remains visible as
  `paragraph_only_count_mismatch` and `status: partial`; text is never discarded.
- Give a short `translation_rationale` for every paragraph: important locked terms,
  protected tokens, and any syntactic choice needed to preserve the relations.
  A rationale is an audit record, not a claim that a failed check passed.

## 3. Terminology lock ("术语稳")

- Review `terminology_candidates` before translating. Copy relevant entries into
  `terminology` with one non-empty `target`; retain case/glossary-supplied locks.
  Add missed domain terms. Candidates are suggestions, not enforced translations.
- Optionally list known wrong alternatives in `forbidden`. Do not put approved
  spelling variants there. The preferred target is the sole rendering for that
  source term unless the task explicitly permits an acronym alongside it.
- Apply the lock to **every** occurrence in the title, abstract, body, headings,
  captions, table headers/rows, and conclusions. The verifier uses aligned
  sentences where available and compares occurrence counts, so placing the right
  term once for two source occurrences—or in another paragraph—does not pass.
- `locked` means a supplied non-empty target. A supplied term without a target is
  `unresolved` and prevents `complete`. A failed terminology gate requires editing
  `annotations.json` and rerunning; do not merely explain the inconsistency.
- Expand an abbreviation at its first source occurrence if appropriate, retain the
  source acronym where required, and use the same expansion thereafter. Record an
  uncertain expansion in `unclear` instead of inventing one.

## 4. Faithful relations and protected content ("关系准")

- Translate rather than summarize or rewrite. Resolve `it/this/they/which` to the
  intended antecedent where target-language clarity requires it; if ambiguous,
  retain a faithful provisional rendering and add its anchor to `unclear`.
- Preserve negation scope (`not all` ≠ `all ... not`), modality and hedging,
  quantifiers, approximations, restrictions, comparisons, exceptions, causal
  direction, concession, and conditions. Do not strengthen `may` to `proves`, or
  `some` to `all`.
- Keep numeric values, signs, precision, decimal separators, range endpoints,
  units, math environments, symbols, sub/superscripts, equation numbers, citation
  markers, and figure/table/equation identifiers. Do not add an unverified number,
  unit, formula, citation, negation, qualifier, or relation in the target.
- Complete applicable `semantic_checks` after comparing both directions:
  `negation_scope`, `qualifiers`, `relations`, and `pronouns`. Use `true` only after
  checking scope/direction; use `false` for a known failure and then correct it.
  Cue matching is only a screen, not a substitute for this review.
