import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run.py"
SPEC = importlib.util.spec_from_file_location("nanopub_run", SCRIPT)
run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run)
UNSET = object()


class NanopubHarness(unittest.TestCase):
    def setUp(self):
        # tempfile.TemporaryDirectory uses mode 0700, which is not portable to
        # the Windows runner ACLs. A unique default-mode workspace directory is.
        test_root = Path(os.environ.get("NANOPUB_TEST_TMP", str(ROOT / "tests")))
        test_root.mkdir(parents=True, exist_ok=True)
        self.base = test_root / ("runtime-" + uuid.uuid4().hex)
        self.base.mkdir()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.input = self.base / "input"
        self.work = self.base / "work"
        self.output = self.base / "output"
        for directory in (self.input, self.work, self.output):
            directory.mkdir()

    def put_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

    def case(self, paragraphs=None, annotations=UNSET, case=None, task=None, manifest=None):
        default_case = {
            "case_id": "synthetic-case-001",
            "title": "SYNTHETIC test paper (not a real publication)",
            "authors": ["Synthetic Author"],
            "year": "未报告",
            "version": "synthetic-v1",
            "output_contract": {
                "nanopublications": [],
                "sources": [],
                "status": "",
                "uncertainty": [],
                "evidence": [],
            },
        }
        if case:
            default_case.update(case)
        self.put_json(self.input / "case.json", default_case)
        if paragraphs is not None:
            self.put_json(self.input / "paragraphs.json", {"paragraphs": paragraphs})
        if task is not None:
            (self.input / "task.md").write_text(task, encoding="utf-8")
        if manifest is not None:
            self.put_json(self.input / "corpus-manifest.json", manifest)
        if annotations is not UNSET:
            if isinstance(annotations, str):
                (self.work / "annotations.json").write_text(annotations, encoding="utf-8")
            else:
                self.put_json(self.work / "annotations.json", annotations)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = run.main([
                "--input", str(self.input), "--work", str(self.work), "--output", str(self.output)
            ])
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        export = json.loads((self.output / "nanopubs.json").read_text(encoding="utf-8"))
        report = json.loads((self.output / "validation_report.json").read_text(encoding="utf-8"))
        return code, result, export, report, stdout.getvalue()

    @staticmethod
    def paragraph(text, paragraph_id="para-1", **location):
        return {"paragraph_id": paragraph_id, "text": text, **location}

    @staticmethod
    def annotation(text="Alloy A reduced loss by 12% in the synthetic trial under dry conditions.", **changes):
        value = {
            "text": text,
            "subject": "Alloy A",
            "predicate": "reduced",
            "object": "loss by 12%",
            "qualifiers": {
                "condition": "in the synthetic trial under dry conditions",
                "scope": "synthetic trial",
                "polarity": "affirmed",
                "modality": "observed",
            },
            "evidence": [{
                "quote": "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%.",
                "paragraph_id": "para-1",
                "page": 7,
                "strength": "direct",
                "rationale": "The complete sentence states the relation and its condition.",
            }],
            "confidence": {
                "level": "high",
                "rationale": "Synthetic test: exact sentence, explicit subject-to-object direction, and retained condition.",
            },
        }
        value.update(changes)
        return value


