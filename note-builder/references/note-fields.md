# Note fields, hierarchy, and search rules

## Paper card fields

The runtime `paper_card` is an object of evidence-bearing note objects. Each note
has `text`, `section`, `section_path`, `paragraph_id`/`anchor`, optional `page`,
`quote`, `evidence_valid`, and `uncertain` fields.

| field | what it holds | missing-evidence behavior |
|---|---|---|
| `research_question` | the question/objective the paper itself states | leave empty/`未报告`; do not substitute a generic topic |
| `data` | datasets, samples, participants, sources, scope, and splits | leave empty/`未报告` |
| `method` | techniques/models/protocols and how they are used | leave empty/`未报告` |
| `conditions` | dataset/split, environment, assumptions, and other preconditions needed by the method or findings | record `condition not stated` uncertainty when appropriate |
| `findings` | the paper's positive, negative, and inconclusive results, each with its scope and condition | do not promote a hypothesis to a finding |
| `conclusion` | the paper's own conclusion, no broader than its evidence | leave empty/`未报告` |
| `limitations` | limits the authors state | leave empty/`未报告`; do not invent reviewer criticism |

The paper's own title and abstract are also retained when available. Use the
paper's wording for values and numbers; do not re-round. Distinguish the paper's
claims from its report of related work. A finding without a necessary condition
is incomplete.

## Actual section hierarchy

- Mirror exact heading titles, order, and nesting. Do not force
  Introduction/Methods/Results/Discussion onto a paper with different sections.
- Every section note has a stable `id`, exact `section`/`title`, full
  `section_path`, numeric `level`, `parent_id`, and zero-based document `order`.
- `section_hierarchy` stores the same sections as a nested tree. Container
  sections remain present even when their detailed text is in child sections.
- Each section supports `summary`, `purpose`, `data`, `method`, `conditions`,
  `result`, `conclusion`, `limitations`, and `transition`; omit inapplicable
  fields rather than fabricating them. `transition` records what the paper
  carries into the next section.
- Agent annotations merge by `section_id`, exact full `section_path`, or a unique
  exact section title. A mismatched named annotation is never reassigned by
  position. The only legacy positional behavior is for entirely unlabeled
  annotations whose count equals the extracted section count.

## Searchable knowledge entries

| `type` | examples |
|---|---|
| `concept` | a defined term or idea the paper introduces or uses |
| `variable` | a quantity, symbol, metric, or parameter |
| `method` | a technique, model, algorithm, or protocol |
| `conclusion` | a result or claim made by the paper |

Rules:

- Each entry has a stable `id`, preferred `concept`/`label`, `statement`/
  `definition`, `type`, `aliases`, `search_text`, and a source anchor.
- Normalize Unicode, case, whitespace, punctuation, aliases, and abbreviations
  for duplicate detection. Merge only entries that share an alias/concept **and**
  have an equivalent normalized statement; retain merged aliases and alternate
  source pointers for audit.
- Do not merge different statements merely because their labels match. A change
  in condition, a negative result, or a conflict remains a separate entry.
- Preserve `uncertainty: "conflict"` when supplied for conflicting statements.
- `knowledge_index.json` exposes stable IDs, aliases, search text, section paths,
  paragraphs, and pages for direct retrieval and later writing.
