#!/usr/bin/env python3
"""Standard-library tests using only explicitly synthetic data."""
from __future__ import annotations

import codecs
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import unittest

# Never leave bytecode caches when the tests are run locally.
sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
RUN_PATH = SKILL / "scripts" / "run.py"
FIXTURE = HERE / "fixtures" / "synthetic_aggregate.csv"
SPEC = importlib.util.spec_from_file_location("research_data_cleaner_run", RUN_PATH)
cleaner = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(cleaner)


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class CleanerTests(unittest.TestCase):
    def setUp(self):
        # The workspace-local fixed parent also supports sandboxes where the
        # operating system temp directory is intentionally not writable.
        self.root = HERE / "_runtime" / self._testMethodName
        self._remove_tree(self.root)
        self.input = self.root / "input"
        self.work = self.root / "work"
        self.output = self.root / "output"
        self.input.mkdir(parents=True)
        self.work.mkdir(parents=True)
        self.output.mkdir(parents=True)
        self.addCleanup(self._remove_tree, self.root)
        self.write_case()

    @staticmethod
    def _remove_tree(path: Path):
        if not path.exists():
            return
        def make_writable(function, target, _exc_info):
            try:
                os.chmod(target, 0o700 if os.path.isdir(target) else 0o600)
                function(target)
            except OSError:
                pass
        shutil.rmtree(path, onerror=make_writable)
        parent = path.parent
        if parent.name == "_runtime" and parent.exists() and not any(parent.iterdir()):
            parent.rmdir()

    def write_case(self, extra_contract=None):
        contract = {
            "case_id": "SYNTHETIC-CASE-001",
            "cleaned_data": "required synthetic cleaned table artifacts",
            "quality_report": "required synthetic quality report",
            "change_log": "required synthetic audit log",
            "run_log": "required synthetic run log",
            "sources": "required source identities",
            "uncertainty": "required uncertainty list",
            "change_records": "required change records",
        }
        if extra_contract:
            contract.update(extra_contract)
        case = {"case_id": "SYNTHETIC-CASE-001", "nested": {"output_contract": contract}}
        (self.input / "case.json").write_text(json.dumps(case), encoding="utf-8")
        (self.input / "task.md").write_text(
            "# SYNTHETIC TEST ONLY\nNo published or real experimental values; explicit revision2-style aggregate cleaning.\n",
            encoding="utf-8",
        )

    def copy_fixture(self):
        shutil.copyfile(FIXTURE, self.input / "aggregate.csv")

    def write_csv(self, rows, headers=("sample_id", "metric", "value", "unit", "observed_on", "note"), name="aggregate.csv"):
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in headers})
        (self.input / name).write_bytes(codecs.BOM_UTF8 + buffer.getvalue().encode("utf-8"))

    def annotation(self, *, drop_exact=True, value="1"):
        return {
            "schema_version": "1.0",
            "tables": [{
                "name": "aggregate",
                "enabled": True,
                "source": {"path": "aggregate.csv", "format": "csv", "encoding": "utf-8-sig", "delimiter": ","},
                "row_id_field": None,
                "fields": [
                    {
                        "field": "value", "kind": "number", "required": True,
                        "decimal_separator": ".", "thousands_separators": [],
                        "missing_sentinels": ["-999"], "nd_sentinels": ["ND"], "lod_sentinels": ["<LOD"],
                        "valid_min": "0", "valid_max": "20000", "qc_min": "0", "qc_max": "3000",
                        "unit": {
                            "unit_field": "unit", "target_unit": "µg/mL",
                            "aliases": {"mg/L": "mg/L", "µg/mL": "µg/mL"},
                            "conversions": {"mg/L": {"factor": "1000", "add": "0"}},
                        },
                    },
                    {"field": "observed_on", "kind": "date", "required": True, "input_formats": ["%Y-%m-%d", "%Y/%m/%d"]},
                ],
                "duplicates": {
                    "keys": ["sample_id", "metric"],
                    "normalize": {"nfkc": True, "trim": True, "casefold": True},
                    "action": "drop_exact" if drop_exact else "flag",
                    "drop_exact_duplicates": drop_exact,
                },
            }],
        }

    def run_process(self, annotations=None):
        (self.work / "annotations.json").write_text(json.dumps(annotations or self.annotation(), ensure_ascii=False), encoding="utf-8")
        code = cleaner.main(["--input", str(self.input), "--work", str(self.work), "--output", str(self.output)])
        self.assertEqual(code, 0, "scientific/material outcomes must not become CLI failures")
        return load_json(self.output / "result.json")

    def rows(self):
        result = load_json(self.output / "result.json")
        return load_jsonl(self.output / result["tables"]["aggregate"]["jsonl"])

    def by_note(self, fragment):
        matches = [row for row in self.rows() if fragment in row["note"]]
        self.assertEqual(len(matches), 1, fragment)
        return matches[0]

    def test_synthetic_aggregate_classification_duplicates_bounds_and_reconciliation(self):
        self.copy_fixture()
        self.assertTrue(FIXTURE.read_bytes().startswith(codecs.BOM_UTF8), "fixture itself must carry a BOM")
        raw_sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        result = self.run_process()
        self.assertEqual(result["status"], "partial", "physical invalidity and a key conflict must remain uncertain")
        self.assertEqual(result["case_id"], "SYNTHETIC-CASE-001")
        self.assertIn("cleaned_data", result)
        self.assertEqual(len(self.rows()), 9, "only the one explicitly configured exact duplicate is dropped")

        self.assertEqual(self.by_note("baseline")["value"], "1000")
        self.assertEqual(self.by_note("baseline")["value__status"], "valid")
        self.assertEqual(self.by_note("baseline")["observed_on"], "2024-01-01")
        self.assertEqual(self.by_note("scientific notation")["value"], "1", "Decimal scientific notation has no binary-float artifact")
        missing = self.by_note("configured missing")
        self.assertIsNone(missing["value"])
        self.assertEqual(missing["value__raw"], "-999")
        self.assertEqual(missing["value__status"], "missing")
        nd = self.by_note("not detected")
        self.assertIsNone(nd["value"])
        self.assertEqual(nd["value__status"], "not_detected")
        lod = self.by_note("below detection")
        self.assertIsNone(lod["value"])
        self.assertEqual(lod["value__status"], "below_lod")
        zero = self.by_note("true zero")
        self.assertEqual(zero["value"], "0")
        self.assertEqual(zero["value__status"], "zero")
        self.assertNotEqual(zero["value__status"], missing["value__status"])
        conflict = self.by_note("conflicting duplicate")
        self.assertEqual(conflict["value"], "2000", "conflicts are retained, never silently resolved")
        self.assertEqual(conflict["__duplicate_status"], "same_key_conflict")
        outlier = self.by_note("physical out of range")
        self.assertEqual(outlier["value"], "9999000", "physical invalid values are not capped/deleted")
        self.assertEqual(outlier["value__status"], "out_of_range")
        qc = self.by_note("QC flag only")
        self.assertEqual(qc["value"], "4000")
        self.assertEqual(qc["value__status"], "qc_flag")

        report = load_json(self.output / "quality-report.json")
        self.assertTrue(report["reconciliation"]["all_passed"])
        self.assertEqual(report["totals"]["source_rows"], 10)
        self.assertEqual(report["totals"]["emitted_rows"], 9)
        self.assertEqual(report["totals"]["dropped_exact_duplicate_rows"], 1)
        self.assertEqual(report["totals"]["missing"], 1)
        self.assertEqual(report["totals"]["not_detected"], 1)
        self.assertEqual(report["totals"]["below_lod"], 1)
        self.assertEqual(report["totals"]["zero"], 1)
        self.assertEqual(report["totals"]["out_of_range"], 1)
        changes = load_jsonl(self.output / "changes.jsonl")
        self.assertEqual(report["totals"]["changes"], len(changes))
        self.assertTrue(all(all(key in change for key in ("table", "row_id", "field", "original", "cleaned", "action", "reason", "rule", "source")) for change in changes))
        self.assertFalse(any("imput" in change["action"] for change in changes), "no imputation is permitted")
        drops = [change for change in changes if change["action"] == "drop_exact_duplicate"]
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0]["original"]["value"], "1", "dropped source payload remains in change log")
        groups = report["tables"]["aggregate"]["duplicate_groups"]
        self.assertTrue(any(any(member["disposition"] == "dropped" for member in group) for group in groups.values()))
        snapshot_path = self.output / result["tables"]["aggregate"]["original_snapshot"]
        snapshot = load_json(snapshot_path)
        self.assertEqual(len(snapshot["rows"]), 10)
        self.assertEqual(snapshot["raw_file_sha256"], raw_sha)
        raw_copy = self.output / snapshot["immutable_raw_copy"]
        self.assertEqual(hashlib.sha256(raw_copy.read_bytes()).hexdigest(), raw_sha)

    def test_default_duplicates_are_flag_only_and_conflicts_never_drop(self):
        self.copy_fixture()
        self.run_process(self.annotation(drop_exact=False))
        self.assertEqual(len(self.rows()), 10)
        report = load_json(self.output / "quality-report.json")
        self.assertEqual(report["totals"]["dropped_exact_duplicate_rows"], 0)
        baseline_rows = [row for row in self.rows() if row["note"] == "SYNTHETIC baseline"]
        self.assertEqual({row["__duplicate_status"] for row in baseline_rows}, {"kept_first", "exact_duplicate"})
        self.assertEqual(self.by_note("conflicting duplicate")["__duplicate_status"], "same_key_conflict")
        self.assertFalse(any(change["action"] == "drop_exact_duplicate" for change in load_jsonl(self.output / "changes.jsonl")))

    def test_unit_column_and_cleaned_equivalent_duplicates_are_coherent(self):
        rows = [
            {"sample_id": "SYNTHETIC-EQUIV", "metric": "lead", "value": "1", "unit": "mg/L",
             "observed_on": "2024-02-01", "note": "SYNTHETIC equivalent units"},
            {"sample_id": "synthetic-equiv", "metric": "lead", "value": "1000", "unit": "µg/mL",
             "observed_on": "2024/02/01", "note": "SYNTHETIC equivalent units"},
        ]
        self.write_csv(rows)
        annotations = self.annotation(drop_exact=False)
        value_rule = annotations["tables"][0]["fields"][0]
        value_rule["unit"]["aliases"]["ug/mL"] = "µg/mL"
        value_rule["unit"]["conversions"]["µg/mL"] = {"factor": "1", "add": "0"}
        result = self.run_process(annotations)
        emitted = self.rows()
        self.assertEqual(result["status"], "complete")
        self.assertEqual([row["value"] for row in emitted], ["1000", "1000"])
        self.assertEqual([row["unit"] for row in emitted], ["µg/mL", "µg/mL"])
        self.assertEqual(emitted[0]["value__source_unit"], "mg/L")
        self.assertEqual(emitted[1]["value__source_unit"], "µg/mL")
        self.assertEqual(emitted[1]["__duplicate_status"], "equivalent_after_cleaning")
        self.assertEqual(len(emitted), 2, "equivalent but non-identical raw records are never dropped")
        changes = load_jsonl(self.output / "changes.jsonl")
        self.assertTrue(any(change["field"] == "unit" and change["action"] == "normalize_unit_field" for change in changes))
        report = load_json(self.output / "quality-report.json")
        self.assertEqual(report["tables"]["aggregate"]["equivalent_duplicate_nonreference_rows"], 1)

    def test_qc_flag_alone_can_be_complete(self):
        self.write_csv([{"sample_id": "SYNTHETIC-QC", "metric": "lead", "value": "4", "unit": "mg/L", "observed_on": "2024-02-01", "note": "SYNTHETIC QC only"}])
        result = self.run_process()
        self.assertEqual(result["status"], "complete", "handled QC flags alone need not force partial")
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual(self.rows()[0]["value__status"], "qc_flag")
        self.assertEqual(self.rows()[0]["value"], "4000")

    def test_ambiguous_decimal_is_rejected_not_guessed_or_zeroed(self):
        self.write_csv([{"sample_id": "SYNTHETIC-DECIMAL", "metric": "lead", "value": "1,23", "unit": "mg/L", "observed_on": "2024-02-02", "note": "SYNTHETIC ambiguous decimal"}])
        result = self.run_process()
        row = self.rows()[0]
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(row["value"])
        self.assertEqual(row["value__raw"], "1,23")
        self.assertEqual(row["value__status"], "invalid")
        self.assertIn("ambiguous", " ".join(result["uncertainty"]).lower())

    def test_unknown_unit_blocks_completion_and_preserves_raw(self):
        self.write_csv([{"sample_id": "SYNTHETIC-UNIT", "metric": "lead", "value": "2", "unit": "unknown-unit", "observed_on": "2024-02-03", "note": "SYNTHETIC unknown unit"}])
        result = self.run_process()
        row = self.rows()[0]
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(row["value"])
        self.assertEqual(row["value__raw"], "2")
        self.assertEqual(row["value__status"], "unit_unknown")
        self.assertTrue(any(change["action"] == "flag_unknown_unit" for change in load_jsonl(self.output / "changes.jsonl")))

    def test_empty_table_is_partial_with_reconciled_empty_outputs(self):
        self.write_csv([])
        result = self.run_process()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(self.rows(), [])
        report = load_json(self.output / "quality-report.json")
        self.assertEqual(report["totals"]["source_rows"], 0)
        self.assertEqual(report["totals"]["emitted_rows"], 0)
        self.assertTrue(report["reconciliation"]["all_passed"])
        self.assertIn("empty table", " ".join(report["uncertainty"]))

    def test_prepare_emits_inventory_template_raw_snapshot_and_partial_audits(self):
        self.copy_fixture()
        code = cleaner.main(["--input", str(self.input), "--work", str(self.work), "--output", str(self.output), "--prepare"])
        self.assertEqual(code, 0)
        inventory = load_json(self.work / "source-inventory.json")
        template = load_json(self.work / "annotations.template.json")
        self.assertTrue((self.output / "source-inventory.json").is_file())
        self.assertTrue((self.output / "annotations.template.json").is_file())
        self.assertTrue((self.output / "changes.jsonl").is_file())
        self.assertTrue((self.output / "quality-report.json").is_file())
        self.assertEqual(inventory["tables"][0]["record_count"], 10)
        self.assertEqual(inventory["tables"][0]["source"]["delimiter"], ",")
        self.assertEqual(inventory["tables"][0]["source"]["encoding"], "utf-8-sig")
        self.assertFalse(template["tables"][0]["enabled"])
        self.assertTrue(all(rule["kind"] == "text" for rule in template["tables"][0]["fields"]), "prepare must not guess scientific numeric semantics")
        result = load_json(self.output / "result.json")
        self.assertEqual(result["status"], "partial")
        self.assertIn("prepare pass only", " ".join(result["uncertainty"]))
        snapshots = list((self.output / "tables").glob("*/original.snapshot.json"))
        self.assertEqual(len(snapshots), 1)

    def test_prepare_then_process_reuses_original_snapshot_in_same_output(self):
        self.copy_fixture()
        prepare_code = cleaner.main(["--input", str(self.input), "--work", str(self.work), "--output", str(self.output), "--prepare"])
        self.assertEqual(prepare_code, 0)
        snapshot_hash = hashlib.sha256((self.output / "original" / "aggregate.csv").read_bytes()).hexdigest()
        result = self.run_process()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(self.rows()), 9)
        self.assertEqual(hashlib.sha256((self.output / "original" / "aggregate.csv").read_bytes()).hexdigest(), snapshot_hash)
        self.assertTrue(load_json(self.output / "quality-report.json")["reconciliation"]["all_passed"])

    def test_numeric_lod_threshold_is_not_turned_into_measurement(self):
        self.write_csv([{"sample_id": "SYNTHETIC-LOD", "metric": "lead", "value": "<0.05", "unit": "mg/L", "observed_on": "2024-02-04", "note": "SYNTHETIC numeric LOD"}])
        self.run_process()
        row = self.rows()[0]
        self.assertIsNone(row["value"])
        self.assertEqual(row["value__status"], "below_lod")
        self.assertEqual(row["value__raw"], "<0.05")

    def test_optional_precision_uses_decimal_without_float_artifacts(self):
        self.write_csv([{"sample_id": "SYNTHETIC-PRECISION", "metric": "lead", "value": "0.1", "unit": "mg/L", "observed_on": "2024-02-05", "note": "SYNTHETIC precision"}])
        annotations = self.annotation()
        annotations["tables"][0]["fields"][0]["significant_digits"] = 3
        self.run_process(annotations)
        self.assertEqual(self.rows()[0]["value"], "100")

    def test_unknown_required_contract_field_stays_visible_and_forces_partial(self):
        self.write_case({"database_query": "required synthetic database result not supplied"})
        self.write_csv([{"sample_id": "SYNTHETIC-CONTRACT", "metric": "lead", "value": "1", "unit": "mg/L", "observed_on": "2024-02-06", "note": "SYNTHETIC contract"}])
        result = self.run_process()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["database_query"], "required synthetic database result not supplied")
        self.assertIn("database_query", result["unresolved_required_fields"])

    def test_json_schema_output_contract_properties_are_populated(self):
        schema = {
            "type": "object",
            "properties": {
                "cleaned_data": {"type": "object"},
                "quality_report": {"type": "string"},
                "change_records": {"type": "array"},
                "run_log": {"type": "string"},
            },
            "required": ["cleaned_data", "quality_report", "change_records", "run_log"],
        }
        (self.input / "case.json").write_text(json.dumps({
            "case_id": "SYNTHETIC-CASE-001", "output_contract": schema}), encoding="utf-8")
        self.write_csv([{"sample_id": "SYNTHETIC-SCHEMA", "metric": "lead", "value": "1",
                         "unit": "mg/L", "observed_on": "2024-02-06", "note": "SYNTHETIC schema"}])
        result = self.run_process()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["quality_report"], "quality-report.json")
        self.assertIn("aggregate", result["cleaned_data"])
        self.assertNotIn("properties", result)
        self.assertEqual(result["unresolved_required_fields"], [])

    def test_balanced_nested_output_contract_from_task_markdown(self):
        task = 'prefix {"case_id":"SYNTHETIC-TASK","wrapper":{"output_contract":{"cleaned_data":"x","quality_report":"y","change_log":"z","run_log":"r"}}} suffix {not json}'
        contract, source = cleaner.extract_contract({}, task)
        self.assertEqual(source, "task.md balanced JSON")
        self.assertEqual(contract["cleaned_data"], "x")
        self.assertEqual(contract["run_log"], "r")

    def test_decimal_parser_explicit_separators_and_unicode(self):
        self.assertEqual(cleaner.parse_number("−１．２e3", {"decimal_separator": "."}), cleaner.Decimal("-1200"))
        self.assertEqual(cleaner.parse_number("1,25", {"decimal_separator": ","}), cleaner.Decimal("1.25"))
        self.assertEqual(cleaner.parse_number("1,234.50", {"decimal_separator": ".", "thousands_separators": [","]}), cleaner.Decimal("1234.50"))
        self.assertEqual(cleaner.parse_number("1\u00a0234.5", {"decimal_separator": ".", "thousands_separators": ["\u00a0"]}), cleaner.Decimal("1234.5"))
        self.assertEqual(cleaner.decimal_text(cleaner.Decimal("1.2"), 3), "1.20")
        with self.assertRaisesRegex(ValueError, "ambiguous|unconfigured"):
            cleaner.parse_number("1,25", {"decimal_separator": ".", "thousands_separators": []})

    def test_numeric_and_unit_configuration_must_be_explicit(self):
        with self.assertRaisesRegex(cleaner.DataError, "decimal_separator"):
            cleaner.field_rules({"fields": [{"field": "value", "kind": "number"}]})
        rule = {"unit": {"source_unit": "mg/L", "target_unit": "µg/mL", "aliases": {"mg/L": "mg/L"}, "conversions": {"mg/L": {"factor": "1000"}}}}
        with self.assertRaisesRegex(cleaner.DataError, "factor and add"):
            cleaner.unit_conversion(rule, {}, cleaner.Decimal("1"))
        rule["unit"]["conversions"]["mg/L"] = {"factor": "10", "add": "0.5"}
        converted, _source, _target, detail = cleaner.unit_conversion(rule, {}, cleaner.Decimal("2"))
        self.assertEqual(converted, cleaner.Decimal("25"), "conversion order is exactly (raw+add)*factor")
        self.assertEqual(detail["order"], "output=(raw+add)*factor")

    def test_json_and_jsonl_records(self):
        record_json = {"sample_id": "SYNTHETIC-JSON", "metric": "lead", "value": 2.5, "unit": "mg/L", "observed_on": "2024-03-02", "note": "SYNTHETIC JSON"}
        (self.input / "aggregate.json").write_text(json.dumps([record_json], ensure_ascii=False), encoding="utf-8")
        record_jsonl = dict(record_json, sample_id="SYNTHETIC-JSONL", value="3")
        (self.input / "records.jsonl").write_text(json.dumps(record_jsonl, ensure_ascii=False) + "\n", encoding="utf-8")
        first = self.annotation()["tables"][0]
        first["source"] = {"path": "aggregate.json", "format": "json", "encoding": "utf-8"}
        second = json.loads(json.dumps(first, ensure_ascii=False))
        second["name"] = "records"
        second["source"] = {"path": "records.jsonl", "format": "jsonl", "encoding": "utf-8"}
        result = self.run_process({"schema_version": "1.0", "tables": [first, second]})
        self.assertEqual(result["status"], "complete")
        table_one = load_jsonl(self.output / result["tables"]["aggregate"]["jsonl"])
        table_two = load_jsonl(self.output / result["tables"]["records"]["jsonl"])
        self.assertEqual(table_one[0]["value"], "2500", "JSON floats are parsed directly as Decimal, never binary float")
        self.assertEqual(table_two[0]["value"], "3000")

    def test_legacy_semicolon_records_are_explicitly_readable(self):
        # This fixture is generated at runtime and is wholly SYNTHETIC.  It is not
        # a published table or a source of scientific semantics.
        legacy = "sample_id;metric;value;unit;observed_on;note\nSYNTHETIC-L;café;2;mg/L;2024-03-01;SYNTHETIC cp1252\n"
        (self.input / "aggregate.csv").write_bytes(legacy.encode("cp1252"))
        annotations = self.annotation()
        table = annotations["tables"][0]
        table["source"].update({"encoding": "cp1252", "delimiter": ";"})
        table["duplicates"]["keys"] = ["sample_id", "metric"]
        self.run_process(annotations)
        self.assertEqual(self.rows()[0]["metric"], "café")
        self.assertEqual(self.rows()[0]["value"], "2000")

    def tearDown(self):
        # Explicitly fail if the final skill tree accumulated bytecode caches.
        self.assertFalse(list(SKILL.rglob("__pycache__")), "tests must not require or leave __pycache__")


if __name__ == "__main__":
    unittest.main(verbosity=2)
