# SYNTHETIC 20-assertion interface example

**All 20 assertions, entities, values, and source sentences in this directory are
fictional. They are not findings from a real paper and must not be cited as
scientific evidence.** The DOI and year are deliberately unreported; no real
identifiers are attached.

This reusable fixture exercises 20 controlled relations, exact evidence binding,
qualifiers, stable identifiers, provenance, and JSON serialization. It is an
interface example, not an official case, benchmark score, or prepared answer.

Installed invocation (writes only to `/app/output`):

```bash
python /skills/weekly-skill/scripts/run.py \
  --input /skills/weekly-skill/examples/synthetic-20/input \
  --work /skills/weekly-skill/examples/synthetic-20/work \
  --output /app/output
```

Expected interface property: 20 `direct` assertions, each with a verified quote
at its `syn-p01`…`syn-p20` paragraph. `result.json.status` should be `complete`
for this synthetic fixture; missing DOI/year remain explicit in `uncertainty`.
