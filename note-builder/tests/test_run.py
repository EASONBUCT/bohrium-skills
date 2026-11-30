"""Synthetic regression tests for note-builder; no official case content."""

import copy
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run  # noqa: E402


PAPER = {
    "sections": [
        {"id": "h-intro", "title": "1 Introduction", "page": 1, "paragraphs": [
            {"id": "intro-1", "text": "We investigate whether synthetic anchors improve verification. This question matters for reusable notes."}
        ]},
        {"id": "h-method", "title": "2 Method", "page": 2, "paragraphs": [
            {"id": "method-1", "text": "We propose a verifier with exact quote matching. Under the fixed split, the verifier uses exact matching."}
        ], "sections": [
            {"id": "h-data", "title": "2.1 Data", "page": 2, "paragraphs": [
                {"id": "data-1", "text": "We use 20 synthetic records under a fixed split. The records contain exact quotations."}
            ]}
        ]},
        {"id": "h-results", "title": "3 Results", "page": 3, "paragraphs": [
            {"id": "res-1", "text": "Under the fixed split, accuracy increased from 70% to 75%. The result is limited to the fixed split."}
        ]},
        {"id": "h-conclusion", "title": "4 Conclusion", "page": 4, "paragraphs": [
            {"id": "conc-1", "text": "We conclude that the verifier improves evidence checking on synthetic records. The study is limited to synthetic records."}
        ]}
    ]
}

CARD = {
    "research_question": {"text": "The study asks whether synthetic anchors improve verification.",
                          "section": "1 Introduction", "paragraph_id": "intro-1", "page": 1,
                          "quote": "We investigate whether synthetic anchors improve verification."},
    "data": {"text": "Twenty synthetic records under a fixed split.",
             "section": "2.1 Data", "paragraph_id": "data-1", "page": 2,
             "quote": "We use 20 synthetic records under a fixed split."},
    "method": {"text": "A verifier using exact quote matching.",
               "section": "2 Method", "paragraph_id": "method-1", "page": 2,
               "quote": "We propose a verifier with exact quote matching."},
    "conditions": {"text": "The fixed split is the evaluation condition.",
                   "section": "2 Method", "paragraph_id": "method-1", "page": 2,
                   "quote": "Under the fixed split, the verifier uses exact matching."},
    "findings": {"text": "Accuracy rose from 70% to 75% under the fixed split.",
                 "section": "3 Results", "paragraph_id": "res-1", "page": 3,
                 "quote": "Under the fixed split, accuracy increased from 70% to 75%."},
    "conclusion": {"text": "The verifier improves evidence checking on synthetic records.",
                   "section": "4 Conclusion", "paragraph_id": "conc-1", "page": 4,
                   "quote": "We conclude that the verifier improves evidence checking on synthetic records."},
    "limitations": {"text": "Only synthetic records were studied.",
                    "section": "4 Conclusion", "paragraph_id": "conc-1", "page": 4,
                    "quote": "The study is limited to synthetic records."}
}

CONTRACT = {
    "type": "object",
    "properties": {
        "case_id": {"type": "string"}, "status": {"type": "string"},
        "structured_notes": {"type": "string"}, "research_question": {"type": "string"},
        "method_conditions": {"type": "string"}, "conclusion": {"type": "string"},
        "evidence": {"type": "array"}, "sections": {"type": "array"},
        "knowledge": {"type": "array"}
    },
    "required": ["case_id", "status", "structured_notes", "research_question",
                 "method_conditions", "conclusion", "evidence", "sections", "knowledge"]
}


def annotations():
    return {
        "card": copy.deepcopy(CARD),
        "knowledge_points": [
            {"concept": "Accuracy", "aliases": ["Acc."], "type": "conclusion",
             "statement": "Accuracy improved under the fixed split.", "section": "3 Results",
             "paragraph_id": "res-1", "page": 3,
             "quote": "Under the fixed split, accuracy increased from 70% to 75%."},
            {"concept": "Acc", "aliases": ["Accuracy"], "type": "conclusion",
             "statement": "Accuracy improved under the fixed split.", "section": "3 Results",
             "paragraph_id": "res-1", "page": 3,
             "quote": "Under the fixed split, accuracy increased from 70% to 75%."}
        ]
    }


@contextmanager
def test_directory(name):
    """Use pre-created writable directories; clean generated files afterwards."""
    root = Path(__file__).resolve().parent / "runtime" / name
    try:
        yield str(root)
    finally:
        for path in root.rglob("*"):
            if path.is_file() and path.name != ".keep":
                path.unlink()


