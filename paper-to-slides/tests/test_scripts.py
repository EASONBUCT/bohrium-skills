"""Synthetic standard-library tests; these are not organizer cases or answers."""

import importlib.util
import json
import os
from pathlib import Path
import posixpath
import shutil
import sys
import tempfile
import unittest
import uuid
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load_module("pts_build", "scripts/build_pptx.py")
render = load_module("pts_render", "scripts/render_preview.py")
result = load_module("pts_result", "scripts/write_result.py")


def synthetic_outline():
    return {
        "case_id": "synthetic-001",
        "paper_title": "SYNTHETIC — not a formal case",
        "max_slides": 2,
        "slides": [{
            "index": 1,
            "claim": "Synthetic exact value: 12.30 ± 0.04 W/m·K",
            "bullets": ["Synthetic conditions: 300–700 K; n = 5"],
            "evidence": [{
                "ref": "Fig. 3A", "kind": "figure", "page": 4,
                "caption": "Synthetic conductivity panel",
                "quote": "Synthetic source: 12.30 ± 0.04 W/m·K at 300 K; 700 K; n = 5.",
                "data_or_illustration": "computed"
            }],
            "transition": "Move from the synthetic method to its evidence",
            "speaker_note": "Ask the audience to compare the marker with the axis before discussing spread.",
            "emphasis": "Keep the trailing zero and uncertainty visible",
            "backup_evidence": ["Fig. 3A (paper p. 4): Synthetic conductivity panel"],
            "layout": "bullets"
        }]
    }


def make_zip(path):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'/>")


@contextmanager
def temporary_directory():
    """Ordinary mkdir also works in restrictive Windows sandboxed test runners."""
    path = os.path.join(tempfile.gettempdir(), "pts-test-" + uuid.uuid4().hex)
    os.mkdir(path)
    try:
        yield path
    finally:
        shutil.rmtree(path)


