# MINIMAL SYNTHETIC EXAMPLE — NOT AN OFFICIAL CASE OR ANSWER

This example demonstrates only the interface and verification workflow. Its two
sentences are invented, its score is not measured, and its schematic output must
not be submitted as a formal case result.

## Synthetic `/input/case.json`

```json
{
  "case_id": "synthetic-minimal",
  "source_language": "en",
  "target_language": "zh",
  "output_contract": {
    "main_result": {"segments": [], "terminology": []},
    "coverage": {},
    "verification": []
  }
}
```

## Synthetic `/input/paper.json`

```json
{
  "paragraphs": [
    {"paragraph_id": "title", "kind": "title", "text": "Thermal conductivity"},
    {"paragraph_id": "p1", "kind": "body", "text": "Thermal conductivity is 5 W [1]."}
  ]
}
```

## Absolute prepare command

```bash
python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output --prepare
```

The prepared result is deliberately `partial`. Copy `source_fingerprint` from the
generated template in a real run. The fingerprint is omitted below only to keep
this schematic example short; supplying the copied value enables stale-source
protection.

## Synthetic `/app/work/annotations.json`

```json
{
  "source_language": "en",
  "target_language": "zh",
  "terminology": [
    {"source": "thermal conductivity", "target": "热导率", "forbidden": ["导热系数"]}
  ],
  "translations": [
    {
      "paragraph_id": "title",
      "translation": "热导率",
      "sentences": [{"sentence_id": "title.s01", "translation": "热导率"}],
      "translation_rationale": "术语表统一译为热导率。",
      "semantic_checks": {},
      "notes": ""
    },
    {
      "paragraph_id": "p1",
      "translation": "热导率为 5 W [1]。",
      "sentences": [{"sentence_id": "p1.s01", "translation": "热导率为 5 W [1]。"}],
      "translation_rationale": "锁定热导率；原样保留 5 W 与引文 [1]。",
      "semantic_checks": {},
      "notes": ""
    }
  ],
  "unclear": []
}
```

## Absolute final command

```bash
python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
```

## Schematic output (synthetic, abridged)

```json
{
  "case_id": "synthetic-minimal",
  "status": "complete",
  "stats": {"paragraphs": 2, "untranslated": 0},
  "main_result": {
    "segments": [
      {"para_id": "title", "source": "Thermal conductivity", "translation": "热导率"},
      {"para_id": "p1", "source": "Thermal conductivity is 5 W [1].", "translation": "热导率为 5 W [1]。"}
    ]
  }
}
```

Actual runs additionally contain unique source anchors/hashes, sentence
verification, terminology occurrence evidence, absolute output/runtime paths, and
all original nested contract fields. Inspect the generated files rather than
assuming this abridged illustration is a complete runtime record. Edit
`/app/output/bilingual.md` or `bilingual.csv` for human review; make substantive
translation corrections in `annotations.json` and rerun so verification is fresh.
