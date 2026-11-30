#!/usr/bin/env python3
"""Synthetic regression tests; none of these records is an official case answer."""

import contextlib
import csv
import importlib.util
import io
import json
import os
import shutil
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
RUN_PATH = os.path.abspath(os.path.join(HERE, "..", "scripts", "run.py"))
SPEC = importlib.util.spec_from_file_location("translate_paper_run", RUN_PATH)
run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run)
TMP_ROOT = os.path.join(HERE, "_tmp")


def write_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


class TranslatePaperSyntheticTests(unittest.TestCase):
    def setUp(self):
        # Deterministic workspace paths avoid Windows sandbox ACLs on mkdtemp roots.
        self.root = os.path.join(TMP_ROOT, self._testMethodName)
        self.input = os.path.join(self.root, "input")
        self.work = os.path.join(self.root, "work")
        self.output = os.path.join(self.root, "output")
        os.makedirs(self.input, exist_ok=True)
        os.makedirs(self.work, exist_ok=True)
        write_json(os.path.join(self.input, "case.json"), {
            "case_id": "synthetic-only",
            "source_language": "en",
            "target_language": "zh",
        })

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        try:
            os.rmdir(TMP_ROOT)
        except OSError:
            pass

    def invoke(self, prepare=False):
        argv = ["--input", self.input, "--work", self.work, "--output", self.output]
        if prepare:
            argv.append("--prepare")
        with contextlib.redirect_stdout(io.StringIO()):
            code = run.main(argv)
        self.assertEqual(code, 0)
        with open(os.path.join(self.output, "result.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def install_paragraphs(self, paragraphs):
        write_json(os.path.join(self.input, "paper.json"), {"paragraphs": paragraphs})

    def prepare_annotations(self):
        self.invoke(prepare=True)
        with open(os.path.join(self.work, "annotations.template.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def fill_annotations(self, annotations, translations, terminology=None, semantic=True):
        by_id = {item["paragraph_id"]: item for item in annotations["translations"]}
        for pid, value in translations.items():
            item = by_id[pid]
            if isinstance(value, str):
                item["translation"] = value
                # Tests that exercise paragraph-only alignment deliberately leave
                # sentence annotations blank.
                item["sentences"] = []
            else:
                targets = list(value)
                item["translation"] = "\n".join(targets)
                item["sentences"] = [{"sentence_id": sentence["sentence_id"], "translation": targets[index]}
                                     for index, sentence in enumerate(item["sentences"])]
            item["translation_rationale"] = "Synthetic literal translation; locked terms and protected tokens retained."
            if semantic:
                item["semantic_checks"] = {"negation_scope": True, "qualifiers": True,
                                           "relations": True, "pronouns": True}
        annotations["terminology"] = terminology or []
        write_json(os.path.join(self.work, "annotations.json"), annotations)

    def test_full_coverage_nested_contract_title_caption_and_editable_outputs(self):
        case_path = os.path.join(self.input, "case.json")
        write_json(case_path, {
            "case_id": "synthetic-nested-contract",
            "source_language": "en",
            "target_language": "zh",
            "output_contract": {
                "case_id": "",
                "main_result": {"paragraphs": [], "terminology": [], "coverage": {}},
                "evidence": [],
                "source_block": {"source_files": []},
                "quality": {"checks": []},
                "editable": {"markdown_file": "", "csv_file": ""},
                "runtime_command": "",
            },
        })
        self.install_paragraphs([
            {"paragraph_id": "title", "kind": "title",
             "text": "Thermal conductivity in confined films"},
            {"paragraph_id": "body", "kind": "body",
             "text": "The thermal conductivity is 5 W [1], but it is not significant for all samples. The relation is E = mc^2."},
            {"paragraph_id": "caption", "kind": "caption",
             "text": "Figure 2 shows thermal conductivity at 300 K."},
        ])
        # This instruction file deliberately looks like a paper; it must never be selected.
        with open(os.path.join(self.input, "task.md"), "w", encoding="utf-8") as handle:
            handle.write("Fake instruction paragraph\n\nDo not translate this task file.\n")
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {
            "title": ["受限薄膜中的热导率"],
            "body": ["热导率为 5 W [1]，但它并非对所有样品都显著。", "关系为 E = mc^2。"],
            "caption": ["图 2 显示 300 K 下的热导率。"],
        }, terminology=[{"source": "thermal conductivity", "target": "热导率", "forbidden": ["导热系数"]}])
        first = self.invoke()
        self.assertEqual(first["status"], "complete", first["failed_checks"] + first["pending_checks"])
        self.assertEqual(first["coverage"]["source_paragraph_count"], 3)
        self.assertTrue(first["coverage"]["structural_one_to_one"])
        self.assertEqual(len(first["main_result"]["paragraphs"]), 3)
        self.assertEqual(len(first["main_result"]["terminology"]), len(first["terminology"]))
        self.assertTrue(first["main_result"]["coverage"]["structural_one_to_one"])
        self.assertEqual(len(first["quality"]["checks"]), 3)
        self.assertEqual(first["source_block"]["source_files"], [first["sources"]["selected"]])
        self.assertTrue(os.path.isabs(first["runtime_command"].split()[0].strip("'\"")))
        self.assertTrue(os.path.isabs(first["editable"]["markdown_file"]))
        self.assertTrue(os.path.isfile(first["editable"]["csv_file"]))
        by_kind = first["terminology_verification"]["by_kind"]
        self.assertGreater(by_kind["title"]["verified"], 0)
        self.assertGreater(by_kind["body"]["verified"], 0)
        self.assertGreater(by_kind["caption"]["verified"], 0)
        self.assertNotEqual(os.path.basename(first["sources"]["selected"]).lower(), "task.md")
        self.assertEqual(first["sources"]["selected_relative"], "paper.json")
        for filename in ("translation.json", "result.json", "bilingual.md", "bilingual.csv", "review_queue.json"):
            self.assertTrue(os.path.isfile(os.path.join(self.output, filename)), filename)
        with open(os.path.join(self.output, "bilingual.csv"), encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 4)  # title + two body sentences + caption
        anchors = [(s["para_id"], [x["sentence_id"] for x in s["sentences"]]) for s in first["segments"]]
        second = self.invoke()
        self.assertEqual(second["status"], "complete", second["status_reasons"])
        self.assertEqual(anchors, [(s["para_id"], [x["sentence_id"] for x in s["sentences"]])
                                   for s in second["segments"]])
        self.assertEqual(first["source_fingerprint"], second["source_fingerprint"])

    def test_bidirectional_verifier_rejects_changed_and_added_facts(self):
        self.install_paragraphs([{"paragraph_id": "p1",
                                  "text": "The value is 5 nm and not all samples improve [1]."}])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {
            "p1": ["数值为 6 nm，所有样品都改善 [1]，额外 999 Pa。"],
        })
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        verification = result["verification"][0]
        self.assertFalse(verification["numbers_ok"])
        self.assertFalse(verification["units_ok"])
        self.assertFalse(verification["negation_ok"])
        self.assertIn("5", verification["checks"]["numbers_ok"]["missing"])
        self.assertIn("999", verification["checks"]["numbers_ok"]["extra"])
        self.assertIn("Pa", verification["checks"]["units_ok"]["extra"])
        self.assertTrue(any(issue["check"] == "numbers_ok" and issue["extra"]
                            for issue in result["failed_checks"]))

    def test_task_md_is_never_used_as_a_fallback_paper(self):
        # No paper is provided. task.md contains prose that the old loader translated.
        with open(os.path.join(self.input, "task.md"), "w", encoding="utf-8") as handle:
            handle.write("A fake paper title\n\nThis is instruction prose, not a source paper.\n")
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["stats"]["paragraphs"], 0)
        self.assertEqual(result["segments"], [])
        self.assertTrue(any("task.md" in issue["reason"] for issue in result["failed_checks"]))

    def test_duplicate_annotation_ids_never_use_last_write_wins(self):
        self.install_paragraphs([
            {"paragraph_id": "dup", "text": "Alpha source remains distinct."},
            {"paragraph_id": "dup", "text": "Beta source remains distinct."},
        ])
        annotations = self.prepare_annotations()
        by_id = {item["paragraph_id"]: item for item in annotations["translations"]}
        self.assertEqual(set(by_id), {"dup", "dup~2"})
        second = by_id["dup~2"]
        second["translation"] = "第二个来源保持独立。"
        second["sentences"] = [{"sentence_id": second["paragraph_id"] + ".s01",
                                "translation": "第二个来源保持独立。"}]
        second["translation_rationale"] = "Synthetic literal translation."
        # Two conflicting values for dup: neither may be applied.
        annotations["translations"].insert(0, {"paragraph_id": "dup", "translation": "错误覆盖值。"})
        annotations["translations"].insert(1, {"paragraph_id": "dup", "translation": "另一覆盖值。"})
        annotations["terminology"] = []
        write_json(os.path.join(self.work, "annotations.json"), annotations)
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["segments"]), 2)
        segment = {s["para_id"]: s for s in result["segments"]}
        self.assertEqual(segment["dup"]["translation"], "")
        self.assertEqual(segment["dup~2"]["translation"], "第二个来源保持独立。")
        self.assertIn("dup", result["coverage"]["duplicate_annotation_ids"])
        self.assertEqual(len(result["coverage"]["duplicate_source_ids"]), 1)

    def test_invalid_annotations_failure_path_still_delivers_partial_artifacts(self):
        self.install_paragraphs([{"paragraph_id": "p1", "text": "A genuine source paragraph."}])
        self.invoke(prepare=True)
        with open(os.path.join(self.work, "annotations.json"), "w", encoding="utf-8") as handle:
            handle.write("{not valid json")
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["segments"][0]["translation"], "")
        self.assertTrue(any(issue["check"] == "annotations" for issue in result["failed_checks"]))
        self.assertTrue(os.path.isfile(os.path.join(self.output, "bilingual.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.output, "bilingual.csv")))
        self.assertTrue(os.path.isabs(result["runtime"]["script"]))

    def test_sentence_count_mismatch_keeps_text_and_marks_pending_not_complete(self):
        self.install_paragraphs([{"paragraph_id": "p1", "text": "First source sentence. Second source sentence."}])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {"p1": "只有一个译句。"})
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        segment = result["segments"][0]
        self.assertEqual(segment["translation"], "只有一个译句。")
        self.assertEqual(len(segment["sentences"]), 2)
        self.assertFalse(segment["sentence_alignment"]["ok"])
        self.assertTrue(any(issue["check"] == "sentence_alignment" for issue in result["pending_checks"]))
        with open(os.path.join(self.output, "bilingual.csv"), encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["translation"], "只有一个译句。")

    def test_unknown_nested_contract_field_is_not_fabricated_or_hidden(self):
        write_json(os.path.join(self.input, "case.json"), {
            "case_id": "synthetic-unknown-contract",
            "output_contract": {"outer": {"unmapped_required_value": ""}, "segments": []},
        })
        self.install_paragraphs([{"paragraph_id": "p1", "text": "A source sentence."}])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {"p1": ["一个源句。"]})
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["outer"]["unmapped_required_value"])
        self.assertIn("outer.unmapped_required_value", result["unpopulated_contract_fields"])
        self.assertTrue(any(issue["check"] == "output_contract" for issue in result["pending_checks"]))

    def test_caption_terminology_violation_blocks_completion(self):
        self.install_paragraphs([{"paragraph_id": "cap", "kind": "caption",
                                  "text": "Figure 1 shows thermal conductivity."}])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {"cap": ["图 1 显示导热系数。"]},
                              terminology=[{"source": "thermal conductivity", "target": "热导率",
                                            "forbidden": ["导热系数"]}])
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        violations = result["terminology_verification"]["violations"]
        self.assertTrue(any(item["kind"] == "caption" for item in violations))
        self.assertTrue(any(item["issue"].startswith("forbidden alternative") for item in violations))
        self.assertFalse(result["segments"][0]["verification"]["terminology_ok"])

    def test_identical_paragraph_text_is_not_deduplicated(self):
        self.install_paragraphs([
            {"paragraph_id": "first", "text": "Identical source text."},
            {"paragraph_id": "second", "text": "Identical source text."},
        ])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {"first": ["相同的源文本。"], "second": ["相同的源文本。"]})
        result = self.invoke()
        self.assertEqual(result["status"], "complete", result["failed_checks"] + result["pending_checks"])
        self.assertEqual([s["para_id"] for s in result["segments"]], ["first", "second"])
        self.assertEqual(result["stats"]["paragraphs"], 2)
        self.assertNotEqual(result["segments"][0]["source_anchor"]["ordinal"],
                            result["segments"][1]["source_anchor"]["ordinal"])

    def test_decimal_comma_and_range_are_bidirectional_number_checks(self):
        source = "The range is 1,5–2,5 nm."
        good = run.verify_segment(source, "范围为 1,5–2,5 nm。")
        self.assertTrue(good["numbers_ok"], good)
        self.assertTrue(good["units_ok"], good)
        bad = run.verify_segment(source, "范围为 1,5 和 2,5 nm。")
        self.assertFalse(bad["numbers_ok"], bad)
        self.assertTrue(any(token.startswith("range:") for token in bad["checks"]["numbers_ok"]["missing"]))
        added = run.verify_segment("The model holds.", "模型 $E=mc^2$ 成立。")
        self.assertFalse(added["formulas_ok"])
        self.assertTrue(added["checks"]["formulas_ok"]["extra"])

    def test_case_declared_text_source_beats_unrelated_json(self):
        write_json(os.path.join(self.input, "case.json"), {
            "case_id": "synthetic-explicit-source",
            "source_file": "/input/chosen.txt",
        })
        write_json(os.path.join(self.input, "other.json"), {"paragraphs": [
            {"paragraph_id": "wrong", "text": "Unrelated JSON must not be selected."}
        ]})
        with open(os.path.join(self.input, "chosen.txt"), "w", encoding="utf-8") as handle:
            handle.write("The explicitly selected source.")
        paragraphs, info, errors, _warnings = run.load_source(run.discover(self.input), self.work,
                                                             run._loadj(os.path.join(self.input, "case.json")))
        self.assertEqual(errors, [])
        self.assertEqual(info["selected_relative"], "chosen.txt")
        self.assertEqual([p["text"] for p in paragraphs], ["The explicitly selected source."])

    def test_structured_headings_captions_headers_and_rows_all_enter_ledger(self):
        data = {"sections": [{"heading": "Methods", "paragraphs": [
            {"paragraph_id": "m1", "text": "A methods paragraph."}
        ]}], "tables": [{"caption": "Table 1. Results", "headers": ["Sample", "Value"],
                         "rows": [["A", "5"], ["B", "7"]]}]}
        records = run.parse_structured(data, "paper.json", "paper.json")
        self.assertIn("Methods", [r["text"] for r in records])
        self.assertIn("Table 1. Results", [r["text"] for r in records])
        self.assertIn("Sample", [r["text"] for r in records])
        self.assertIn("A\t5", [r["text"] for r in records])
        kinds = {r["kind"] for r in records}
        self.assertTrue({"section_heading", "body", "caption", "table_header", "table_row"}.issubset(kinds))

    def test_repeated_source_term_requires_repeated_target_occurrences(self):
        self.install_paragraphs([{"paragraph_id": "p1",
                                  "text": "Thermal conductivity and thermal conductivity are recorded separately."}])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {"p1": ["热导率被分别记录。"]},
                              terminology=[{"source": "thermal conductivity", "target": "热导率"}])
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        occurrence = result["terminology_verification"]["occurrences"][0]
        self.assertEqual(occurrence["occurrences"], 2)
        self.assertEqual(occurrence["target_occurrences"], 1)
        self.assertFalse(occurrence["target_found"])

    def test_paragraph_and_explicit_sentence_translations_cannot_diverge(self):
        self.install_paragraphs([{"paragraph_id": "p1", "text": "First sentence. Second sentence."}])
        annotations = self.prepare_annotations()
        self.fill_annotations(annotations, {"p1": ["第一句。", "第二句。"]})
        item = annotations["translations"][0]
        item["translation"] = "完全不同的段落译文。"
        write_json(os.path.join(self.work, "annotations.json"), annotations)
        result = self.invoke()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any(issue["check"] == "coverage" and
                            "paragraph sentence translation mismatch" in issue["reason"]
                            for issue in result["failed_checks"]))
        self.assertEqual(result["segments"][0]["translation"], "完全不同的段落译文。")

    def test_formula_citation_qualifier_and_concession_checks(self):
        source = "Although E = mc^2 holds, only about 5% of cases may qualify (Smith et al., 2020) [2]."
        good = "尽管 E = mc^2 成立，但只有约 5% 的情况可能符合条件 (Smith et al., 2020) [2]。"
        bad = "E = mc^2 成立，全部 7% 的情况都符合条件 (Smith et al., 2020) [2]。"
        good_check = run.verify_segment(source, good)
        self.assertTrue(good_check["formulas_ok"], good_check)
        self.assertTrue(good_check["citations_ok"], good_check)
        self.assertTrue(good_check["numbers_ok"], good_check)
        self.assertTrue(good_check["qualifiers_ok"], good_check)
        self.assertTrue(good_check["relations_ok"], good_check)
        bad_check = run.verify_segment(source, bad)
        self.assertFalse(bad_check["numbers_ok"])
        self.assertFalse(bad_check["qualifiers_ok"])
        self.assertFalse(bad_check["relations_ok"])
        self.assertIn("concession", bad_check["checks"]["relations_ok"]["missing"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