class FallbackPackageTests(unittest.TestCase):
    def test_valid_relationships_native_notes_and_exact_evidence(self):
        with temporary_directory() as tmp:
            prepared, warnings = build.prepare_outline(synthetic_outline())
            self.assertEqual([], warnings)
            out = os.path.join(tmp, "deck.pptx")
            backend, metadata = build.build_minimal_pptx(prepared, out, 2, warnings)
            self.assertEqual("stdlib-pptx", backend)
            self.assertEqual(1, metadata["output_slide_count"])
            with zipfile.ZipFile(out) as zf:
                names = set(zf.namelist())
                for name in names:
                    if name.endswith(".xml") or name.endswith(".rels"):
                        ET.fromstring(zf.read(name))
                    if name.endswith(".rels"):
                        root = ET.fromstring(zf.read(name))
                        ids = [node.attrib["Id"] for node in root]
                        self.assertEqual(len(ids), len(set(ids)), "duplicate relationship IDs in " + name)
                        if name == "_rels/.rels":
                            source_dir = ""
                        else:
                            source_dir = name.split("/_rels/")[0]
                        for node in root:
                            if node.attrib.get("TargetMode") == "External":
                                continue
                            target = posixpath.normpath(posixpath.join(source_dir, node.attrib["Target"]))
                            self.assertIn(target, names, "%s -> %s" % (name, target))

                ns = {
                    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
                    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
                    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
                    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
                }
                presentation = ET.fromstring(zf.read("ppt/presentation.xml"))
                rels = ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
                targets = {node.attrib["Id"]: node.attrib["Target"] for node in rels}
                slide_id = presentation.find("p:sldIdLst/p:sldId", ns)
                self.assertEqual("slides/slide1.xml", targets[slide_id.attrib["{%s}id" % ns["r"]]])

                slide_root = ET.fromstring(zf.read("ppt/slides/slide1.xml"))
                slide_text = "\n".join(node.text or "" for node in slide_root.findall(".//a:t", ns))
                self.assertIn("12.30 ± 0.04 W/m·K", slide_text)
                self.assertIn("300–700 K; n = 5", slide_text)
                self.assertIn("Fig. 3A (paper p. 4)", slide_text)

                notes_root = ET.fromstring(zf.read("ppt/notesSlides/notesSlide1.xml"))
                notes_text = "\n".join(node.text or "" for node in notes_root.findall(".//a:t", ns))
                self.assertIn("Ask the audience to compare", notes_text)
                self.assertIn("Backup: Fig. 3A (paper p. 4)", notes_text)
                note_ph = notes_root.find(".//p:ph", ns)
                self.assertEqual("body", note_ph.attrib["type"])

            evidence = build.derive_evidence_map(prepared)
            self.assertEqual("synthetic-001", evidence["case_id"])
            self.assertEqual("Fig. 3A", evidence["slides"][0]["evidence"][0]["ref"])
            self.assertEqual([], evidence["slides"][0]["fidelity"]["unanchored_numeric_tokens"])
            if importlib.util.find_spec("pptx") is not None:
                from pptx import Presentation
                reopened = Presentation(out)
                self.assertEqual(1, len(reopened.slides))
                self.assertIn("Ask the audience to compare",
                              reopened.slides[0].notes_slide.notes_text_frame.text)
                self.assertIn("12.30 ± 0.04 W/m·K", reopened.slides[0].shapes.title.text)

    def test_duplicative_note_is_not_copied(self):
        outline = synthetic_outline()
        outline["slides"][0].pop("emphasis")
        outline["slides"][0]["speaker_note"] = outline["slides"][0]["claim"]
        prepared, warnings = build.prepare_outline(outline)
        self.assertTrue(any("duplicative speaker note" in warning for warning in warnings))
        note = prepared["slides"][0]["_composed_note"]
        self.assertNotIn("Speaker prompt:", note)
        self.assertIn("Emphasis:", note)
        self.assertIn("Backup:", note)

    def test_unit_mismatch_is_flagged_even_when_digits_match(self):
        outline = synthetic_outline()
        outline["slides"][0]["claim"] = "Synthetic altered unit: 12.30 ± 0.04 mW"
        prepared, warnings = build.prepare_outline(outline)
        fidelity = prepared["slides"][0]["_fidelity"]
        self.assertEqual([], fidelity["unanchored_numeric_tokens"])
        self.assertIn("0.04 mW", fidelity["unanchored_measurement_tokens"])
        self.assertTrue(any("number+unit" in warning for warning in warnings))

    def test_slide_cap_and_figure_identity_fail_instead_of_silent_mismatch(self):
        outline = synthetic_outline()
        outline["slides"].append(dict(outline["slides"][0], index=2))
        with self.assertRaises(build.BuildError) as caught:
            build.prepare_outline(outline, max_slides=1)
        self.assertEqual("slide_count_exceeded", caught.exception.code)

        outline = synthetic_outline()
        outline["slides"][0]["image"] = "missing.png"
        outline["slides"][0]["image_ref"] = "Fig. 9"
        with self.assertRaises(build.BuildError) as caught:
            build.prepare_outline(outline)
        self.assertEqual("figure_identity_unresolved", caught.exception.code)


class TemplateFailureTests(unittest.TestCase):
    def test_supplied_master_never_falls_back_and_partial_reports_survive(self):
        with temporary_directory() as tmp:
            outline_path = os.path.join(tmp, "outline.json")
            template_path = os.path.join(tmp, "master.pptx")
            out_path = os.path.join(tmp, "output", "deck.pptx")
            make_zip(template_path)
            Path(outline_path).write_text(json.dumps(synthetic_outline()), encoding="utf-8")
            with mock.patch.dict(sys.modules, {"pptx": None}):
                code = build.main(["--outline", outline_path, "--template", template_path,
                                   "--out", out_path])
            self.assertEqual(2, code)
            self.assertFalse(os.path.exists(out_path), "generic fallback must not replace supplied master")
            report = json.loads(Path(tmp, "output", "build_report.json").read_text(encoding="utf-8"))
            self.assertEqual("template_backend_unavailable", report["error_code"])
            evidence = json.loads(Path(tmp, "output", "evidence_map.json").read_text(encoding="utf-8"))
            self.assertEqual("synthetic-001", evidence["case_id"])


