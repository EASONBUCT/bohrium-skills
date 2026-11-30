import copy
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET


SKILL_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = SKILL_ROOT / "scripts" / "run.py"
SPEC = importlib.util.spec_from_file_location("kg_builder_run", str(MODULE_PATH))
kg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kg)


PRIMARY_PARAGRAPHS = [
    {"paragraph_id": "p1", "text": "Alpha method uses material X."},
    {"paragraph_id": "p2", "text": "Alpha method achieved 10% under condition A."},
]
SECONDARY_PARAGRAPHS = [
    {"paragraph_id": "s1", "text": "Beta method uses material Y."},
    {"paragraph_id": "s2", "text": "Beta method achieved 20% under condition B."},
]


def base_annotations():
    return {
        "nodes": [
            {"id": "p-alpha", "label": "Alpha method", "type": "method",
             "source_id": "primary", "paragraph_id": "p1", "quote": "Alpha method uses material X."},
            {"id": "p-x", "label": "material X", "type": "material",
             "source_id": "primary", "paragraph_id": "p1", "quote": "Alpha method uses material X."},
            {"id": "s-beta", "label": "Beta method", "type": "method",
             "source_id": "secondary", "paragraph_id": "s1", "quote": "Beta method uses material Y."},
            {"id": "s-y", "label": "material Y", "type": "material",
             "source_id": "secondary", "paragraph_id": "s1", "quote": "Beta method uses material Y."},
        ],
        "relations": [
            {"id": "p-use", "source_node_id": "p-alpha", "target_node_id": "p-x",
             "type": "uses", "direction": "forward", "condition": "as stated in p1",
             "source_id": "primary", "paragraph_id": "p1",
             "quote": "Alpha method uses material X.", "evidence_strength": "direct"},
            {"id": "s-use", "source_node_id": "s-beta", "target_node_id": "s-y",
             "type": "uses", "direction": "forward", "condition": "as stated in s1",
             "source_id": "secondary", "paragraph_id": "s1",
             "quote": "Beta method uses material Y.", "evidence_strength": "direct"},
        ],
    }