class NoteBuilderRegressionTest(unittest.TestCase):
    def execute(self, root, anno=None, paper=PAPER, contract=CONTRACT):
        input_dir, work_dir, output_dir = Path(root) / "input", Path(root) / "work", Path(root) / "output"
        input_dir.mkdir(exist_ok=True)
        work_dir.mkdir(exist_ok=True)
        case = {"case_id": "synthetic-only", "title": "Synthetic Evidence Paper",
                "output_contract": contract,
                "task": "TASK_ONLY_TOKEN embedded assignment text must never become scientific evidence."}
        (input_dir / "case.json").write_text(json.dumps(case), encoding="utf-8")
        (input_dir / "task.md").write_text(
            "TASK_ONLY_TOKEN\n\nThis is assignment text, not a paper.\n\n" +
            "A fabricated result of 999% must never enter the notes.", encoding="utf-8")
        if paper is not None:
            (input_dir / "material.json").write_text(json.dumps(paper), encoding="utf-8")
        if anno is not None:
            (work_dir / "annotations.json").write_text(json.dumps(anno), encoding="utf-8")
        exit_code = run.main(["--input", str(input_dir), "--work", str(work_dir),
                              "--output", str(output_dir)])
        self.assertEqual(exit_code, 0)
        result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))
        notes_md = (output_dir / "notes.md").read_text(encoding="utf-8")
        return result, notes_md, output_dir

    def test_valid_hierarchy_alias_dedup_and_contract_population(self):
        with test_directory("valid") as root:
            result, notes_md, output_dir = self.execute(root, annotations())
            self.assertEqual(result["status"], "complete", result["uncertainty"])
            titles = [section["section"] for section in result["sections"]]
            self.assertEqual(titles, ["1 Introduction", "2 Method", "2.1 Data",
                                      "3 Results", "4 Conclusion"])
            child = next(section for section in result["sections"] if section["section"] == "2.1 Data")
            parent = next(section for section in result["sections"] if section["section"] == "2 Method")
            self.assertEqual(child["section_path"], ["2 Method", "2.1 Data"])
            self.assertEqual(child["parent_id"], parent["id"])
            self.assertEqual(len(result["knowledge_points"]), 1)
            self.assertIn("Acc", result["knowledge_points"][0]["aliases"])
            self.assertTrue(result["knowledge_points"][0]["search_text"])
            for key in CONTRACT["required"]:
                self.assertNotIn(result[key], (None, "", [], {}), key)
            self.assertEqual(result["research_question"], CARD["research_question"]["text"])
            self.assertEqual(result["method_conditions"], CARD["conditions"]["text"])
            self.assertIn("# Synthetic Evidence Paper", result["structured_notes"])
            self.assertNotIn("TASK_ONLY_TOKEN", notes_md)
            self.assertTrue((output_dir / "knowledge_index.json").is_file())

    def test_invalid_quote_is_not_laundered_and_wrong_section_fails(self):
        with test_directory("invalid") as root:
            anno = annotations()
            anno["knowledge_points"][0]["quote"] = "FABRICATED_QUOTE_NOT_IN_SOURCE"
            anno["knowledge_points"].append({
                "concept": "Result location", "statement": "A distinct audit entry.",
                "section": "2 Method", "section_path": ["3 Results"],
                "paragraph_id": "res-1", "page": 3,
                "quote": "Under the fixed split, accuracy increased from 70% to 75%."
            })
            result, notes_md, _ = self.execute(root, anno)
            self.assertEqual(result["status"], "partial")
            bad_quote = next(e for e in result["evidence_map"]
                             if e["kind"] == "knowledge_point" and e["label"] == "Accuracy")
            self.assertFalse(bad_quote["evidence_valid"])
            self.assertEqual(bad_quote["quote"], "FABRICATED_QUOTE_NOT_IN_SOURCE")
            self.assertIn("quote is not a verbatim span of the anchored paragraph",
                          bad_quote["validation_errors"])
            wrong_section = next(e for e in result["evidence_map"]
                                 if e["kind"] == "knowledge_point" and e["label"] == "Result location")
            self.assertFalse(wrong_section["evidence_valid"])
            self.assertIn("section does not match source paragraph", wrong_section["validation_errors"])
            self.assertNotIn("page does not match source paragraph", wrong_section["validation_errors"])
            self.assertIn("evidence", " ".join(result["uncertainty"]))
            self.assertNotIn("TASK_ONLY_TOKEN", notes_md)

    def test_only_assignment_text_produces_honest_empty_partial(self):
        with test_directory("empty") as root:
            result, notes_md, _ = self.execute(root, annotations(), paper=None)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["sources"]["paragraphs"], 0)
            self.assertEqual(result["sources"]["files"], [])
            self.assertEqual(result["sections"], [])
            self.assertNotIn("TASK_ONLY_TOKEN", notes_md)
            self.assertIn("task.md", result["diagnostics"]["excluded_as_paper_source"])
            self.assertTrue(any("task.md" in warning for warning in result["uncertainty"]))


if __name__ == "__main__":
    unittest.main()