@unittest.skipUnless(importlib.util.find_spec("pptx") is not None, "python-pptx not installed")
class PythonPptxIntegrationTests(unittest.TestCase):
    def test_real_master_fitted_figure_and_native_notes(self):
        from pptx import Presentation
        from pptx.util import Inches
        from PIL import Image

        with temporary_directory() as tmp:
            template = os.path.join(tmp, "master.pptx")
            source = Presentation()
            source.slide_width = Inches(10)
            source.slide_height = Inches(7.5)
            source.save(template)
            Image.new("RGB", (200, 100), (40, 90, 160)).save(os.path.join(tmp, "figure.png"))
            outline = synthetic_outline()
            outline["slides"][0].update({"layout": "bullets_figure", "image": "figure.png",
                                         "image_ref": "Fig. 3A"})
            outline_path = os.path.join(tmp, "outline.json")
            out = os.path.join(tmp, "output", "deck.pptx")
            Path(outline_path).write_text(json.dumps(outline), encoding="utf-8")
            code = build.main(["--outline", outline_path, "--template", template, "--out", out])
            self.assertEqual(0, code)
            report = json.loads(Path(tmp, "output", "build_report.json").read_text(encoding="utf-8"))
            self.assertEqual("python-pptx", report["backend"])
            for check in ("slide_size_preserved", "theme_parts_preserved",
                          "master_parts_preserved", "layout_parts_preserved"):
                self.assertTrue(report["template_checks"][check], check)
            deck = Presentation(out)
            self.assertEqual(1, len(deck.slides))
            self.assertEqual((source.slide_width, source.slide_height),
                             (deck.slide_width, deck.slide_height))
            slide = deck.slides[0]
            self.assertIn("Ask the audience", slide.notes_slide.notes_text_frame.text)
            self.assertIn("Backup: Fig. 3A", slide.notes_slide.notes_text_frame.text)
            pictures = [shape for shape in slide.shapes if shape.shape_type == 13]
            self.assertEqual(1, len(pictures))
            self.assertGreater(pictures[0].left, 0)
            self.assertGreater(pictures[0].top, 0)
            self.assertAlmostEqual(2.0, pictures[0].width / pictures[0].height, places=3)
            bodies = [shape for shape in slide.shapes if getattr(shape, "has_text_frame", False)
                      and "Synthetic conditions:" in shape.text]
            self.assertEqual(1, len(bodies))
            self.assertGreater(bodies[0].width, 0)
            self.assertGreater(bodies[0].height, 0)
            all_text = "\n".join(shape.text for shape in slide.shapes if getattr(shape, "has_text_frame", False))
            self.assertIn("Evidence: Fig. 3A (paper p. 4)", all_text)
            self.assertIn("Synthetic conductivity panel", all_text)
            self.assertIn("12.30 ± 0.04 W/m·K", all_text)

    def test_starting_deck_adapts_only_target_slide(self):
        from pptx import Presentation

        with temporary_directory() as tmp:
            starting = os.path.join(tmp, "starting.pptx")
            source = Presentation()
            first = source.slides.add_slide(source.slide_layouts[1])
            first.shapes.title.text = "Untouched synthetic slide"
            first.placeholders[1].text = "Keep this body"
            second = source.slides.add_slide(source.slide_layouts[1])
            second.shapes.title.text = "Adapt this synthetic slide"
            second.placeholders[1].text = "Old body"
            source.save(starting)
            outline = synthetic_outline()
            outline["max_slides"] = 2
            outline["slides"][0]["target_slide"] = 2
            outline_path = os.path.join(tmp, "outline.json")
            out = os.path.join(tmp, "output", "deck.pptx")
            Path(outline_path).write_text(json.dumps(outline), encoding="utf-8")
            code = build.main(["--outline", outline_path, "--starting-deck", starting, "--out", out])
            self.assertEqual(0, code)
            deck = Presentation(out)
            self.assertEqual(2, len(deck.slides))
            self.assertEqual("Untouched synthetic slide", deck.slides[0].shapes.title.text)
            self.assertEqual("Keep this body", deck.slides[0].placeholders[1].text)
            self.assertEqual(outline["slides"][0]["claim"], deck.slides[1].shapes.title.text)
            self.assertIn("Ask the audience", deck.slides[1].notes_slide.notes_text_frame.text)
            report = json.loads(Path(tmp, "output", "build_report.json").read_text(encoding="utf-8"))
            self.assertEqual([{"index": 1, "action": "adapted", "target_slide": 2}],
                             report["changed_slides"])


