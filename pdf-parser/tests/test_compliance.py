import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pdf_parser_run", SKILL_ROOT / "scripts" / "run.py")
parser = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(parser)


class test_workspace:
    """Use a normal temp dir, or pre-created dirs in restricted Windows sandboxes."""
    def __init__(self, name):
        self.name = name
        self.temporary = None
        self.path = None

    def __enter__(self):
        runtime = os.environ.get("PDF_PARSER_TEST_RUNTIME")
        if runtime:
            self.path = Path(runtime) / self.name
            self.path.mkdir(parents=True, exist_ok=True)
            return self.path
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name)
        return self.path

    def __exit__(self, *args):
        if self.temporary:
            self.temporary.cleanup()


READING = """Synthetic Two Column Paper
Alice Smith; Bob Jones
1 Introduction
Left column first sentence one.
Left column second sentence two.

Table 1: Synthetic results
Method Acc
Time
A
0.90 1.2s
B
0.85 2.0s
C
0.88 1.5s

3 Conclusion
The synthetic test ends here.

2 Results
Right column first sentence three.
Right column second sentence four.
\f"""

LAYOUT = """                      Synthetic Two Column Paper
                         Alice Smith; Bob Jones


1 Introduction                                    2 Results
Left column first sentence one.                   Right column first sentence three.
Left column second sentence two.                  Right column second sentence four.




Table 1: Synthetic results
Method Acc    Time
A       0.90 1.2s
B       0.85 2.0s
C       0.88 1.5s




3 Conclusion
The synthetic test ends here.
\f"""


def caption(block_id, page, text):
    return {"block_id": block_id, "page": page, "type": "caption", "text": text}


def table(block_id, page, rows):
    return {"block_id": block_id, "page": page, "type": "table",
            "text": " | ".join("  ".join(row) for row in rows), "rows": rows}


