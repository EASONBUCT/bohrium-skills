# Atomic assertion and evidence-binding rules

The unit of work is **one assertion + the minimal sufficient evidence + an exact
source locator + one paper's provenance**. Text occurrence is necessary but not
sufficient: the agent must also judge whether the fragment actually supports the
claim.

## 1. Atomicity: independently true/false

1. State the claim as one subject–relation–object with explicit qualifiers.
2. Split coordinated results (`A reduced X and increased Y`) into two assertions
   only when each resulting statement retains the correct subject and all shared
   conditions. Otherwise mark it compound for review; do not manufacture a
   subject for a dependent clause.
3. Split observation and implication. A measured value and an agent's numerical
   comparison can share a quote, but the comparison is `inferred` with its
   reasoning stated.
4. Preserve causal versus associational language, negation, hedges, population,
   intervention, comparator, metric, unit, time, setting, condition, and scope.
5. Reject whole abstracts/conclusions pasted into one `text` or `object` field.
   More than one finite relation joined by coordination/causal connectors is a
   deterministic warning, not proof of non-atomicity; the agent must inspect it.
6. Merge only exact duplicates with the same S-P-O, qualifiers, and source. Keep
   all distinct supporting locations.

**Synthetic illustration (not a real finding):** “Method A reduced error by 10%
under Condition X” is one direct assertion. Removing “under Condition X” would
broaden it. A second result joined by “and increased runtime” must be a separate
assertion with Method A as subject and Condition X retained if shared.

## 2. Minimal sufficient verbatim evidence

A fragment is minimal sufficient when deleting any retained clause would remove
an entity, relation, value, polarity/modality, or qualifier needed to check the
assertion, and adding another clause would add no required support.

- Copy the shortest sufficient contiguous source fragment. Usually this is one
  sentence, but a defined abbreviation or cross-sentence condition may require
  more. Explain such cases in the evidence rationale.
- Do not bind a whole paragraph when one sentence suffices. The script flags
  multi-sentence evidence and whole multi-sentence paragraphs for review.
- Keep the original wording, numbers, signs, units, and qualifiers. The only
  automatic matching normalization is whitespace; exported evidence uses the raw
  source substring. Do not silently repair Unicode, hyphenation, or OCR errors.
- Never substitute `assertion.text` for a missing quote. A paraphrase that is not
  present in the source can be assertion text but cannot itself be evidence.
- Co-occurrence, background knowledge, an unrelated citation, or a review's
  paraphrase of another paper is not direct evidence for the original claim.

## 3. Exact location and ambiguity

Prefer a locator at annotation time:

```json
{
  "quote": "SYNTHETIC source sentence.",
  "source_file": "synthetic.json",
  "page": 2,
  "paragraph_id": "syn-p01",
  "strength": "direct",
  "rationale": "Synthetic interface illustration only."
}
```

- Structured input: preserve `paragraph_id`, `source_id`/`paper_id`, and any real page/section/figure/table. Source IDs select the correct paper in a multi-paper manifest.
- PDF: page numbers come from actual extracted page boundaries. Generated
  paragraph IDs and character offsets make the exact extracted span reproducible.
- Plain text without page boundaries: omit `page`; never invent one.
- Figure/table: record its number plus caption location when available. Quote the
  caption exactly; do not reconstruct an unreadable image value.
- If a quote occurs more than once, add source/page/paragraph (and, if needed,
  character offsets). A wrong supplied location fails closed rather than silently
  relocating to another paragraph.

## 4. Direct versus inferred support

- `direct`: the source explicitly states the same relation with the same
  direction, polarity/modality, and qualifiers. Paraphrased assertion text is
  allowed only when semantics are unchanged and the source quote is separate.
- `inferred`: the assertion follows from the fragment through an explicit,
  reproducible step. State that step in `evidence[].rationale` (for example,
  “40 > 10, so group A's marker is higher”). An inferred record without this
  rationale is invalid and requires review.
- `unknown`: missing classification; not accepted as verified support.
- `support_status` is `direct` only if all necessary fragments are verified and
  direct, `inferred` if the support chain includes a justified inference, and
  `needs_review` if any required fragment is mixed/unclassified or a quality
  issue remains. No verified fragment means `unsupported` (or `conflict`).

## 5. Direction and relation checks

Read the quote in the direction “subject relation object.” In particular:

- `A contains B` is the reverse of `B part_of A`.
- `A causes B` is not equivalent to `A associated_with B`.
- `A supports B` requires an evidence subject and a claim/hypothesis object.
- In “Error was reduced by Method A,” Method A is the agent; do not serialize
  `Error reduces Method A`. The script flags rather than auto-reverses passives.
- `equals` and `associated_with` are symmetric; all other current relations are
  directional. Negation belongs in `qualifiers.polarity`, not in a fabricated
  opposite relation.

## 6. Confidence and conflicts

Confidence rationale must cite observable checks: exact quote/location, direct or
inferred status, semantic alignment, retained qualifiers, and any unresolved
issue. It must not be an arbitrary number or a claim that the paper is true.

If evidence contradicts the assertion, keep the raw fragment, set
`support_status: conflict`, and explain the conflict for manual review. Do not
silently rewrite either side. If evidence is absent, mark `unsupported`; if it is
merely ambiguous or incomplete, use `needs_review`/`partial` as appropriate.