class RenderFailureTests(unittest.TestCase):
    def test_missing_renderers_create_no_fake_previews_and_honest_partial(self):
        with temporary_directory() as tmp:
            deck = os.path.join(tmp, "deck.pptx")
            make_zip(deck)
            out = os.path.join(tmp, "preview")
            report_path = os.path.join(tmp, "render_report.json")
            with mock.patch.object(render.shutil, "which", return_value=None):
                code = render.main(["--deck", deck, "--out", out, "--report", report_path,
                                    "--require-render"])
            self.assertEqual(2, code)
            report = json.loads(Path(report_path).read_text(encoding="utf-8"))
            self.assertEqual("partial", report["status"])
            self.assertEqual("skipped", report["pdf_status"])
            self.assertEqual("skipped", report["png_status"])
            self.assertIsNone(report["pdf"])
            self.assertEqual([], report["pages"])
            self.assertFalse(os.path.exists(os.path.join(out, "deck.pdf")))
            self.assertEqual([], list(Path(out).glob("*.png")))


    def test_failed_conversion_cannot_reuse_stale_previews(self):
        with temporary_directory() as tmp:
            deck = os.path.join(tmp, "deck.pptx")
            make_zip(deck)
            out = os.path.join(tmp, "preview")
            os.mkdir(out)
            stale_pdf = os.path.join(out, "deck.pdf")
            stale_png = os.path.join(out, "page_01.png")
            Path(stale_pdf).write_bytes(b"stale synthetic PDF")
            Path(stale_png).write_bytes(b"stale synthetic PNG")

            def which(name):
                return "synthetic-soffice" if name in ("soffice", "libreoffice") else None

            with mock.patch.object(render.shutil, "which", side_effect=which), \
                    mock.patch.object(render, "run", return_value=(1, "", "synthetic renderer failure")):
                code = render.main(["--deck", deck, "--out", out])
            self.assertEqual(0, code)
            report = json.loads(Path(out, "render_report.json").read_text(encoding="utf-8"))
            self.assertEqual("failed", report["pdf_status"])
            self.assertIsNone(report["pdf"])
            self.assertFalse(os.path.exists(stale_pdf))
            self.assertFalse(os.path.exists(stale_png))


class ResultContractTests(unittest.TestCase):
    def test_all_declared_fields_and_render_failure_downgrade(self):
        with temporary_directory() as tmp:
            outline_path = os.path.join(tmp, "outline.json")
            case_path = os.path.join(tmp, "case.json")
            task_path = os.path.join(tmp, "task.md")
            values_path = os.path.join(tmp, "values.json")
            deck_path = os.path.join(tmp, "deck.pptx")
            render_path = os.path.join(tmp, "render_report.json")
            out_path = os.path.join(tmp, "result.json")
            Path(outline_path).write_text(json.dumps(synthetic_outline()), encoding="utf-8")
            Path(case_path).write_text(json.dumps({"case_id": "synthetic-001"}), encoding="utf-8")
            Path(task_path).write_text(
                "# Synthetic contract\n```json\n{\"output_contract\": "
                "{\"editable_pptx\": \"file\", \"evidence_mapping\": \"file\", \"render_record\": \"record\"}}\n```\n",
                encoding="utf-8")
            Path(values_path).write_text(json.dumps({"editable_pptx": deck_path}), encoding="utf-8")
            make_zip(deck_path)
            Path(render_path).write_text(json.dumps({"status": "partial", "pdf_status": "skipped",
                                                       "png_status": "skipped", "pages": []}), encoding="utf-8")
            code = result.main(["--outline", outline_path, "--case", case_path, "--task", task_path,
                                "--output-contract", "@" + values_path, "--deck", deck_path,
                                "--render-report", render_path, "--status", "complete", "--out", out_path])
            self.assertEqual(0, code)
            payload = json.loads(Path(out_path).read_text(encoding="utf-8"))
            self.assertEqual("synthetic-001", payload["case_id"])
            self.assertEqual("partial", payload["status"])
            for field in ("editable_pptx", "evidence_mapping", "render_record"):
                self.assertIn(field, payload)
            self.assertIsNone(payload["evidence_mapping"])
            self.assertIsNone(payload["render_record"])
            self.assertTrue(any(issue["kind"] == "missing_output_field" for issue in payload["issues"]))
            self.assertTrue(any(issue["kind"] == "render_unavailable" for issue in payload["issues"]))

    def test_case_id_mismatch_is_rejected(self):
        with temporary_directory() as tmp:
            outline_path = os.path.join(tmp, "outline.json")
            case_path = os.path.join(tmp, "case.json")
            out_path = os.path.join(tmp, "result.json")
            Path(outline_path).write_text(json.dumps(synthetic_outline()), encoding="utf-8")
            Path(case_path).write_text(json.dumps({"case_id": "different-case"}), encoding="utf-8")
            code = result.main(["--outline", outline_path, "--case", case_path, "--out", out_path])
            self.assertEqual(2, code)
            self.assertFalse(os.path.exists(out_path))


if __name__ == "__main__":
    unittest.main()