class ParserComplianceTests(unittest.TestCase):
    def test_known_two_column_table_regression(self):
        primary = parser.parse_raw_text(READING, "synthetic.pdf")
        layout_tables = [b for b in parser.parse_raw_text(LAYOUT, "synthetic.pdf", layout=True)
                         if b["type"] == "table"]
        blocks = parser.merge_continued_tables(
            parser.merge_table_blocks(primary, layout_tables), "synthetic.pdf")
        tables = [b for b in blocks if b["type"] == "table"]
        self.assertEqual(1, len(tables))
        self.assertEqual([
            ["Method", "Acc", "Time"],
            ["A", "0.90", "1.2s"],
            ["B", "0.85", "2.0s"],
            ["C", "0.88", "1.5s"],
        ], tables[0]["rows"])
        texts = [b["text"] for b in blocks]
        self.assertLess(texts.index("Left column first sentence one. Left column second sentence two."),
                        texts.index("Right column first sentence three. Right column second sentence four."))
        audits = parser.audit_reading_order(LAYOUT, "synthetic.pdf")
        self.assertEqual(1, len(audits))
        self.assertTrue(audits[0]["multi_column_detected"])
        self.assertIn("verification required", audits[0]["reading_order"])

    def test_duplicate_pdf_basenames_are_both_discovered_and_parsed(self):
        with test_workspace("duplicates") as root:
            input_dir = root
            with mock.patch.object(parser.os, "walk", return_value=[
                    (str(root / "a"), [], ["paper.pdf"]),
                    (str(root / "b"), [], ["paper.pdf"])]):
                files = parser.discover(str(input_dir))
            self.assertEqual({"a/paper.pdf", "b/paper.pdf"},
                             {key for key in files if key.endswith(".pdf")})
            with mock.patch.object(parser.os, "walk", return_value=[
                    (str(root), [], ["Paper.pdf", "paper.pdf"])]):
                case_files = parser.discover(str(input_dir))
            self.assertEqual({"Paper.pdf", "paper.pdf"}, set(case_files))

            discovered = {
                "a/paper.pdf": str(root / "a-paper.pdf"),
                "b/paper.pdf": str(root / "b-paper.pdf"),
            }

            def fake_extract(path, out_dir, layout=False):
                label = "Alpha" if "a-paper" in path else "Beta"
                return "%s Paper\n\n%s body.\f" % (label, label), None

            with mock.patch.object(parser, "discover", return_value=discovered), \
                    mock.patch.object(parser, "pdf_to_text", side_effect=fake_extract):
                parser.main(["--input", str(input_dir), "--work", str(root),
                             "--output", str(root)])
            parsed = json.loads((root / "parsed.json").read_text(encoding="utf-8"))
            self.assertEqual(["a/paper.pdf", "b/paper.pdf"], parsed["source"])
            self.assertEqual(2, parsed["stats"]["pages"])
            self.assertEqual(4, parsed["stats"]["blocks"])
            self.assertEqual(4, len({b["block_id"] for b in parsed["blocks"]}))
            self.assertEqual({"a/paper.pdf", "b/paper.pdf"},
                             {b["source"] for b in parsed["blocks"]})
            body = " ".join(b["text"] for b in parsed["blocks"])
            self.assertIn("Alpha body.", body)
            self.assertIn("Beta body.", body)

    def test_agent_ocr_override_without_tesseract(self):
        with test_workspace("agent-ocr") as root:
            input_dir = root
            work = root
            (input_dir / "scan.pdf").write_bytes(b"placeholder")
            instruction = "This task instruction must never become paper content."
            (input_dir / "task.md").write_text(instruction, encoding="utf-8")
            (work / "ocr_pages.json").write_text(json.dumps({"pages": [
                {"page": 1, "text": "Recognized Paper\n\n1 Introduction\nReal OCR body."}
            ]}), encoding="utf-8")
            with mock.patch.object(parser, "pdf_to_text", return_value=("\f", None)), \
                    mock.patch.object(parser, "ocr_pdf", return_value=("", "unavailable")) as ocr:
                parser.main(["--input", str(input_dir), "--work", str(work),
                             "--output", str(root)])
                ocr.assert_not_called()
            result = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertEqual("complete", result["status"])
            self.assertIn("agent/tool OCR", result["extraction_method"])
            self.assertTrue(any("Real OCR body." in b["text"] for b in result["blocks"]))
            self.assertTrue(all("OCR" in b["uncertainty"] for b in result["blocks"]))
            self.assertEqual([1], result["ocr_audit"][0]["pages"])
            self.assertNotIn(instruction, (root / "document.md").read_text(encoding="utf-8"))

    def test_incomplete_agent_ocr_is_partial_and_keeps_real_page(self):
        with test_workspace("incomplete-ocr") as root:
            input_dir = root
            work = root
            (input_dir / "scan.pdf").write_bytes(b"placeholder")
            (work / "ocr_pages.json").write_text(json.dumps([
                {"page": 2, "text": "Second page OCR"}
            ]), encoding="utf-8")
            with mock.patch.object(parser, "pdf_to_text", return_value=("\f\f", None)):
                parser.main(["--input", str(input_dir), "--work", str(work),
                             "--output", str(root)])
            result = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertEqual("partial", result["status"])
            self.assertEqual([2], [b["page"] for b in result["blocks"]])
            self.assertEqual([1], result["ocr_audit"][0]["missing_pages"])

    def test_failed_ocr_is_partial_and_never_uses_task_markdown(self):
        with test_workspace("failed-ocr") as root:
            input_dir = root
            (input_dir / "scan.pdf").write_bytes(b"placeholder")
            instruction = "Never substitute these instructions for the paper."
            (input_dir / "task.md").write_text(instruction, encoding="utf-8")
            with mock.patch.object(parser, "pdf_to_text", return_value=("\f", None)), \
                    mock.patch.object(parser, "ocr_pdf", return_value=("", "tesseract unavailable")):
                parser.main(["--input", str(input_dir), "--work", str(root),
                             "--output", str(root)])
            result = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertEqual("partial", result["status"])
            self.assertEqual([], result["blocks"])
            self.assertIn("tesseract unavailable", json.dumps(result["uncertainty"]))
            self.assertNotIn(instruction, (root / "document.md").read_text(encoding="utf-8"))

    def test_ocr_override_rejects_invalid_pages_and_empty_text(self):
        invalid_payloads = [
            [{"page": 0, "text": "wrong page"}],
            [{"page": 1, "text": " "}],
            [{"page": 2, "text": "outside"}],
            [{"page": 1, "text": "one"}, {"page": 1, "text": "duplicate"}],
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload), \
                    mock.patch.object(parser.os.path, "isfile", return_value=True), \
                    mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(payload))):
                raw, error, audit = parser.agent_ocr_pdf("/app/work", "scan.pdf", 1)
                self.assertIsNone(raw)
                self.assertTrue(error)
                self.assertIsNone(audit)
        ambiguous = [{"source": "paper.pdf", "page": 1, "text": "ambiguous"}]
        with mock.patch.object(parser.os.path, "isfile", return_value=True), \
                mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(ambiguous))):
            raw, error, audit = parser.agent_ocr_pdf(
                "/app/work", "a/paper.pdf", 1, require_source=True)
            self.assertIsNone(raw)
            self.assertIn("ambiguous", error)
            self.assertIsNone(audit)

    def test_character_fidelity_audit_flags_bad_formula_glyph(self):
        with test_workspace("formula-fidelity") as root:
            (root / "formula.pdf").write_bytes(b"placeholder")
            raw = "1 Methods\nα = β ± γ\ufffd²   (2.1)\n\nAfter formula.\f"
            with mock.patch.object(parser, "pdf_to_text", return_value=(raw, None)):
                parser.main(["--input", str(root), "--work", str(root),
                             "--output", str(root)])
            result = json.loads((root / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(1, len(result["formulas"]))
            formula = result["formulas"][0]
            expected = "α = β ± γ\ufffd²   (2.1)"
            self.assertEqual(expected, formula["text"])
            self.assertEqual("partial", result["status"])
            self.assertEqual(1, len(result["character_fidelity_audit"]))
            audit = result["character_fidelity_audit"][0]
            self.assertEqual(formula["block_id"], audit["block_id"])
            self.assertEqual(formula["page"], audit["page"])
            self.assertEqual("formula.pdf", audit["source"])
            self.assertEqual("2.1", audit["formula_number"])
            self.assertEqual("review_required", audit["status"])
            self.assertEqual(["U+FFFD"],
                             [item["codepoint"] for item in audit["suspect_characters"]])
            self.assertEqual(expected.index("\ufffd"),
                             audit["suspect_characters"][0]["offset"])
            self.assertIn("review required", result["blocks"][1]["uncertainty"])
            self.assertTrue(any(isinstance(item, dict) and
                                item.get("block_id") == formula["block_id"]
                                for item in result["uncertainty"]))
            self.assertIn(expected, (root / "document.md").read_text(encoding="utf-8"))

        clean = parser.parse_raw_text("α = β ± γ²   (2.1)\f", "clean.pdf")
        clean_audit = parser.audit_character_fidelity(clean, "clean.pdf")
        self.assertEqual("no_suspect_unicode_detected", clean_audit[0]["status"])
        self.assertEqual([], clean_audit[0]["suspect_characters"])
        self.assertNotIn("uncertainty", clean[0])

    def test_continued_table_merges_with_provenance(self):
        header = ["Method", "Value"]
        blocks = [
            caption("b0", 1, "Table 1: Results"),
            table("b1", 1, [header, ["A", "1"]]),
            caption("b2", 2, "Table 1 (continued)"),
            table("b3", 2, [header, ["B", "2"]]),
        ]
        merged = parser.merge_continued_tables(blocks, "paper.pdf")
        tables = [b for b in merged if b["type"] == "table"]
        self.assertEqual(1, len(tables))
        self.assertEqual([header, ["A", "1"], ["B", "2"]], tables[0]["rows"])
        self.assertEqual([1, 2], tables[0]["pages"])
        provenance = tables[0]["continuation_provenance"]
        self.assertEqual(["b1", "b3"],
                         [f["original_block_id"] for f in provenance["fragments"]])
        self.assertEqual(1, provenance["repeated_headers_removed"])
        self.assertIn("continued_caption", {e["type"] for e in provenance["evidence"]})

        raw = ("Table 1: Results\nMethod    Value\nA         0.90\nB         0.85\n\f"
               "Table 1 (continued)\nMethod    Value\nC         0.88\nD         0.80\n\f")
        parsed_blocks = parser.parse_raw_text(raw, "continued.pdf", layout=True)
        parsed_merged = parser.merge_continued_tables(parsed_blocks, "continued.pdf")
        parsed_tables = [b for b in parsed_merged if b["type"] == "table"]
        self.assertEqual(1, len(parsed_tables))
        self.assertEqual([["A", "0.90"], ["B", "0.85"], ["C", "0.88"], ["D", "0.80"]],
                         parsed_tables[0]["rows"][1:])

    def test_same_caption_and_repeated_header_merge_without_continued_word(self):
        header = ["Method", "Value"]
        blocks = [
            caption("b0", 1, "Table 1: Results"),
            table("b1", 1, [header, ["A", "1"]]),
            caption("b2", 2, "Table 1: Results"),
            table("b3", 2, [header, ["B", "2"]]),
        ]
        merged = parser.merge_continued_tables(blocks)
        self.assertEqual(1, sum(b["type"] == "table" for b in merged))

    def test_unrelated_tables_with_same_header_do_not_merge(self):
        header = ["Method", "Value"]
        blocks = [
            caption("b0", 1, "Table 1: Train results"),
            table("b1", 1, [header, ["A", "1"]]),
            caption("b2", 2, "Table 2: Test results"),
            table("b3", 2, [header, ["B", "2"]]),
        ]
        merged = parser.merge_continued_tables(blocks)
        self.assertEqual(2, sum(b["type"] == "table" for b in merged))
        self.assertFalse(any("continuation_provenance" in b for b in merged))

    def test_merged_header_paths_and_unresolved_uncertainty(self):
        lines = [
            "Method                  Performance",
            "Method             Acc         Time",
            "A                  0.90        1.2s",
            "B                  0.85        2.0s",
        ]
        block = table("b0", 1, [parser.table_cells(line) for line in lines])
        block["_layout_lines"] = lines
        entry = parser.table_data_entry(block)
        self.assertEqual("high", entry.get("header_confidence"))
        self.assertEqual(2, entry.get("header_rows"))
        self.assertEqual([{
            "header_row": 0, "text": "Performance", "start_column": 1,
            "end_column": 2, "colspan": 2,
        }], entry.get("merged_headers"))
        self.assertEqual([["Method"], ["Performance", "Acc"], ["Performance", "Time"]],
                         entry.get("column_paths"))
        self.assertEqual([parser.table_cells(line) for line in lines], entry["rows"])

        parsed_table = [b for b in parser.parse_raw_text(
            "Table 1: Grouped results\n" + "\n".join(lines) + "\f",
            "header.pdf", layout=True) if b["type"] == "table"][0]
        self.assertEqual("high", parser.table_data_entry(parsed_table).get("header_confidence"))

        ambiguous = dict(block)
        ambiguous.pop("_layout_lines")
        unresolved = parser.table_data_entry(ambiguous)
        self.assertEqual("unresolved", unresolved.get("header_confidence"))
        self.assertIn("no spanning cells were invented", unresolved["uncertainty"][0])


if __name__ == "__main__":
    unittest.main()