class TwoPaperContractTests(unittest.TestCase):
    def setUp(self):
        # KG_BUILDER_TEST_DIR selects an existing writable directory for restricted
        # runners that permit file writes but deny process-created directories.
        fixed = os.environ.get("KG_BUILDER_TEST_DIR")
        self.temp = None if fixed else tempfile.TemporaryDirectory(
            prefix="kg-builder-two-paper-", dir=os.environ.get("KG_BUILDER_TEST_TMP"))
        self.root = Path(fixed) if fixed else Path(self.temp.name)
        if not self.root.is_dir():
            raise RuntimeError("KG_BUILDER_TEST_DIR must name an existing directory")
        self.input = self.root
        self.work = self.root
        self.output = self.root
        self.managed_names = {
            "case.json", "corpus-manifest.json", "primary-material.json",
            "secondary-material.json", "material.json", "task.md", "annotations.json",
            "graph.json", "result.json", "queries.json", "graph.graphml",
            "nodes.csv", "edges.csv"
        }
        if fixed:
            collision = [name for name in self.managed_names if (self.root / name).exists()]
            if collision:
                raise RuntimeError("Refusing to overwrite test-dir files: %s" % collision)

    def tearDown(self):
        if self.temp is not None:
            self.temp.cleanup()
        else:
            for name in self.managed_names:
                path = self.root / name
                if path.is_file():
                    path.unlink()

    def write_json(self, directory, name, value):
        (directory / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def make_input(self, primary=None, secondary=None, manifest=None, case=None):
        primary = PRIMARY_PARAGRAPHS if primary is None else primary
        secondary = SECONDARY_PARAGRAPHS if secondary is None else secondary
        manifest = manifest or {
            "sources": [
                {"source_id": "primary", "doi": "10.1000/primary", "title": "Primary real title",
                 "authors": ["Alice Primary"], "sha256": "a" * 64, "license": "CC-BY", "format": "json"},
                {"source_id": "primary-xml", "doi": "https://doi.org/10.1000/primary",
                 "title": "Primary real title", "authors": ["Alice Primary"],
                 "sha256": "a" * 64, "license": "CC-BY", "format": "xml"},
                {"source_id": "secondary", "doi": "10.2000/secondary", "title": "Secondary real title",
                 "authors": ["Bob Secondary"], "sha256": "b" * 64, "license": "CC-BY", "format": "json"},
            ]
        }
        case = case or {
            "case_id": "synthetic-two-paper",
            "doi": "10.1000/ROOT-MUST-NOT-PROPAGATE",
            "title": "ROOT MUST NOT PROPAGATE",
            "authors": ["Root Author"],
            "output_contract": {
                "type": "object",
                "properties": {
                    "answer": {"type": "string"},
                    "graph": {"type": "object"},
                    "queries": {"type": "array"},
                    "custom_required_result": {"type": "string"}
                },
                "required": ["case_id", "status", "sources", "uncertainty"]
            }
        }
        self.write_json(self.input, "case.json", case)
        self.write_json(self.input, "corpus-manifest.json", manifest)
        self.write_json(self.input, "primary-material.json", {"paragraphs": primary})
        self.write_json(self.input, "secondary-material.json", {"paragraphs": secondary})
        # The aggregate index repeats the same paper in another representation.
        aggregate = []
        primary_alias = manifest.get("sources", [{}])[0].get("doi", "primary")
        for item in primary:
            aggregate.append(dict(item, source_id=primary_alias))
        for item in secondary:
            aggregate.append(dict(item, source_id="secondary"))
        self.write_json(self.input, "material.json", {"paragraphs": aggregate})
        (self.input / "task.md").write_text("Synthetic test only; JATS paragraph_id, not PDF pages.", encoding="utf-8")

    def run_builder(self, annotations):
        self.write_json(self.work, "annotations.json", annotations)
        exit_code = kg.main(["--input", str(self.input), "--work", str(self.work),
                             "--output", str(self.output)])
        self.assertEqual(exit_code, 0)
        graph = json.loads((self.output / "graph.json").read_text(encoding="utf-8"))
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        return graph, result

    def assert_valid_evidence(self, graph, paragraphs_by_source):
        node_ids = {node["id"] for node in graph["nodes"]}
        for node in graph["nodes"]:
            self.assertIn(node["source_id"], paragraphs_by_source)
            text = paragraphs_by_source[node["source_id"]][node["paragraph_id"]]
            self.assertIn(node["quote"], text)
            self.assertEqual(node["locator_type"], "JATS paragraph_id")
            self.assertTrue(node["mentions"])
            for mention in node["mentions"]:
                self.assertIn(mention["quote"],
                              paragraphs_by_source[mention["source_id"]][mention["paragraph_id"]])
        for edge in graph["edges"]:
            self.assertIn(edge["source"], node_ids)
            self.assertIn(edge["target"], node_ids)
            self.assertIn(edge["quote"], paragraphs_by_source[edge["source_id"]][edge["paragraph_id"]])
            self.assertTrue(edge["evidence"])
            self.assertEqual(edge["evidence"][0]["source_id"], edge["source_id"])

    def test_metadata_contract_formats_and_three_real_queries(self):
        self.make_input()
        graph, result = self.run_builder(base_annotations())
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["case_id"], "synthetic-two-paper")
        self.assertIn("answer", result)
        self.assertIn("custom_required_result", result)
        self.assertEqual(result["graph"]["schema"], graph["schema"])
        self.assertEqual(len(graph["papers"]), 2)
        primary, secondary = graph["papers"]
        self.assertEqual(primary["doi"], "10.1000/primary")
        self.assertEqual(primary["title"], "Primary real title")
        self.assertEqual(len(primary["representations"]), 2)
        self.assertEqual(secondary["doi"], "10.2000/secondary")
        self.assertEqual(secondary["title"], "Secondary real title")
        self.assertEqual(secondary["authors"], ["Bob Secondary"])
        self.assertNotEqual(secondary["title"], "ROOT MUST NOT PROPAGATE")
        self.assertNotEqual(secondary["doi"], "10.1000/ROOT-MUST-NOT-PROPAGATE")
        self.assertEqual(graph["stats"]["paragraphs"], 4)  # repeated JSON/index formats deduplicated
        self.assertEqual(graph["stats"]["independent_papers"], 2)
        paragraphs = {"primary": {p["paragraph_id"]: p["text"] for p in PRIMARY_PARAGRAPHS},
                      "secondary": {p["paragraph_id"]: p["text"] for p in SECONDARY_PARAGRAPHS}}
        self.assert_valid_evidence(graph, paragraphs)
        self.assertGreaterEqual(len(graph["queries"]), 3)
        for query in graph["queries"][:3]:
            self.assertTrue(query["executed"])
            self.assertEqual(query["status"], "executed")
            self.assertGreater(query["result_count"], 0)
            self.assertTrue(query["evidence"])
            self.assertIn("result_subgraph", query)
            for evidence in query["evidence"]:
                self.assertIn(evidence["source_id"], paragraphs)
                self.assertIn(evidence["quote"],
                              paragraphs[evidence["source_id"]][evidence["paragraph_id"]])
        for filename in ("graph.json", "graph.graphml", "nodes.csv", "edges.csv", "queries.json"):
            self.assertTrue((self.output / filename).is_file(), filename)
        root = ET.parse(str(self.output / "graph.graphml")).getroot()
        ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
        self.assertEqual(len(root.findall(".//g:node", ns)), 4)
        self.assertEqual(len(root.findall(".//g:edge", ns)), 2)

    def test_false_cross_paper_instance_merge_is_rejected(self):
        primary = [{"paragraph_id": "p1", "text": "LSTM model uses dataset A under condition A and scored 0.1."}]
        secondary = [{"paragraph_id": "s1", "text": "LSTM model uses dataset B under condition B and scored 0.9."}]
        self.make_input(primary=primary, secondary=secondary)
        annotations = {
            "nodes": [
                {"id": "p-lstm", "label": "LSTM", "surface": "LSTM", "type": "method",
                 "granularity": "model_instance", "model_instance_id": "trained-p",
                 "condition": "condition A", "numeric_result": {"score": 0.1},
                 "source_id": "primary", "paragraph_id": "p1", "quote": "LSTM model uses dataset A"},
                {"id": "s-lstm", "label": "LSTM", "surface": "LSTM", "type": "method",
                 "granularity": "model_instance", "model_instance_id": "trained-s",
                 "condition": "condition B", "numeric_result": {"score": 0.9},
                 "source_id": "secondary", "paragraph_id": "s1", "quote": "LSTM model uses dataset B"},
                {"id": "p-data", "label": "dataset A", "type": "task", "granularity": "dataset",
                 "source_id": "primary", "paragraph_id": "p1", "quote": "dataset A under condition A"},
                {"id": "s-data", "label": "dataset B", "type": "task", "granularity": "dataset",
                 "source_id": "secondary", "paragraph_id": "s1", "quote": "dataset B under condition B"},
            ],
            "relations": [
                {"source_node_id": "p-lstm", "target_node_id": "p-data", "type": "uses",
                 "condition": "condition A", "numeric_result": {"score": 0.1},
                 "source_id": "primary", "paragraph_id": "p1",
                 "quote": "LSTM model uses dataset A under condition A and scored 0.1."},
                {"source_node_id": "s-lstm", "target_node_id": "s-data", "type": "uses",
                 "condition": "condition B", "numeric_result": {"score": 0.9},
                 "source_id": "secondary", "paragraph_id": "s1",
                 "quote": "LSTM model uses dataset B under condition B and scored 0.9."},
            ],
            "merges": [{
                "kind": "alias", "canonical": "LSTM", "reason": "same generic name only",
                "members": [{"node_id": "p-lstm"}, {"node_id": "s-lstm"}],
                "evidence": [
                    {"source_id": "primary", "paragraph_id": "p1", "quote": "LSTM model uses dataset A"},
                    {"source_id": "secondary", "paragraph_id": "s1", "quote": "LSTM model uses dataset B"}
                ]
            }]
        }
        graph, result = self.run_builder(annotations)
        lstm_nodes = [node for node in graph["nodes"] if node["label"] == "LSTM"]
        self.assertEqual(len(lstm_nodes), 2)
        self.assertEqual({node["source_id"] for node in lstm_nodes}, {"primary", "secondary"})
        self.assertEqual(graph["merges"], [])
        self.assertEqual(len(graph["rejected_merges"]), 1)
        self.assertIn("instances/samples", graph["rejected_merges"][0]["reason"])
        self.assertTrue(any(record["kind"] == "rejected-merge" for record in graph["non_merges"]))
        self.assertEqual({edge["condition"] for edge in graph["edges"]}, {"condition A", "condition B"})
        self.assertEqual({json.dumps(edge["numeric_result"], sort_keys=True) for edge in graph["edges"]},
                         {json.dumps({"score": 0.1}, sort_keys=True), json.dumps({"score": 0.9}, sort_keys=True)})
        self.assertTrue(result["uncertainty"])

    def test_queries_execute_instead_of_copying_supplied_fake_evidence(self):
        self.make_input()
        annotations = base_annotations()
        annotations["queries"] = [{
            "query_type": "source_nodes", "source_id": "secondary", "query": "Actual secondary inventory",
            "result_nodes": ["fabricated-node"],
            "evidence": [{"source_id": "primary", "paragraph_id": "fake", "quote": "fabricated"}],
            "executed": True
        }]
        graph, _result = self.run_builder(annotations)
        query = graph["queries"][0]
        self.assertEqual(query["query"], "Actual secondary inventory")
        self.assertTrue(query["executed"])
        self.assertNotIn("fabricated-node", query["result_nodes"])
        self.assertEqual(set(query["result_nodes"]), {"s-beta", "s-y"})
        self.assertTrue(query["evidence"])
        self.assertEqual({item["source_id"] for item in query["evidence"]}, {"secondary"})
        self.assertTrue(all(item["paragraph_id"] == "s1" for item in query["evidence"]))
        self.assertGreaterEqual(sum(1 for item in graph["queries"] if item["executed"]), 3)

    def test_bad_evidence_and_cross_paper_edges_are_not_repaired_by_default(self):
        self.make_input()
        annotations = base_annotations()
        annotations["nodes"].append({
            "label": "Not in paper", "type": "material", "source_id": "",
            "paragraph_id": "", "quote": "invented"
        })
        annotations["relations"].append({
            "source": "Alpha method", "target": "material Y", "type": "uses",
            "source_id": "primary", "paragraph_id": "p1", "quote": "Alpha method uses material X."
        })
        graph, result = self.run_builder(annotations)
        self.assertFalse(any(node["label"] == "Not in paper" for node in graph["nodes"]))
        self.assertTrue(any(item["kind"] == "node" for item in graph["evidence_audit"]["rejected_nodes"]))
        self.assertTrue(any("another paper" in item["reason"]
                            for item in graph["evidence_audit"]["rejected_edges"]))
        self.assertFalse(any(edge["source"] == "p-alpha" and edge["target"] == "s-y"
                             for edge in graph["edges"]))
        self.assertEqual(result["status"], "partial")

    def test_contract_field_types(self):
        contract_case = {
            "case_id": "synthetic-contract-types",
            "output_contract": {
                "type": "object",
                "properties": {
                    "graph": {"type": "string"}, "sources": {"type": "array"},
                    "status": {"type": "string"}, "notes": {"type": "array"}
                },
                "required": ["case_id", "queries"]
            }
        }
        self.make_input(case=contract_case)
        _graph, result = self.run_builder(base_annotations())
        self.assertEqual(result["graph"], "graph.json")
        self.assertEqual(result["sources"], ["primary", "secondary"])
        self.assertEqual(result["notes"], [])
        self.assertIn("notes", result["output_contract_fields"])

    def test_identical_content_is_not_two_papers_or_merge_evidence(self):
        # Identical text under two aliases remains one paper even if a bad manifest
        # gives the representations different identifiers.
        repeated = [{"paragraph_id": "p1", "text": "Shared method uses shared sample."}]
        manifest = {"sources": [
            {"source_id": "primary", "doi": "10.1000/format-a", "title": "Format A"},
            {"source_id": "secondary", "doi": "10.2000/format-b", "title": "Format B"}
        ]}
        self.make_input(primary=repeated, secondary=repeated, manifest=manifest)
        annotations = {
            "nodes": [
                {"id": "p-method", "label": "Shared method", "type": "method",
                 "source_id": "primary", "paragraph_id": "p1", "quote": "Shared method uses shared sample."},
                {"id": "p-sample", "label": "shared sample", "type": "material",
                 "source_id": "primary", "paragraph_id": "p1", "quote": "Shared method uses shared sample."},
                {"id": "s-method", "label": "Shared method", "type": "method",
                 "source_id": "secondary", "paragraph_id": "p1", "quote": "Shared method uses shared sample."},
                {"id": "s-sample", "label": "shared sample", "type": "material",
                 "source_id": "secondary", "paragraph_id": "p1", "quote": "Shared method uses shared sample."}
            ],
            "relations": [
                {"source_node_id": "p-method", "target_node_id": "p-sample", "type": "uses",
                 "source_id": "primary", "paragraph_id": "p1", "quote": "Shared method uses shared sample."},
                {"source_node_id": "s-method", "target_node_id": "s-sample", "type": "uses",
                 "source_id": "secondary", "paragraph_id": "p1", "quote": "Shared method uses shared sample."}
            ],
            "merges": [{
                "kind": "same-identifier", "canonical": "Shared method", "reason": "Requested false merge",
                "members": [{"node_id": "p-method"}, {"node_id": "s-method"}],
                "evidence": [
                    {"source_id": "primary", "paragraph_id": "p1", "quote": "Shared method"},
                    {"source_id": "secondary", "paragraph_id": "p1", "quote": "Shared method"}
                ]
            }]
        }
        graph, result = self.run_builder(annotations)
        self.assertEqual(graph["stats"]["paragraphs"], 2)
        self.assertEqual(graph["stats"]["independent_papers"], 1)
        self.assertFalse(graph["corpus"]["independent_two_paper_input"])
        self.assertTrue(graph["corpus"]["duplicate_content_groups"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(graph["merges"], [])
        self.assertIn("same-paper formats/content", graph["rejected_merges"][0]["reason"])

    def test_valid_alias_merge_keeps_mentions_and_remaps_edges(self):
        primary = [{"paragraph_id": "p1", "text": "Long short-term memory (LSTM) uses dataset A."}]
        secondary = [{"paragraph_id": "s1", "text": "Long short-term memory (LSTM) uses dataset B."}]
        self.make_input(primary=primary, secondary=secondary)
        annotations = {
            "nodes": [
                {"id": "p-long", "label": "Long short-term memory", "type": "method",
                 "granularity": "concept", "source_id": "primary", "paragraph_id": "p1",
                 "quote": "Long short-term memory (LSTM)"},
                {"id": "s-short", "label": "LSTM", "type": "method", "granularity": "concept",
                 "source_id": "secondary", "paragraph_id": "s1", "quote": "Long short-term memory (LSTM)"},
                {"id": "p-data", "label": "dataset A", "type": "task", "source_id": "primary",
                 "paragraph_id": "p1", "quote": "dataset A"},
                {"id": "s-data", "label": "dataset B", "type": "task", "source_id": "secondary",
                 "paragraph_id": "s1", "quote": "dataset B"},
            ],
            "relations": [
                {"source_node_id": "p-long", "target_node_id": "p-data", "type": "uses",
                 "condition": "primary experiment", "source_id": "primary", "paragraph_id": "p1",
                 "quote": "Long short-term memory (LSTM) uses dataset A."},
                {"source_node_id": "s-short", "target_node_id": "s-data", "type": "uses",
                 "condition": "secondary experiment", "source_id": "secondary", "paragraph_id": "s1",
                 "quote": "Long short-term memory (LSTM) uses dataset B."}
            ],
            "merges": [{
                "kind": "abbreviation", "canonical": "Long short-term memory",
                "reason": "Both papers explicitly define LSTM as long short-term memory; concept-level method only.",
                "members": [{"node_id": "p-long"}, {"node_id": "s-short"}],
                "evidence": [
                    {"source_id": "primary", "paragraph_id": "p1", "quote": "Long short-term memory (LSTM)"},
                    {"source_id": "secondary", "paragraph_id": "s1", "quote": "Long short-term memory (LSTM)"}
                ]
            }]
        }
        graph, result = self.run_builder(annotations)
        self.assertEqual(len(graph["merges"]), 1)
        merged = next(node for node in graph["nodes"] if node["id"] == "p-long")
        self.assertEqual(merged["label"], "Long short-term memory")
        self.assertEqual(merged["merged_from"], ["p-long", "s-short"])
        self.assertEqual(merged["source_ids"], ["primary", "secondary"])
        self.assertEqual(len(merged["mentions"]), 2)
        self.assertFalse(any(node["id"] == "s-short" for node in graph["nodes"]))
        self.assertEqual({edge["source"] for edge in graph["edges"]}, {"p-long"})
        self.assertEqual({edge["condition"] for edge in graph["edges"]},
                         {"primary experiment", "secondary experiment"})
        self.assertEqual(result["status"], "complete")


if __name__ == "__main__":
    unittest.main()
