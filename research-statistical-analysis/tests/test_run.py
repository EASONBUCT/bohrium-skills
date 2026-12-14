"""Dependency-minimal tests using only explicitly synthetic data."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import shutil
import unittest
import uuid
import warnings

sys.dont_write_bytecode = True
os.environ.setdefault("MPLBACKEND", "Agg")
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run  # noqa: E402


SETTINGS = {
    "alpha": 0.05, "confidence_level": 0.95, "bootstrap_samples": 80,
    "permutation_samples": 80, "random_seed": 20261214,
}


def plan_for(fields: dict[str, dict], analyses: list[dict], path: str = "synthetic.csv") -> dict:
    return {
        "schema_version": "1.0", "settings": dict(SETTINGS),
        "tables": [{
            "name": "observed", "enabled": True,
            "source": {"path": path, "format": Path(path).suffix.lstrip(".")},
            "units": {}, "missing_sentinels": {"value": ["MISSING"]},
            "duplicates": {"keys": [], "action": "flag", "drop_exact_duplicates": False},
            "fields": fields,
        }],
        "analyses": analyses,
    }


def numeric(unit: str | None = "unit") -> dict:
    return {"kind": "number", "unit": unit or "", "decimal_separator": ".", "thousands_separators": []}


def categorical() -> dict:
    return {"kind": "categorical", "unit": ""}


class TempCase(unittest.TestCase):
    def setUp(self) -> None:
        # Some Windows/sandbox hosts restrict tempfile.TemporaryDirectory children;
        # an ordinary unique workspace directory is reliable and always cleaned.
        self.root = ROOT / "tests" / f"stat-engine-synthetic-{uuid.uuid4().hex}"
        self.root.mkdir()
        # Do not suppress cleanup failures: open handles/permission regressions must fail loudly.
        self.addCleanup(shutil.rmtree, self.root)
        self.input = self.root / "input"
        self.work = self.root / "work"
        self.output = self.root / "output"
        self.input.mkdir()

    def write_csv(self, name: str, fieldnames: list[str], rows: list[list]) -> None:
        with (self.input / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(fieldnames)
            writer.writerows(rows)

    def write_case(self, contract: dict, case_id: str = "synthetic-case") -> None:
        (self.input / "case.json").write_text(json.dumps({
            "case_id": case_id, "output_contract": contract,
        }), encoding="utf-8")

    def run_cli(self, prepare: bool = False) -> subprocess.CompletedProcess:
        command = [sys.executable, str(ROOT / "scripts" / "run.py"), "--input", str(self.input),
                   "--work", str(self.work), "--output", str(self.output)]
        if prepare:
            command.append("--prepare")
        completed = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(completed.returncode, 0, msg=completed.stdout + "\n" + completed.stderr)
        return completed

    def write_plan(self, plan: dict) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / "analysis-plan.json").write_text(json.dumps(plan), encoding="utf-8")


class DistributionTests(unittest.TestCase):
    def test_student_t_cdf_against_independent_density_integration(self) -> None:
        # Independent trapezoidal integration; no call to engine CDF in the reference.
        for df in (1.0, 2.0, 5.0, 30.0):
            normalizer = math.gamma((df + 1) / 2) / (math.sqrt(df * math.pi) * math.gamma(df / 2))
            for t in (-3.5, -1.0, -0.25, 0.25, 1.0, 3.5):
                grid = np.linspace(0.0, abs(t), 200001)
                density = normalizer * (1.0 + grid * grid / df) ** (-(df + 1) / 2)
                integral = float(np.trapezoid(density, grid))
                expected = 0.5 + math.copysign(integral, t)
                self.assertAlmostEqual(run.t_cdf(t, df), expected, delta=2e-9,
                                       msg=f"df={df}, t={t}")

    def test_probability_functions_and_inverse(self) -> None:
        for df in (1, 4, 15, 100):
            for probability in (0.005, 0.025, 0.5, 0.975, 0.995):
                value = run.t_ppf(probability, df)
                self.assertAlmostEqual(run.t_cdf(value, df), probability, delta=2e-10)
        self.assertAlmostEqual(run.t_ppf(0.975, 10), 2.228138851986, places=8)
        self.assertAlmostEqual(run.chi2_sf(3.841458820694124, 1), 0.05, places=10)
        self.assertAlmostEqual(run.f_sf(1.0, 8, 8), 0.5, places=12)
        self.assertAlmostEqual(run.normal_cdf(run.normal_ppf(0.975)), 0.975, places=12)


class DescriptiveAndDuplicateTests(TempCase):
    def test_descriptive_moments_ci_missing_and_zero(self) -> None:
        summary = run.numeric_summary([1, 2, 3, 4], 0.95)
        self.assertEqual(summary["n"], 4)
        self.assertAlmostEqual(summary["mean"], 2.5)
        self.assertAlmostEqual(summary["median"], 2.5)
        self.assertAlmostEqual(summary["sample_variance"], 5 / 3)
        se = math.sqrt(5 / 3) / 2
        critical = run.t_ppf(0.975, 3)
        self.assertAlmostEqual(summary["mean_ci"]["low"], 2.5 - critical * se)
        self.assertAlmostEqual(summary["mean_ci"]["high"], 2.5 + critical * se)
        self.assertEqual(summary["q1"], 1.75)  # NumPy linear/type 7
        empty = run.numeric_summary([])
        self.assertEqual(empty["n"], 0)
        zeros = run.numeric_summary([0, 0, 0])
        self.assertEqual(zeros["sample_sd"], 0)
        self.assertEqual(zeros["mean_ci"]["low"], 0)
        self.assertIsNone(zeros["skewness"])
        self.assertEqual(zeros["outliers"]["action"], "flag_only_no_exclusion")

    def test_exact_duplicate_extension_requires_double_opt_in(self) -> None:
        rows = [["A", 1, 10], ["A", 1, 10], ["A", 2, 11], ["B", 2, 12]]
        self.write_csv("synthetic.csv", ["group", "id", "value"], rows)

        def load(action: str, drop: bool) -> run.TypedTable:
            return run.load_table({
                "name": "observed", "source": {"path": "synthetic.csv", "format": "csv"},
                "fields": {"group": categorical(), "id": numeric("id"), "value": numeric("mg")},
                "duplicates": {"keys": ["id"], "action": action, "drop_exact_duplicates": drop},
                "missing_sentinels": {},
            }, self.input)

        flagged = load("exclude_exact", False)
        self.assertEqual(flagged.audit["eligible_n"], 4)
        self.assertEqual(flagged.audit["exact_duplicates_excluded"], 0)
        self.assertEqual(flagged.audit["exact_duplicate_rows_beyond_first"], 1)
        also_flagged = load("flag", True)
        self.assertEqual(also_flagged.audit["eligible_n"], 4)
        excluded = load("exclude_exact", True)
        self.assertEqual(excluded.audit["eligible_n"], 3)
        self.assertEqual(excluded.audit["exact_duplicates_excluded"], 1)
        self.assertEqual(excluded.audit["raw_n"], 4)

    def test_same_key_conflicts_flagged_and_retained(self) -> None:
        self.write_csv("synthetic.csv", ["id", "value"], [[1, 5], [1, 6], [2, 7]])
        table = run.load_table({
            "name": "observed", "source": {"path": "synthetic.csv", "format": "csv"},
            "fields": {"id": numeric("id"), "value": numeric("mg")},
            "duplicates": {"keys": ["id"], "action": "exclude_exact", "drop_exact_duplicates": True},
            "missing_sentinels": {},
        }, self.input)
        self.assertEqual(table.audit["same_key_conflicting_groups"], 1)
        self.assertEqual(table.audit["same_key_conflicting_rows"], 2)
        self.assertEqual(table.audit["eligible_n"], 3)


class MethodTests(unittest.TestCase):
    def test_welch_known_effect_direction_and_values(self) -> None:
        first, second = [2, 4, 6, 8], [1, 2, 3]
        result = run.welch_two_sample(first, second, SETTINGS)
        variance1 = float(np.var(first, ddof=1))
        variance2 = float(np.var(second, ddof=1))
        se2 = variance1 / 4 + variance2 / 3
        df = se2**2 / ((variance1 / 4)**2 / 3 + (variance2 / 3)**2 / 2)
        self.assertAlmostEqual(result["mean_difference"], 3.0)
        self.assertAlmostEqual(result["standard_error"], math.sqrt(se2))
        self.assertAlmostEqual(result["welch_df"], df)
        self.assertAlmostEqual(result["t"], 3 / math.sqrt(se2))
        self.assertGreater(result["hedges_g"]["value"], 0)
        self.assertEqual(result["hedges_g"]["sign"], "positive means first_group mean > second_group mean")
        self.assertIn("approximate", result["hedges_g"]["ci"]["method"])

    def test_mann_whitney_ties_and_deterministic_bootstrap(self) -> None:
        first, second = [1, 2, 2, 8], [2, 3, 4, 5]
        a = run.mann_whitney(first, second, SETTINGS, "two-sided", "synthetic-MW")
        b = run.mann_whitney(first, second, SETTINGS, "two-sided", "synthetic-MW")
        self.assertEqual(a["hodges_lehmann_ci"], b["hodges_lehmann_ci"])
        self.assertEqual(a["tie_sizes"], [3])  # value 2 occurs three times across groups
        independent_pair_differences = np.asarray(first)[:, None] - np.asarray(second)[None, :]
        self.assertAlmostEqual(a["hodges_lehmann"], float(np.median(independent_pair_differences)))
        self.assertAlmostEqual(a["hodges_lehmann"], -1.0)
        self.assertLess(a["rank_biserial"], 0)

    def test_paired_zero_variance_failure(self) -> None:
        with self.assertRaisesRegex(run.AnalysisError, "zero variance"):
            run.paired_numeric([2, 2, 2], [1, 1, 1], SETTINGS, "paired_t", "two-sided", "paired-zero")

    def test_three_group_anova_welch_and_holm_adjustment(self) -> None:
        groups = [[1, 2, 3, 4], [2, 3, 4, 5], [7, 8, 9, 10]]
        standard = run.anova_standard(groups)
        all_values = np.concatenate(groups)
        grand = float(np.mean(all_values))
        ssb = sum(len(g) * (np.mean(g) - grand)**2 for g in groups)
        ssw = sum(np.sum((np.asarray(g) - np.mean(g))**2) for g in groups)
        expected_f = (ssb / 2) / (ssw / 9)
        self.assertAlmostEqual(standard["f"], expected_f)
        self.assertAlmostEqual(standard["p_value"], run.f_sf(expected_f, 2, 9))
        heteroscedastic = [[1, 1.1, 0.9, 1.05], [2, 5, 8, 11], [9, 12, 18, 24]]
        welch = run.anova_welch(heteroscedastic)
        self.assertEqual(welch["df1"], 2)
        self.assertGreater(welch["df2"], 0)
        self.assertIn("UNADJUSTED", welch["effect_labels"])
        p_values = [0.04, 0.01, 0.03]
        self.assertEqual(run.holm_adjust(p_values), [0.06, 0.03, 0.06])

    def test_fisher_known_table_and_sparse_rxc_partial(self) -> None:
        fisher = run.fisher_exact_2x2([[8, 2], [1, 5]])
        self.assertAlmostEqual(fisher["p_value"], 0.03496503496503497, places=14)
        result = run.contingency_result([[8, 2], [1, 5]], SETTINGS, "auto", "two-sided", False, "fisher")
        self.assertEqual(result["selected_test"], "fisher_exact")
        self.assertGreater(result["odds_ratio"], 0)
        sparse = run.contingency_result([[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                                        SETTINGS, "auto", "two-sided", False, "sparse")
        self.assertEqual(sparse["status"], "partial")
        self.assertFalse(sparse["chi_square"]["inference_valid"])
        monte_carlo = run.contingency_result([[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                                             SETTINGS, "auto", "two-sided", True, "sparse")
        self.assertEqual(monte_carlo["status"], "success")
        self.assertEqual(monte_carlo["monte_carlo"]["samples"], 80)
        zero = run.contingency_result([[0, 2], [3, 4]], SETTINGS, "auto", "two-sided", False, "zero")
        self.assertIsNone(zero["odds_ratio"])
        self.assertIn("no Haldane", zero["odds_ratio_ci"]["reason"])

    def test_correlation_fisher_ci_and_spearman_reproducibility(self) -> None:
        x = np.asarray([1, 2, 3, 4, 5, 6], dtype=float)
        y = np.asarray([2, 4, 5, 4, 7, 8], dtype=float)
        result = run.correlation_result(x, y, SETTINGS, "pearson", "two-sided", "corr")
        r = float(np.corrcoef(x, y)[0, 1])
        z = math.atanh(r)
        half = run.normal_ppf(0.975) / math.sqrt(len(x) - 3)
        self.assertAlmostEqual(result["coefficient"], r)
        self.assertAlmostEqual(result["ci"]["low"], math.tanh(z - half))
        self.assertAlmostEqual(result["ci"]["high"], math.tanh(z + half))
        spearman_a = run.correlation_result(x, y, SETTINGS, "spearman", "two-sided", "rank")
        spearman_b = run.correlation_result(x, y, SETTINGS, "spearman", "two-sided", "rank")
        self.assertEqual(spearman_a["ci"], spearman_b["ci"])

    def test_regression_against_independent_lstsq_and_hc3(self) -> None:
        x1 = np.asarray([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], dtype=float)
        x2 = np.asarray([2, 1, 4, 3, 5, 8, 6, 9, 7, 12], dtype=float)
        y = 1.5 + 2.0 * x1 - 0.7 * x2 + np.asarray([0.2, -0.4, 0.5, 0.1, -0.8, 0.7, -0.2, 0.4, -0.3, 0.1])
        for se_type in ("conventional", "HC3"):
            result = run.ols_regression(y, [x1, x2], ["x1", "x2"], SETTINGS, se_type, None)
            design = np.column_stack([np.ones(len(y)), x1, x2])
            beta, _, _, _ = np.linalg.lstsq(design, y, rcond=None)
            estimates = [row["estimate"] for row in result["coefficients"]]
            np.testing.assert_allclose(estimates, beta, rtol=1e-10, atol=1e-10)
            residuals = y - design @ beta
            inv = np.linalg.inv(design.T @ design)
            if se_type == "HC3":
                leverage = np.sum((design @ inv) * design, axis=1)
                scaled = (residuals / (1 - leverage))**2
                covariance = inv @ (design.T @ (design * scaled[:, None])) @ inv
            else:
                covariance = (np.sum(residuals**2) / result["df_residual"]) * inv
            np.testing.assert_allclose([row["std_error"] for row in result["coefficients"]],
                                       np.sqrt(np.diag(covariance)), rtol=1e-9, atol=1e-10)
            critical = run.t_ppf(0.975, result["df_residual"])
            for row, estimate, se in zip(result["coefficients"], beta, np.sqrt(np.diag(covariance))):
                self.assertAlmostEqual(row["ci"]["low"], estimate - critical * se)
                self.assertAlmostEqual(row["ci"]["high"], estimate + critical * se)

    def test_regression_collinearity_and_zero_variance_fail(self) -> None:
        with self.assertRaisesRegex(run.AnalysisError, "rank deficient"):
            run.ols_regression([1, 2, 3, 4], [[1, 2, 3, 4], [2, 4, 6, 8]], ["a", "b"], SETTINGS, "conventional", None)
        with self.assertRaisesRegex(run.AnalysisError, "rank deficient"):
            run.ols_regression([1, 2, 3, 4], [[1, 1, 1, 1]], ["constant"], SETTINGS, "conventional", None)


class InputTests(TempCase):
    def test_json_records_key_and_delimiter_detection(self) -> None:
        (self.input / "nested.json").write_text(json.dumps({"payload": {"records": [
            {"name": "a", "value": "1.5"}, {"name": "b", "value": None},
        ]}}), encoding="utf-8")
        table = run.load_table({
            "name": "json_table", "source": {"path": "nested.json", "format": "json", "records_key": "payload.records"},
            "fields": {"name": categorical(), "value": numeric("mg")}, "missing_sentinels": {}, "duplicates": {},
        }, self.input)
        self.assertEqual(table.columns, ["name", "value"])
        self.assertEqual(table.clean_rows[0]["value"], 1.5)
        self.assertIsNone(table.clean_rows[1]["value"])
        (self.input / "semicolon.txt").write_text("name;value\na;1\nb;2\n", encoding="utf-8")
        text, encoding = run.decode_bytes((self.input / "semicolon.txt").read_bytes())
        self.assertEqual(run.detect_delimiter(text, ".txt"), ";")

    def test_sqlite_read_only_inventory_and_mutation_rejection(self) -> None:
        path = self.input / "observed.sqlite"
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE observations (name TEXT, value REAL)")
        connection.executemany("INSERT INTO observations VALUES (?, ?)", [("a", 1.0), ("b", 2.0)])
        connection.commit()
        connection.close()
        original_hash = run.sha256_file(path)
        inventory = run.sqlite_inventory(path)
        self.assertEqual(inventory[0]["table"], "observations")
        self.assertNotIn("error", inventory[0])
        table = run.load_table({
            "name": "sql", "source": {"path": path.name, "format": "sqlite", "query": "SELECT * FROM observations ORDER BY name"},
            "fields": {"name": categorical(), "value": numeric("mg")}, "missing_sentinels": {}, "duplicates": {},
        }, self.input)
        self.assertEqual(table.audit["eligible_n"], 2)
        self.assertEqual(run.sha256_file(path), original_hash)
        for query in ("DELETE FROM observations", "SELECT * FROM observations; DELETE FROM observations",
                      "WITH changed AS (DELETE FROM observations RETURNING *) SELECT * FROM changed",
                      "PRAGMA journal_mode=WAL"):
            with self.subTest(query=query):
                with self.assertRaises(run.SourceError):
                    run.validate_select_query(query)
        escaped = str(self.root / "outside.csv")
        with self.assertRaisesRegex(run.SourceError, "escape"):
            run.inside_path(self.input, escaped)
        self.assertEqual(run.sha256_file(path), original_hash)


class EndToEndTests(TempCase):
    def synthetic_values(self) -> None:
        self.write_csv("synthetic.csv", ["group", "pair", "value", "x", "y"], [
            ["A", "p1", 1, 1, 2.1], ["A", "p2", 2, 2, 4.0],
            ["B", "p3", 3, 3, 5.2], ["B", "p4", 4, 4, 8.1],
            ["C", "p5", "", 5, 10.0], ["C", "p6", "MISSING", 6, 12.2],
        ])

    def test_prepare_execute_direct_contract_png_no_imputation_and_reconciliation(self) -> None:
        self.synthetic_values()
        contract = {name: [] if name in {"results", "analysis_results", "figures", "change_records", "sources", "uncertainty"}
                    else {} if name == "statistics" else "" for name in run.COMMON_CONTRACT_FIELDS}
        self.write_case(contract, "direct-synthetic")
        self.run_cli(prepare=True)
        early = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(early["status"], "partial")
        template = json.loads((self.work / "analysis-plan.template.json").read_text(encoding="utf-8"))
        self.assertTrue(all(not table["enabled"] for table in template["tables"]))
        inventory = json.loads((self.work / "source-inventory.json").read_text(encoding="utf-8"))
        csv_entry = next(entry for entry in inventory["sources"] if entry["path"] == "synthetic.csv")
        snapshot = Path(csv_entry["snapshot_path"])
        self.assertEqual(snapshot.read_bytes(), (self.input / "synthetic.csv").read_bytes())
        self.assertEqual(csv_entry["sha256"], hashlib.sha256(snapshot.read_bytes()).hexdigest())
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg"),
                  "x": numeric("cm"), "y": numeric("cm")}
        analysis = {"id": "describe", "enabled": True, "table": "observed", "kind": "descriptive",
                    "fields": ["value"], "missing": "analysis_complete_case", "test": "auto", "posthoc": None}
        self.write_plan(plan_for(fields, [analysis]))
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "complete", msg=(self.output / "quality-report.json").read_text(encoding="utf-8"))
        self.assertEqual(result["case_id"], "direct-synthetic")
        self.assertEqual(set(contract), set(contract).intersection(result))
        self.assertEqual(result["quality_report"], "quality-report.md")
        self.assertEqual(result["statistics"]["analyses"][0]["fields"]["value"]["n"], 4)
        self.assertEqual(result["statistics"]["analyses"][0]["fields"]["value"]["missing_n"], 2)
        self.assertEqual(result["statistics"]["analyses"][0]["fields"]["value"]["mean"], 2.5)
        self.assertTrue(result["figures"])
        figure = self.output / result["figures"][0]
        self.assertEqual(figure.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual((self.output / "statistics.json").read_bytes(),
                         (self.output / "analysis-results.json").read_bytes())
        machine = json.loads((self.output / "statistics.json").read_text(encoding="utf-8"))
        self.assertTrue(machine["reconciliation"]["passed"])
        self.assertIn("figures/", (self.output / "quality-report.md").read_text(encoding="utf-8"))
        run_log = json.loads((self.output / "run-log.json").read_text(encoding="utf-8"))
        self.assertEqual(run_log["status"], "complete")
        self.assertEqual(run_log["methods"]["scipy"]["actual_use"],
                         "Optional Shapiro-Wilk only (3..5000); other inference is internal")

    def test_json_schema_contract_unknown_required_forces_partial(self) -> None:
        self.synthetic_values()
        contract = {
            "type": "object",
            "properties": {
                "case_id": {"type": "string"}, "status": {"type": "string"},
                "results": {"type": "object"}, "statistics": {"type": "object"},
                "analysis_results": {"type": "array"}, "quality_report": {"type": "string"},
                "figures": {"type": "array"}, "code": {"type": "string"}, "run_log": {"type": "string"},
                "change_records": {"type": "string"}, "sources": {"type": "string"},
                "uncertainty": {"type": "array"}, "unmapped_required": {"type": "number"},
            },
            "required": ["case_id", "status", "results", "statistics", "analysis_results", "quality_report",
                         "figures", "code", "run_log", "change_records", "sources", "uncertainty", "unmapped_required"],
        }
        self.write_case(contract)
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg"),
                  "x": numeric("cm"), "y": numeric("cm")}
        self.write_plan(plan_for(fields, [{"id": "describe", "enabled": True, "table": "observed", "kind": "descriptive",
                                           "fields": ["value"], "missing": "analysis_complete_case"}]))
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["unmapped_required"], run.FLAG_VISIBLE)
        self.assertIsInstance(result["results"], dict)
        self.assertEqual(result["change_records"], "changes.jsonl")
        self.assertEqual(result["sources"], "source-inventory.json")

    def test_missing_numeric_unit_is_visible_and_partial(self) -> None:
        self.synthetic_values()
        self.write_case({"case_id": "", "status": "", "results": [], "statistics": {}, "analysis_results": [],
                         "quality_report": "", "figures": [], "code": "", "run_log": "", "change_records": [],
                         "sources": [], "uncertainty": []})
        fields = {"group": categorical(), "pair": categorical(), "value": numeric(None),
                  "x": numeric("cm"), "y": numeric("cm")}
        self.write_plan(plan_for(fields, [{"id": "describe", "enabled": True, "table": "observed", "kind": "descriptive",
                                           "fields": ["value"]}]))
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        field = result["results"][0]["fields"]["value"]
        self.assertIsNone(field["unit"])
        self.assertEqual(field["unit_status"], "unknown")
        quality = json.loads((self.output / "quality-report.json").read_text(encoding="utf-8"))
        self.assertTrue(any(issue["code"] == "unknown_unit" for issue in quality["issues"]))

    def test_paired_duplicate_and_incomplete_pairs_fail_honestly(self) -> None:
        self.write_csv("synthetic.csv", ["group", "pair", "value"], [
            ["before", "1", 1], ["after", "1", 2], ["before", "1", 3], ["after", "2", 4],
        ])
        self.write_case({"case_id": "", "status": "", "results": [], "statistics": {}, "analysis_results": [],
                         "quality_report": "", "figures": [], "code": "", "run_log": "", "change_records": [],
                         "sources": [], "uncertainty": []})
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg")}
        analysis = {"id": "paired", "enabled": True, "table": "observed", "kind": "group_comparison",
                    "outcome": "value", "group": "group", "pair_id": "pair", "design": "paired", "test": "paired_t"}
        self.write_plan(plan_for(fields, [analysis]))
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "error")
        self.assertRegex(result["results"][0]["error"], "duplicate pair_id/group")

    def test_group_holm_and_regression_real_figures(self) -> None:
        rows = []
        groups = {"A": [1, 2, 3, 4, 5, 6], "B": [2, 3, 5, 6, 7, 9], "C": [7, 8, 9, 11, 13, 16]}
        index = 0
        for group, values in groups.items():
            for value in values:
                index += 1
                rows.append([group, f"p{index}", value, index / 2, 1 + index / 4 + value / 10])
        self.write_csv("synthetic.csv", ["group", "pair", "value", "x", "y"], rows)
        self.write_case({"case_id": "", "status": "", "results": [], "statistics": {}, "analysis_results": [],
                         "quality_report": "", "figures": [], "code": "", "run_log": "", "change_records": [],
                         "sources": [], "uncertainty": []})
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg"),
                  "x": numeric("cm"), "y": numeric("mg")}
        analyses = [
            {"id": "groups", "enabled": True, "table": "observed", "kind": "group_comparison",
             "outcome": "value", "group": "group", "design": "independent", "test": "anova", "posthoc": "holm"},
            {"id": "regression", "enabled": True, "table": "observed", "kind": "regression",
             "outcome": "value", "predictors": ["x"], "se_type": "HC3"},
        ]
        self.write_plan(plan_for(fields, analyses))
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "complete", msg=(self.output / "quality-report.md").read_text(encoding="utf-8"))
        group_result, regression = result["results"]
        self.assertEqual(group_result["posthoc"]["comparisons_n"], 3)
        for pairwise in group_result["posthoc"]["comparisons"]:
            family_level = 1 - 0.05 / 3
            self.assertAlmostEqual(pairwise["familywise_bonferroni_ci"]["confidence_level"], family_level)
            self.assertAlmostEqual(pairwise["effect_ci"]["confidence_level"], family_level)
            self.assertIsNotNone(pairwise["holm_adjusted_p"])
        self.assertIn("eta_squared_ci", group_result["statistics"])
        self.assertIn("omega_squared_ci", group_result["statistics"])
        self.assertEqual(regression["statistics"]["se_type"], "HC3")
        for analysis in result["results"]:
            for figure in analysis["figures"]:
                self.assertTrue((self.output / figure).is_file())

    def test_execute_does_not_resnapshot_changed_source_bytes(self) -> None:
        self.synthetic_values()
        self.write_case({"case_id": "", "status": "", "results": [], "statistics": {}, "analysis_results": [],
                         "quality_report": "", "figures": [], "code": "", "run_log": "", "change_records": [],
                         "sources": [], "uncertainty": []})
        self.run_cli(prepare=True)
        inventory = json.loads((self.work / "source-inventory.json").read_text(encoding="utf-8"))
        entry = next(item for item in inventory["sources"] if item["path"] == "synthetic.csv")
        snapshot = Path(entry["snapshot_path"])
        original_snapshot_hash = run.sha256_file(snapshot)
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg"),
                  "x": numeric("cm"), "y": numeric("cm")}
        self.write_plan(plan_for(fields, [{"id": "describe", "enabled": True, "table": "observed", "kind": "descriptive",
                                           "fields": ["value"]}]))
        with (self.input / "synthetic.csv").open("a", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow(["D", "p7", 99, 7, 14])
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(run.sha256_file(snapshot), original_snapshot_hash)
        quality = json.loads((self.output / "quality-report.json").read_text(encoding="utf-8"))
        self.assertTrue(any(issue["code"] == "source_snapshot_mismatch" for issue in quality["issues"]))

    def test_task_markdown_balanced_json_contract(self) -> None:
        text = '''# Synthetic task\nExample brace in prose {not JSON}.\n```json\n{"case_id":"markdown-case",\n "output_contract":{"case_id":"","status":"","results":[],"statistics":{},"quality_report":"",\n "note":{"literal":"a } brace in a string"}}}\n```\n'''
        contract = run.extract_task_contract(text)
        self.assertEqual(contract["note"]["literal"], "a } brace in a string")
        (self.input / "task.md").write_text(text, encoding="utf-8")
        evidence = run.evidence(self.input)
        self.assertEqual(evidence["case_id"], "markdown-case")
        self.assertIn("note", evidence["output_contract"])


class InferenceEnhancementTests(unittest.TestCase):
    def test_mann_whitney_rank_biserial_ci_reproducible_and_signed(self) -> None:
        first, second = [1, 2, 2, 8, 9], [2, 3, 4, 5, 6]
        a = run.mann_whitney(first, second, SETTINGS, "two-sided", "mw-effect-ci")
        b = run.mann_whitney(first, second, SETTINGS, "two-sided", "mw-effect-ci")
        self.assertEqual(a["rank_biserial_ci"], b["rank_biserial_ci"])
        self.assertEqual(a["rank_biserial"], run.independent_rank_biserial(np.asarray(first), np.asarray(second)))
        ci = a["rank_biserial_ci"]
        self.assertEqual(ci["samples"], SETTINGS["bootstrap_samples"])
        self.assertEqual(ci["requested_samples"], SETTINGS["bootstrap_samples"])
        self.assertEqual(ci["seed"], run.stable_seed(SETTINGS["random_seed"], "mw-effect-ci:rank-biserial"))
        self.assertIn("independent", ci["resampling_design"])
        self.assertIn("first minus second", ci["sign"])
        self.assertLessEqual(ci["low"], ci["high"])
        self.assertIn("low", a["hodges_lehmann_ci"])  # Original HL interval retained.

    def test_paired_t_dz_normal_ci_uses_requested_formula(self) -> None:
        result = run.paired_numeric([2, 4, 5, 8, 9], [1, 2, 3, 4, 6], SETTINGS,
                                    "paired_t", "two-sided", "paired-dz")
        differences = np.asarray([1, 2, 2, 4, 3], dtype=float)
        n = len(differences)
        dz = float(np.mean(differences) / np.std(differences, ddof=1))
        se = math.sqrt(1 / n + dz**2 / (2 * (n - 1)))
        half = run.normal_ppf(0.975) * se
        self.assertAlmostEqual(result["dz"], dz)
        self.assertAlmostEqual(result["dz_ci"]["standard_error"], se)
        self.assertAlmostEqual(result["dz_ci"]["low"], dz - half)
        self.assertAlmostEqual(result["dz_ci"]["high"], dz + half)
        self.assertIn("normal interval", result["dz_ci"]["method"])
        self.assertIn("not an exact", result["dz_ci"]["approximation"])

    def test_wilcoxon_matched_effect_ci_is_deterministic_and_paired(self) -> None:
        first = [1, 2] + [0] * 9
        second = [0] * 11
        a = run.paired_numeric(first, second, SETTINGS, "wilcoxon", "two-sided", "matched-effect")
        b = run.paired_numeric(first, second, SETTINGS, "wilcoxon", "two-sided", "matched-effect")
        self.assertEqual(a["rank_biserial_matched_ci"], b["rank_biserial_matched_ci"])
        ci = a["rank_biserial_matched_ci"]
        self.assertEqual(a["zero_differences_n"], 9)
        self.assertEqual(ci["seed"], run.stable_seed(SETTINGS["random_seed"], "matched-effect:rank-biserial-matched"))
        self.assertIn("zero differences removed", ci["resampling_design"])
        self.assertIn("All-zero", ci["degenerate_rule"])
        self.assertIn("low", a["walsh_median_ci"])
        self.assertIsNone(run.matched_rank_biserial(np.zeros(10)))

    def test_contingency_cramers_v_ci_reproducible_for_2x2_and_rxc(self) -> None:
        for observed, monte_carlo, label in (
            ([[8, 2], [1, 5]], False, "cramers-2x2"),
            ([[8, 2, 1], [1, 7, 3], [2, 2, 9]], True, "cramers-rxc"),
        ):
            with self.subTest(label=label):
                a = run.contingency_result(observed, SETTINGS, "auto", "two-sided", monte_carlo, label)
                b = run.contingency_result(observed, SETTINGS, "auto", "two-sided", monte_carlo, label)
                self.assertEqual(a["cramers_v_ci"], b["cramers_v_ci"])
                ci = a["cramers_v_ci"]
                self.assertEqual(ci["seed"], run.stable_seed(SETTINGS["random_seed"], label + ":CramersV"))
                self.assertIn("row-paired", ci["method"])
                self.assertEqual(ci["haldane_correction"], "none")
                self.assertIn("Nonnegative", ci["sign"])
                self.assertLessEqual(ci["low"], ci["high"])
        self.assertIsNone(run.cramers_v_from_counts(np.asarray([[2, 0], [2, 0]])))

    def test_breusch_pagan_matches_independent_numpy_auxiliary_ols(self) -> None:
        x1 = np.asarray([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], dtype=float)
        x2 = np.asarray([2, 1, 4, 3, 5, 8, 6, 9, 7, 12], dtype=float)
        y = 1.5 + 2 * x1 - 0.7 * x2 + np.asarray([0.2, -0.4, 0.5, 0.1, -0.8, 0.7, -0.2, 0.4, -0.3, 0.1])
        result = run.ols_regression(y, [x1, x2], ["x1", "x2"], SETTINGS, "conventional", None)
        design = np.column_stack([np.ones(len(y)), x1, x2])
        beta, _, _, _ = np.linalg.lstsq(design, y, rcond=None)
        squared = (y - design @ beta)**2
        auxiliary_beta, _, _, _ = np.linalg.lstsq(design, squared, rcond=None)
        auxiliary_residual = squared - design @ auxiliary_beta
        auxiliary_r2 = 1 - np.sum(auxiliary_residual**2) / np.sum((squared - np.mean(squared))**2)
        expected_lm = len(y) * auxiliary_r2
        bp = result["breusch_pagan"]
        self.assertEqual(bp["df"], 2)
        self.assertAlmostEqual(bp["statistic"], expected_lm)
        self.assertAlmostEqual(bp["p_value"], run.chi2_sf(expected_lm, 2))
        self.assertIn("finite error moments", bp["assumptions"])
        self.assertIn("never automatically", bp["se_policy"])
        self.assertEqual(result["se_type"], "CONVENTIONAL")

    def test_regression_perfect_fit_has_null_diagnostics_and_no_nans(self) -> None:
        x = np.asarray([1, 2, 3, 4, 5, 6], dtype=float)
        y = 1 + 2 * x
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = run.ols_regression(y, [x], ["x"], SETTINGS, "conventional", None)
        self.assertTrue(result["perfect_fit"])
        self.assertIsNone(result["breusch_pagan"]["statistic"])
        self.assertIsNone(result["influence"]["max_cooks_distance"])
        self.assertIsNone(result["influence"]["n_above_4_over_n"])
        self.assertIn("Perfect fit", result["influence"]["reason"])
        self.assertEqual(result["influence"]["cooks_distance_for_plot"], [0.0] * len(x))
        json.dumps(run._json_safe(result), allow_nan=False)
        self.assertEqual([str(item.message) for item in caught if "invalid" in str(item.message)], [])
        small_scale = run.ols_regression(y * 1e-9 + np.asarray([0, 1, -1, 1, -1, 0]) * 1e-9,
                                          [x], ["x"], SETTINGS, "conventional", None)
        self.assertFalse(small_scale["perfect_fit"])
        self.assertLess(small_scale["r_squared"], 1.0)

    def test_anova_effect_intervals_are_reproducible_and_untruncated(self) -> None:
        groups = [[1, 2, 3, 4, 8], [2, 3, 5, 7, 9], [5, 7, 9, 12, 16]]
        first = run.anova_effect_cis(groups, SETTINGS, "anova-effects")
        second = run.anova_effect_cis(groups, SETTINGS, "anova-effects")
        self.assertEqual(first, second)
        for name in ("eta_squared_ci", "omega_squared_ci"):
            self.assertLessEqual(first[name]["low"], first[name]["high"])
            self.assertIn("independently", first[name]["resampling_design"])
            self.assertIn("original size", first[name]["resampling_design"])
            self.assertIn("within-group", first[name]["method"])
            self.assertIn("not truncated", first[name]["sign_note"])
        eta, omega = run.classical_anova_effects(groups)
        reference = run.anova_standard(groups)
        self.assertAlmostEqual(eta, reference["eta_squared"])
        self.assertAlmostEqual(omega, reference["omega_squared"])

    def test_interpretation_reports_effect_ci_and_cautious_decision(self) -> None:
        statistics = run.welch_two_sample([2, 4, 6, 8], [1, 2, 3], SETTINGS)
        structured = {
            "id": "groups", "kind": "group_comparison", "status": "success", "alpha": 0.05,
            "selected_test": "welch_t", "design": "independent", "outcome": "value",
            "units": {"value": "mg"}, "group_order": ["first", "second"], "statistics": statistics,
        }
        text = run.interpret_analysis(structured)
        for phrase in ("welch_t", "independent", "group order", "mg", "Mean difference", "95% CI",
                       "Hedges g", "Alpha decision:", "practical", "causality"):
            self.assertIn(phrase, text)
        self.assertNotIn("proves", text)
        self.assertNotRegex(text, r"p=0(?:[;, ]|$)")
        structured["statistics"] = dict(statistics, p_value=0.0)
        self.assertIn("p<1e-300", run.interpret_analysis(structured))

    def test_descriptive_error_and_holm_interpretations_are_scoped(self) -> None:
        descriptive = {
            "id": "desc", "kind": "descriptive", "status": "success", "table": "observed",
            "fields": {"value": {"kind": "number", "unit": "mg", "eligible_n": 3,
                                  "analytic_n": 2, "missing_n": 1, "mean": 2.5,
                                  "mean_ci": {"low": 1, "high": 4, "confidence_level": 0.95},
                                  "median": 2.5, "sample_sd": 2.1}},
        }
        desc_text = run.interpret_analysis(descriptive)
        self.assertIn("only the observed analysis rows", desc_text)
        self.assertIn("no alpha decision applies", desc_text)
        error_text = run.interpret_analysis({"id": "bad", "kind": "regression", "status": "error", "error": "no complete rows"})
        self.assertIn("Missing output", error_text)
        self.assertIn("not evidence of no effect", error_text)
        statistics = run.welch_two_sample([1, 2, 3, 4], [1, 2, 3, 5], SETTINGS)
        posthoc_result = {
            "id": "posthoc", "kind": "group_comparison", "status": "success", "alpha": 0.05,
            "selected_test": "welch_t", "design": "independent", "outcome": "value", "units": {"value": "mg"},
            "group_order": ["A", "B", "C"], "statistics": statistics,
            "posthoc": {"comparisons": [{"first_group": "A", "second_group": "C", "estimate_name": "Mean difference",
                                          "estimate": 3, "familywise_bonferroni_ci": {"low": 1, "high": 5, "confidence_level": 0.98},
                                          "unadjusted_p": 0.001, "holm_adjusted_p": 0.04}]},
        }
        posthoc_text = run.interpret_analysis(posthoc_result)
        self.assertIn("Holm-adjusted p=0.04", posthoc_text)
        self.assertIn("Holm alpha decision: reject", posthoc_text)
        self.assertNotIn("unadjusted p=0.001", posthoc_text)

    def test_contract_aliases_keep_original_fields(self) -> None:
        analyses = [{"id": "a", "interpretation": "Structured interpretation; do_not_reject."}]
        context = {
            "payload": {"analyses": analyses}, "figures": ["figures/a.png"], "case_id": "case", "status": "complete",
            "uncertainty": [], "change_records": [], "sources": [],
        }
        contract = {
            "case_id": "", "status": "", "results": [], "statistics": {}, "analysis_results": [],
            "interpretation": "", "report": {}, "results_report": [], "report_path": "",
            "figures": [], "visualizations": [], "code": "", "run_log": "", "logs": "",
            "quality_report": "", "change_records": [], "sources": [], "uncertainty": [],
        }
        result, issues = run.materialize_contract(contract, context)
        self.assertEqual(issues, [])
        self.assertEqual(result["interpretation"], "interpretation.md")
        self.assertEqual(result["report_path"], "interpretation.md")
        self.assertEqual(result["report"]["joined"], analyses[0]["interpretation"])
        self.assertEqual(result["results_report"], [analyses[0]["interpretation"]])
        self.assertEqual(result["visualizations"], ["figures/a.png"])
        self.assertEqual(result["logs"], "run-log.json")
        self.assertEqual(result["code"], "scripts/run.py")
        self.assertEqual(result["results"], analyses)
        self.assertIs(result["statistics"], context["payload"])
        self.assertIn("interpretation", run.COMMON_CONTRACT_FIELDS)


class AuditEnhancementTests(TempCase):
    def test_population_export_retains_excluded_duplicate_and_nested_raw(self) -> None:
        records = [
            {"id": "a", "value": "1", "nested": {"b": [2, 1]}},
            {"id": "a", "value": "1", "nested": {"b": [2, 1]}},
            {"id": "b", "value": "bad", "nested": ["x", 2]},
            {"id": "c", "value": "3", "nested": None},
        ]
        (self.input / "observations.json").write_text(json.dumps(records), encoding="utf-8")
        table = run.load_table({
            "name": "JSON observed", "source": {"path": "observations.json", "format": "json"},
            "fields": {"id": categorical(), "value": numeric("mg"), "nested": categorical()},
            "duplicates": {"keys": ["id"], "action": "exclude_exact", "drop_exact_duplicates": True},
            "missing_sentinels": {},
        }, self.input)
        relative = run.export_analysis_population(table, self.output)
        self.assertEqual(relative, "tables/JSON-observed-analysis-population.csv")
        self.assertEqual(len(table.raw_rows), 4)
        self.assertEqual(len(table.all_clean_rows), 4)
        self.assertEqual(len(table.clean_rows), 3)
        with (self.output / relative).open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1]["status"], "excluded_exact_duplicate")
        self.assertEqual(rows[1]["included"], "0")
        self.assertEqual(rows[1]["exact_duplicate_of_source_row"], "0")
        self.assertEqual(rows[0]["raw__nested"], '{"b":[2,1]}')
        self.assertEqual(rows[2]["clean__value"], "")
        self.assertIn("value", rows[2]["conversion_error_fields"])
        changes = table.audit["scientific_changes"]
        self.assertEqual({change["action"] for change in changes}, {"exclude_exact_duplicate", "convert_to_missing"})
        for change in changes:
            for key in ("table", "source_row", "field", "original", "cleaned", "action", "reason", "rule", "source"):
                self.assertIn(key, change)
            self.assertFalse(change["action"].startswith("imput"))

    def test_end_to_end_snapshot_code_aliases_and_row_reconciliation(self) -> None:
        self.write_csv("synthetic.csv", ["group", "value"], [["A", 1], ["A", 1], ["B", "bad"], ["B", 3]])
        contract = {name: [] if name in {"results", "analysis_results", "figures", "change_records", "sources", "uncertainty"}
                    else {} if name == "statistics" else "" for name in run.COMMON_CONTRACT_FIELDS}
        contract.update({"visualizations": [], "logs": "", "report": {}, "results_report": [], "report_path": ""})
        self.write_case(contract, "audit-enhanced")
        engine = run.Engine(self.input, self.work, self.output)
        self.assertEqual(engine.prepare(), 0)
        inventory = json.loads((self.work / "source-inventory.json").read_text(encoding="utf-8"))
        entry = next(item for item in inventory["sources"] if item["path"] == "synthetic.csv")
        output_original = self.output / entry["output_original_path"]
        work_original = Path(entry["snapshot_path"])
        self.assertEqual(output_original.read_bytes(), (self.input / "synthetic.csv").read_bytes())
        self.assertEqual(entry["output_original_sha256"], hashlib.sha256(output_original.read_bytes()).hexdigest())
        work_hash = run.sha256_file(work_original)
        code_copy = self.output / "scripts" / "run.py"
        self.assertEqual(run.sha256_file(code_copy), run.sha256_file(ROOT / "scripts" / "run.py"))
        fields = {"group": categorical(), "value": numeric("mg")}
        analysis = {"id": "describe", "enabled": True, "table": "observed", "kind": "descriptive", "fields": ["value"]}
        plan = plan_for(fields, [analysis])
        plan["tables"][0]["duplicates"] = {"keys": [], "action": "exclude_exact", "drop_exact_duplicates": True}
        self.write_plan(plan)
        engine = run.Engine(self.input, self.work, self.output)
        self.assertEqual(engine.analyze(), 0)
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        payload = json.loads((self.output / "statistics.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "complete", msg=json.dumps(payload["reconciliation"]))
        self.assertEqual(result["code"], "scripts/run.py")
        self.assertNotRegex(json.dumps(result), r"[A-Za-z]:\\\\Users")
        self.assertEqual(result["interpretation"], "interpretation.md")
        self.assertEqual(result["report_path"], "interpretation.md")
        self.assertEqual(result["visualizations"], result["figures"])
        self.assertEqual(result["logs"], "run-log.json")
        self.assertIn("Descriptive analysis", (self.output / "interpretation.md").read_text(encoding="utf-8"))
        self.assertIn("interpretation.md", (self.output / "quality-report.md").read_text(encoding="utf-8"))
        row_relative = payload["row_tables"]["observed"]
        self.assertIsNotNone(result["results"][0]["row_table"])
        with (self.output / row_relative).open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(row["status"] == "included" for row in rows), 3)
        self.assertEqual(sum(row["status"] == "excluded_exact_duplicate" for row in rows), 1)
        self.assertAlmostEqual(payload["reconciliation"]["row_exports"]["tables"]["observed"]["recomputed_numeric_means"]["value"], 2.0)
        self.assertTrue(payload["reconciliation"]["passed"])
        self.assertEqual(run.sha256_file(work_original), work_hash)
        original_row_bytes = (self.output / row_relative).read_bytes()
        with (self.output / row_relative).open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            corrupted = list(reader)
            fieldnames = reader.fieldnames
        next(row for row in corrupted if row["status"] == "included")["clean__value"] = "999"
        with (self.output / row_relative).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(corrupted)
        reconciliation = engine.reconcile(payload, result, result["figures"], [analysis])
        joined_failures = "\n".join(reconciliation["failures"])
        self.assertFalse(reconciliation["passed"])
        self.assertIn("Row export SHA-256 changed", joined_failures)
        self.assertIn("reported mean", joined_failures)
        (self.output / row_relative).write_bytes(original_row_bytes)
        self.assertTrue(engine.reconcile(payload, result, result["figures"], [analysis])["passed"])
        original_code_bytes = code_copy.read_bytes()
        code_copy.write_bytes(b"corrupted code copy")
        code_reconciliation = engine.reconcile(payload, result, result["figures"], [analysis])
        self.assertFalse(code_reconciliation["passed"])
        self.assertIn("Copied scripts/run.py SHA-256", "\n".join(code_reconciliation["failures"]))
        code_copy.write_bytes(original_code_bytes)
        self.assertTrue(engine.reconcile(payload, result, result["figures"], [analysis])["passed"])

    def test_missing_output_original_blocks_analysis_without_recreation(self) -> None:
        self.synthetic_values_for_snapshot_test()
        self.write_case({name: [] if name in {"results", "analysis_results", "figures", "change_records", "sources", "uncertainty"}
                         else {} if name == "statistics" else "" for name in run.COMMON_CONTRACT_FIELDS})
        self.run_cli(prepare=True)
        inventory = json.loads((self.work / "source-inventory.json").read_text(encoding="utf-8"))
        entry = next(item for item in inventory["sources"] if item["path"] == "synthetic.csv")
        output_original = self.output / entry["output_original_path"]
        work_original = Path(entry["snapshot_path"])
        work_hash = run.sha256_file(work_original)
        output_original.unlink()
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg"),
                  "x": numeric("cm"), "y": numeric("cm")}
        self.write_plan(plan_for(fields, [{"id": "describe", "enabled": True, "table": "observed", "kind": "descriptive",
                                           "fields": ["value"]}]))
        self.run_cli()
        result = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["results"], [])
        quality = json.loads((self.output / "quality-report.json").read_text(encoding="utf-8"))
        self.assertTrue(any(issue["code"] == "source_verification_failed" for issue in quality["issues"]))
        self.assertFalse(output_original.exists())
        self.assertEqual(run.sha256_file(work_original), work_hash)

    def synthetic_values_for_snapshot_test(self) -> None:
        self.write_csv("synthetic.csv", ["group", "pair", "value", "x", "y"], [
            ["A", "p1", 1, 1, 2.1], ["A", "p2", 2, 2, 4.0],
            ["B", "p3", 3, 3, 5.2], ["B", "p4", 4, 4, 8.1],
        ])

    def test_paired_analysis_uses_aligned_pair_figure(self) -> None:
        self.write_csv("synthetic.csv", ["group", "pair", "value"], [
            ["before", "a", 1], ["after", "a", 2],
            ["before", "b", 2], ["after", "b", 4],
            ["before", "c", 4], ["after", "c", 5],
            ["before", "d", 3], ["after", "d", 6],
        ])
        fields = {"group": categorical(), "pair": categorical(), "value": numeric("mg")}
        table = run.load_table({"name": "observed", "source": {"path": "synthetic.csv", "format": "csv"},
                                "fields": fields, "duplicates": {}, "missing_sentinels": {}}, self.input)
        runner = run.AnalysisRunner({"observed": table}, {"observed": {"fields": fields, "source": {"path": "synthetic.csv"}}},
                                    dict(SETTINGS), self.output, None)
        result = runner.run({"id": "paired", "enabled": True, "table": "observed", "kind": "group_comparison",
                             "outcome": "value", "group": "group", "pair_id": "pair", "design": "paired",
                             "test": "paired_t"})
        self.assertEqual(result["status"], "success", msg=result.get("error"))
        self.assertEqual(result["group_order"], ["after", "before"])
        self.assertTrue(result["figures"][0].endswith("aligned-pairs.png"))
        self.assertEqual((self.output / result["figures"][0]).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn("95% CI", result["interpretation"])

    def test_perfect_fit_plot_is_real_png(self) -> None:
        self.write_csv("synthetic.csv", ["x", "y"], [[1, 3], [2, 5], [3, 7], [4, 9], [5, 11], [6, 13]])
        fields = {"x": numeric("cm"), "y": numeric("mg")}
        table = run.load_table({"name": "observed", "source": {"path": "synthetic.csv", "format": "csv"},
                                "fields": fields, "duplicates": {}, "missing_sentinels": {}}, self.input)
        runner = run.AnalysisRunner({"observed": table}, {"observed": {"fields": fields, "source": {"path": "synthetic.csv"}}},
                                    dict(SETTINGS), self.output, None)
        result = runner.run({"id": "perfect", "enabled": True, "table": "observed", "kind": "regression",
                             "outcome": "y", "predictors": ["x"], "se_type": "conventional"})
        self.assertEqual(result["status"], "success", msg=result.get("error"))
        self.assertTrue(result["statistics"]["perfect_fit"])
        self.assertTrue(result["figures"])
        self.assertEqual((self.output / result["figures"][0]).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn("Breusch-Pagan", result["interpretation"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