class NanopubTests(NanopubHarness):
    def test_direct_annotation_end_to_end_and_contract(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        code, result, export, report, _ = self.case(
            [self.paragraph(quote, page=7, section="Results")],
            {"assertions": [self.annotation()]},
        )
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["case_id"], "synthetic-case-001")
        self.assertIn("output_contract", result)
        self.assertEqual(set(result["output_contract"]), {"nanopublications", "sources", "status", "uncertainty", "evidence"})
        self.assertEqual(result["missing_output_contract_fields"], [])
        self.assertTrue(report["valid"])
        self.assertEqual(report["errors"], [])
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["assertion"]["predicate"], "reduces")
        self.assertEqual(nanopub["assertion"]["direction"], "subject_to_object")
        self.assertEqual(nanopub["assertion"]["qualifiers"]["condition"], "in the synthetic trial under dry conditions")
        self.assertEqual(nanopub["support_status"], "direct")
        evidence = nanopub["evidence"][0]
        self.assertTrue(evidence["verification"]["verified"])
        self.assertEqual(evidence["verification"]["match"], "exact")
        self.assertEqual(evidence["location"]["page"], 7)
        self.assertEqual(evidence["location"]["section"], "Results")
        start = evidence["location"]["char_start"]
        end = evidence["location"]["char_end"]
        self.assertEqual(quote[start:end], evidence["quote"])
        self.assertEqual(nanopub["provenance"]["version"], "synthetic-v1")
        self.assertEqual(nanopub["provenance"]["doi"], "未报告")

    def test_whitespace_match_returns_raw_verbatim_span(self):
        raw = "Method A\nreduced error under Condition X."
        annotation = self.annotation(
            text="Method A reduced error under Condition X.",
            subject="Method A",
            object="error",
            qualifiers={"condition": "under Condition X", "polarity": "affirmed", "modality": "observed"},
            evidence=[{"quote": "Method A reduced error under Condition X.", "paragraph_id": "para-1", "strength": "direct"}],
        )
        _code, result, export, _report, _ = self.case([self.paragraph(raw)], {"assertions": [annotation]})
        self.assertEqual(result["status"], "complete")
        evidence = export["nanopublications"][0]["evidence"][0]
        self.assertEqual(evidence["verification"]["match"], "whitespace-normalized")
        self.assertEqual(evidence["quote"], raw)
        location = evidence["location"]
        self.assertEqual(raw[location["char_start"]:location["char_end"]], raw)

    def test_quote_not_found_never_replaced_by_assertion(self):
        annotation = self.annotation(evidence=[{
            "quote": "This sentence is absent.", "strength": "direct"
        }])
        code, result, export, report, _ = self.case(
            [self.paragraph("A real source sentence is present.")], {"assertions": [annotation]}
        )
        self.assertEqual(code, 0)  # Invalid science is marked, not hidden by a process failure.
        self.assertEqual(result["status"], "partial")
        self.assertTrue(report["valid"])
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["support_status"], "unsupported")
        self.assertEqual(nanopub["evidence"][0]["quote"], "This sentence is absent.")
        self.assertFalse(nanopub["evidence"][0]["verification"]["verified"])
        self.assertIn("quote-not-found", {q["code"] for q in nanopub["quality"]})
        self.assertEqual(nanopub["confidence"]["level"], "low")

    def test_wrong_location_is_not_silently_relocated(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        annotation = self.annotation(evidence=[{"quote": quote, "paragraph_id": "para-2", "strength": "direct"}])
        _code, _result, export, _report, _ = self.case(
            [self.paragraph(quote, "para-1"), self.paragraph("Different text.", "para-2")],
            {"assertions": [annotation]},
        )
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["support_status"], "unsupported")
        self.assertIn("quote-not-found-at-location", {q["code"] for q in nanopub["quality"]})

    def test_ambiguous_quote_requires_a_locator(self):
        quote = "Method A reduced error."
        annotation = self.annotation(
            text=quote, subject="Method A", object="error",
            qualifiers={"polarity": "affirmed", "modality": "observed"},
            evidence=[{"quote": quote, "strength": "direct"}],
        )
        _code, result, export, _report, _ = self.case(
            [self.paragraph(quote, "p-a"), self.paragraph(quote, "p-b")], {"assertions": [annotation]}
        )
        self.assertEqual(result["status"], "partial")
        evidence = export["nanopublications"][0]["evidence"][0]
        self.assertFalse(evidence["verification"]["verified"])
        self.assertTrue(evidence["verification"]["verbatim"])
        self.assertEqual(evidence["verification"]["match_count"], 2)

    def test_multisentence_evidence_requires_minimality_review(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%. An unrelated result follows."
        annotation = self.annotation()
        annotation["evidence"][0]["quote"] = quote
        _code, result, export, report, _ = self.case(
            [self.paragraph(quote, page=7)], {"assertions": [annotation]}
        )
        self.assertEqual(result["status"], "partial")
        self.assertTrue(report["valid"])
        nanopub = export["nanopublications"][0]
        codes = {q["code"] for q in nanopub["quality"]}
        self.assertIn("evidence-not-minimal-multi-sentence", codes)
        self.assertIn("evidence-not-minimal-whole-paragraph", codes)
        self.assertEqual(nanopub["confidence"]["level"], "low")

    def test_missing_evidence_strength_is_not_assumed_direct(self):
        annotation = self.annotation()
        del annotation["evidence"][0]["strength"]
        _code, result, export, report, _ = self.case(
            [self.paragraph(annotation["evidence"][0]["quote"], page=7)], {"assertions": [annotation]}
        )
        self.assertEqual(result["status"], "partial")
        self.assertTrue(report["valid"])
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["evidence"][0]["strength"], "unknown")
        self.assertEqual(nanopub["support_status"], "needs_review")
        self.assertIn("missing-evidence-strength", {q["code"] for q in nanopub["quality"]})

    def test_declared_conflict_is_preserved_as_partial(self):
        annotation = self.annotation(conflict=True)
        _code, result, export, report, _ = self.case(
            [self.paragraph(annotation["evidence"][0]["quote"], page=7)], {"assertions": [annotation]}
        )
        self.assertEqual(result["status"], "partial")
        self.assertTrue(report["valid"])
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["support_status"], "conflict")
        self.assertIn("evidence-conflict", {q["code"] for q in nanopub["quality"]})
        self.assertTrue(nanopub["evidence"][0]["verification"]["verified"])

    def test_inferred_support_requires_specific_rationale(self):
        quote = "The synthetic marker was 40 units in group A and 10 units in group B."
        base = self.annotation(
            text="Group A had a higher synthetic marker than group B.",
            subject="Group A", predicate="has_property", object="a higher synthetic marker than group B",
            qualifiers={"comparator": "group B", "polarity": "affirmed", "modality": "observed"},
            evidence=[{"quote": quote, "paragraph_id": "para-1", "strength": "inferred", "rationale": "The stated values 40 and 10 entail the ordering."}],
            confidence={"level": "medium", "rationale": "The quote is exact; the ordering is an explicit numerical inference."},
        )
        _code, result, export, _report, _ = self.case([self.paragraph(quote)], {"assertions": [base]})
        self.assertEqual(result["status"], "complete")
        self.assertEqual(export["nanopublications"][0]["support_status"], "inferred")

        bad = copy.deepcopy(base)
        bad["evidence"][0]["rationale"] = ""
        code, result, export, report, _ = self.case([self.paragraph(quote)], {"assertions": [bad]})
        self.assertEqual(code, 2)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(report["valid"])  # Serialized inferred evidence without rationale violates the schema invariant.
        self.assertIn("missing-inference-rationale", {q["code"] for q in export["nanopublications"][0]["quality"]})

    def test_compound_assertion_is_flagged_not_mis_split(self):
        quote = "Method A reduced error and increased runtime under Condition X."
        annotation = self.annotation(
            text=quote, subject="Method A", predicate="reduced", object="error and increased runtime under Condition X",
            qualifiers={"condition": "under Condition X", "polarity": "affirmed", "modality": "observed"},
            evidence=[{"quote": quote, "paragraph_id": "para-1", "strength": "direct"}],
        )
        _code, result, export, _report, _ = self.case([self.paragraph(quote)], {"assertions": [annotation]})
        self.assertEqual(result["status"], "partial")
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["assertion"]["atomicity"], "compound")
        self.assertEqual(nanopub["support_status"], "needs_review")
        self.assertIn("possible-compound-assertion", {q["code"] for q in nanopub["quality"]})

    def test_passive_direction_is_not_reversed_automatically(self):
        quote = "Error was reduced by Method A under Condition X."
        annotation = self.annotation(
            text=quote, subject="Error", predicate="was", object="reduced by Method A under Condition X",
            qualifiers={"condition": "under Condition X", "polarity": "affirmed", "modality": "observed"},
            evidence=[{"quote": quote, "paragraph_id": "para-1", "strength": "direct"}],
        )
        _code, result, export, _report, _ = self.case([self.paragraph(quote)], {"assertions": [annotation]})
        self.assertEqual(result["status"], "partial")
        nanopub = export["nanopublications"][0]
        self.assertEqual(nanopub["assertion"]["predicate"], "unmapped")
        self.assertIn("possible-passive-direction", {q["code"] for q in nanopub["quality"]})

    def test_negation_and_symmetric_relation_are_preserved(self):
        quote = "Method A was not associated with Outcome B in the synthetic cohort."
        annotation = self.annotation(
            text=quote, subject="Method A", predicate="associated_with", object="Outcome B",
            qualifiers={"condition": "in the synthetic cohort", "polarity": "negated", "modality": "observed"},
            evidence=[{"quote": quote, "paragraph_id": "para-1", "strength": "direct"}],
        )
        _code, result, export, _report, _ = self.case([self.paragraph(quote)], {"assertions": [annotation]})
        self.assertEqual(result["status"], "complete")
        assertion = export["nanopublications"][0]["assertion"]
        self.assertEqual(assertion["direction"], "symmetric")
        self.assertEqual(assertion["qualifiers"]["polarity"], "negated")

    def test_multi_paper_provenance_follows_paragraph_source_id(self):
        first_quote = "Method A reduced error in synthetic paper A."
        second_quote = "Method B increased throughput in synthetic paper B."
        paragraphs = [
            self.paragraph(first_quote, "p-a", source_id="paper-a"),
            self.paragraph(second_quote, "p-b", source_id="paper-b"),
        ]
        manifest = [
            {"source_id": "paper-a", "title": "Synthetic Paper A", "authors": ["Author A"], "year": 2024, "version": "v1"},
            {"source_id": "paper-b", "title": "Synthetic Paper B", "authors": ["Author B"], "year": 2025, "version": "v2"},
        ]
        annotations = {"assertions": [
            self.annotation(
                text=first_quote, subject="Method A", object="error",
                qualifiers={"scope": "synthetic paper A", "polarity": "affirmed", "modality": "observed"},
                evidence=[{"quote": first_quote, "paragraph_id": "p-a", "strength": "direct"}],
            ),
            self.annotation(
                text=second_quote, subject="Method B", predicate="increased", object="throughput",
                qualifiers={"scope": "synthetic paper B", "polarity": "affirmed", "modality": "observed"},
                evidence=[{"quote": second_quote, "paragraph_id": "p-b", "strength": "direct"}],
            ),
        ]}
        _code, result, export, report, _ = self.case(paragraphs, annotations, manifest=manifest)
        self.assertEqual(result["status"], "complete")
        self.assertTrue(report["valid"])
        first, second = export["nanopublications"]
        self.assertEqual(first["provenance"]["title"], "Synthetic Paper A")
        self.assertEqual(second["provenance"]["title"], "Synthetic Paper B")
        self.assertEqual(second["provenance"]["authors"], ["Author B"])
        self.assertEqual(second["provenance"]["year"], 2025)
        self.assertEqual(second["provenance"]["version"], "v2")
        self.assertEqual(second["evidence"][0]["location"]["source_id"], "paper-b")

    def test_fallback_is_useful_but_honestly_partial(self):
        quote = "Method A reduced error by 10% under Condition X."
        code, result, export, report, _ = self.case([self.paragraph(quote)])
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(report["valid"])
        self.assertEqual(len(export["nanopublications"]), 1)
        self.assertEqual(export["nanopublications"][0]["extraction_mode"], "deterministic_fallback")
        self.assertTrue(any("fallback" in item.lower() for item in result["uncertainty"]))

    def test_malformed_annotations_fail_without_fallback_contamination(self):
        quote = "Method A reduced error by 10% under Condition X."
        code, result, export, report, _ = self.case([self.paragraph(quote)], "{bad json")
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(export["nanopublications"], [])
        self.assertTrue(report["valid"])
        self.assertTrue(any("malformed" in item for item in result["uncertainty"]))

    def test_no_material_produces_valid_unable_to_determine_outputs(self):
        code, result, export, report, _ = self.case(annotations={"assertions": []})
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "unable_to_determine")
        self.assertEqual(result["case_id"], "synthetic-case-001")
        self.assertEqual(export["nanopublications"], [])
        self.assertTrue(report["valid"])
        self.assertTrue((self.output / "nanopubs.json").is_file())

    def test_unknown_contract_fields_are_null_and_partial(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        case = {"output_contract": {"nanopublications": [], "future_required_field": {"type": "string"}}}
        _code, result, _export, _report, _ = self.case(
            [self.paragraph(quote, page=7)], {"assertions": [self.annotation()]}, case=case
        )
        self.assertIn("future_required_field", result)
        self.assertIsNone(result["future_required_field"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["missing_output_contract_fields"], ["future_required_field"])

    def test_json_schema_style_output_contract_uses_properties_not_schema_keys(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        contract = {
            "type": "object",
            "required": ["case_id", "nanopublications", "custom_array"],
            "properties": {
                "case_id": {"type": "string"},
                "nanopublications": {"type": "array"},
                "status": {"type": "string"},
                "custom_array": {"type": "array"},
            },
        }
        _code, result, _export, _report, _ = self.case(
            [self.paragraph(quote, page=7)], {"assertions": [self.annotation()]},
            case={"output_contract": contract},
        )
        self.assertEqual(result["case_id"], "synthetic-case-001")
        self.assertIsInstance(result["nanopublications"], list)
        self.assertEqual(result["custom_array"], [])
        self.assertEqual(result["missing_output_contract_fields"], ["custom_array"])
        self.assertNotIn("properties", result)
        self.assertNotIn("required", result)
        self.assertEqual(result["output_contract"], contract)
        self.assertEqual(result["status"], "partial")

    def test_nested_output_contract_in_task_is_parsed(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        task = 'Example only: {"output_contract": {"nanopublications": [], "nested": {"fields": ["evidence"]}}}'
        _code, result, _export, _report, _ = self.case(
            [self.paragraph(quote, page=7)], {"assertions": [self.annotation()]}, task=task
        )
        self.assertIn("nested", result["output_contract"])
        self.assertEqual(result["output_contract"]["nested"], {"fields": ["evidence"]})
        self.assertIsNone(result["nested"])

    def test_validator_rejects_duplicate_ids_and_bad_locations(self):
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        _code, _result, export, _report, _ = self.case(
            [self.paragraph(quote, page=7)], {"assertions": [self.annotation()]}
        )
        broken = copy.deepcopy(export)
        broken["nanopublications"].append(copy.deepcopy(broken["nanopublications"][0]))
        broken["nanopublications"][0]["evidence"][0]["location"]["char_start"] = "zero"
        report = run.validate_export(broken)
        self.assertFalse(report["valid"])
        self.assertTrue(any("duplicate id" in error for error in report["errors"]))
        self.assertTrue(any("character offsets" in error for error in report["errors"]))
        self.assertTrue(any("stats.assertions" in error for error in report["errors"]))
        semantic = copy.deepcopy(export)
        semantic["nanopublications"][0]["evidence"][0]["strength"] = "inferred"
        semantic_report = run.validate_export(semantic)
        self.assertFalse(semantic_report["valid"])
        self.assertTrue(any("direct status requires only direct evidence" in error for error in semantic_report["errors"]))
        semantic = copy.deepcopy(export)
        semantic["nanopublications"][0]["quality"].append({"code": "synthetic-issue", "message": "Synthetic validator check."})
        semantic_report = run.validate_export(semantic)
        self.assertFalse(semantic_report["valid"])
        self.assertTrue(any("nonempty quality" in error for error in semantic_report["errors"]))

    def test_validate_only_exit_failure(self):
        invalid = self.base / "invalid.json"
        self.put_json(invalid, {"schema": "nanopub/v3", "sources": [], "nanopublications": [], "stats": {"assertions": 0}})
        with contextlib.redirect_stdout(io.StringIO()):
            code = run.main(["--validate-only", str(invalid)])
        self.assertEqual(code, 1)

    def test_reusable_20_assertion_example_is_synthetic_and_valid(self):
        example = ROOT / "examples" / "synthetic-20"
        case_data = json.loads((example / "input" / "case.json").read_text(encoding="utf-8"))
        annotations = json.loads((example / "work" / "annotations.json").read_text(encoding="utf-8"))
        self.assertIn("SYNTHETIC", case_data["example_status"])
        self.assertIn("SYNTHETIC", annotations["example_status"])
        self.assertEqual(len(annotations["assertions"]), 20)
        shutil.copyfile(example / "work" / "annotations.json", self.work / "annotations.json")
        completed = subprocess.run([
            sys.executable, os.fspath(SCRIPT),
            "--input", os.fspath(example / "input"), "--work", os.fspath(self.work), "--output", os.fspath(self.output)
        ], capture_output=True, text=True, timeout=30)
        code = completed.returncode
        self.assertEqual(code, 0, completed.stdout + completed.stderr)
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        export = json.loads((self.output / "nanopubs.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["case_id"], "SYNTHETIC-ONLY-20-001")
        self.assertEqual(len(export["nanopublications"]), 20)
        self.assertTrue(run.validate_export(export)["valid"])
        self.assertEqual({n["support_status"] for n in export["nanopublications"]}, {"direct"})
        self.assertEqual(len({n["identifier"] for n in export["nanopublications"]}), 20)
        for nanopub in export["nanopublications"]:
            self.assertTrue(nanopub["evidence"][0]["verification"]["verified"])
            self.assertIn("synthetic", nanopub["provenance"]["title"].lower())

    def test_optional_jsonschema_validation(self):
        if importlib.util.find_spec("jsonschema") is None:
            self.skipTest("jsonschema is not installed; internal validator still runs")
        import jsonschema
        quote = "In the synthetic trial under dry conditions, Alloy A reduced loss by 12%."
        _code, _result, export, _report, _ = self.case(
            [self.paragraph(quote, page=7)], {"assertions": [self.annotation()]}
        )
        schema = json.loads((ROOT / "assets" / "nanopub.schema.json").read_text(encoding="utf-8"))
        jsonschema.Draft7Validator.check_schema(schema)
        jsonschema.validate(export, schema)


if __name__ == "__main__":
    unittest.main(verbosity=2)
