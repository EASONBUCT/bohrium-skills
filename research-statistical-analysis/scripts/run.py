#!/usr/bin/env python3
"""Deterministic, dependency-minimal scientific statistical analysis engine.

The prepare pass inventories and snapshots evidence.  The execute pass only runs
analyses explicitly enabled in analysis-plan.json.  No data or answers are built
into this file.  Probability functions are implemented here so NumPy/SciPy are
not prerequisites for inference (SciPy is used only for Shapiro-Wilk when it is
already installed).
"""
from __future__ import annotations

import argparse
import csv
import datetime as _datetime
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import traceback
from collections import Counter, defaultdict
from typing import Any, Iterable, Sequence

import numpy as np

SCHEMA_VERSION = "1.0"
FLAG_VISIBLE = "flag_visible"
DEFAULT_SETTINGS = {
    "alpha": 0.05,
    "confidence_level": 0.95,
    "bootstrap_samples": 2000,
    "permutation_samples": 5000,
    "random_seed": 20261214,
}
SUPPORTED_SUFFIXES = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".sqlite", ".sqlite3", ".db", ".xlsx"}
SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db"}
ANALYSIS_KINDS = {"descriptive", "group_comparison", "correlation", "regression", "contingency"}
GROUP_TESTS = {
    "auto", "welch_t", "student_t", "mann_whitney", "paired_t", "wilcoxon",
    "anova", "welch_anova", "kruskal", "chi_square", "fisher_exact",
}


class AnalysisError(Exception):
    """An actionable, per-analysis failure (not a process crash)."""


class SourceError(Exception):
    """An actionable table/source failure."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.ndarray):
        return _json_safe(value.tolist())
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, Path):
        return str(value)
    return value


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(_json_safe(value), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    path.write_text(text, encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def slug(text: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text)).strip("-.")
    return value[:100] or "analysis"


def stable_seed(base: int, label: str) -> int:
    digest = hashlib.sha256(label.encode("utf-8")).digest()
    return (int(base) + int.from_bytes(digest[:8], "big")) % (2**63 - 1)


def canonical(value: Any) -> str:
    return json.dumps(_json_safe(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def inside_path(root: Path, candidate: str | Path) -> Path:
    root = root.resolve()
    path = Path(candidate)
    if not path.is_absolute():
        path = root / path
    resolved = path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise SourceError("Source path cannot escape the input directory") from exc
    if not resolved.is_file():
        raise SourceError(f"Source is not a regular file: {candidate}")
    return resolved


# ---------------------------------------------------------------------------
# Probability distributions: continued fractions/series, with no SciPy needed.
# ---------------------------------------------------------------------------

def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < 1e-300:
        d = 1e-300
    d = 1.0 / d
    result = d
    for m in range(1, 10001):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        result *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        delta = d * c
        result *= delta
        if abs(delta - 1.0) < 3e-14:
            return result
    raise ArithmeticError("Incomplete beta continued fraction did not converge")


def regularized_beta(x: float, a: float, b: float) -> float:
    if not (a > 0 and b > 0):
        raise ValueError("Beta parameters must be positive")
    if math.isnan(x):
        return math.nan
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        value = bt * _beta_continued_fraction(a, b, x) / a
    else:
        value = 1.0 - bt * _beta_continued_fraction(b, a, 1.0 - x) / b
    return min(1.0, max(0.0, value))


def regularized_gamma_p(a: float, x: float) -> float:
    if a <= 0 or x < 0:
        raise ValueError("Invalid gamma arguments")
    if x == 0:
        return 0.0
    if x >= a + 1.0:
        return 1.0 - regularized_gamma_q(a, x)
    ap = a
    total = 1.0 / a
    delta = total
    for _ in range(10000):
        ap += 1.0
        delta *= x / ap
        total += delta
        if abs(delta) < abs(total) * 3e-14:
            value = total * math.exp(-x + a * math.log(x) - math.lgamma(a))
            return min(1.0, max(0.0, value))
    raise ArithmeticError("Gamma series did not converge")


def regularized_gamma_q(a: float, x: float) -> float:
    if a <= 0 or x < 0:
        raise ValueError("Invalid gamma arguments")
    if x == 0:
        return 1.0
    if x < a + 1.0:
        return 1.0 - regularized_gamma_p(a, x)
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / max(abs(b), tiny) * (1 if b >= 0 else -1)
    h = d
    for i in range(1, 10001):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            value = math.exp(-x + a * math.log(x) - math.lgamma(a)) * h
            return min(1.0, max(0.0, value))
    raise ArithmeticError("Gamma continued fraction did not converge")


def t_cdf(t: float, df: float) -> float:
    if df <= 0:
        raise ValueError("df must be positive")
    if math.isnan(t):
        return math.nan
    if math.isinf(t):
        return 1.0 if t > 0 else 0.0
    x = df / (df + t * t)
    tail = 0.5 * regularized_beta(x, df / 2.0, 0.5)
    return 1.0 - tail if t >= 0 else tail


def t_sf(t: float, df: float) -> float:
    return 1.0 - t_cdf(t, df) if t < 0 else t_cdf(-t, df)


def t_ppf(probability: float, df: float) -> float:
    if not (0.0 < probability < 1.0):
        if probability == 0:
            return -math.inf
        if probability == 1:
            return math.inf
        raise ValueError("probability must be in [0,1]")
    if probability == 0.5:
        return 0.0
    lo, hi = -1.0, 1.0
    while t_cdf(lo, df) > probability:
        lo *= 2.0
        if lo < -1e12:
            break
    while t_cdf(hi, df) < probability:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(160):
        mid = (lo + hi) / 2.0
        if t_cdf(mid, df) < probability:
            lo = mid
        else:
            hi = mid
        if hi - lo < 2e-12 * max(1.0, abs(mid)):
            break
    return (lo + hi) / 2.0


def f_sf(value: float, df1: float, df2: float) -> float:
    if value <= 0:
        return 1.0
    if math.isinf(value):
        return 0.0
    x = df2 / (df2 + df1 * value)
    return regularized_beta(x, df2 / 2.0, df1 / 2.0)


def chi2_cdf(value: float, df: float) -> float:
    if value <= 0:
        return 0.0
    return regularized_gamma_p(df / 2.0, value / 2.0)


def chi2_sf(value: float, df: float) -> float:
    if value <= 0:
        return 1.0
    return regularized_gamma_q(df / 2.0, value / 2.0)


def normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def normal_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def normal_ppf(p: float) -> float:
    if p <= 0:
        return -math.inf if p == 0 else math.nan
    if p >= 1:
        return math.inf if p == 1 else math.nan
    lo, hi = -12.0, 12.0
    for _ in range(140):
        mid = (lo + hi) / 2.0
        if normal_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def two_sided_from_cdf(statistic: float, cdf) -> float:
    p = 2.0 * min(cdf(statistic), 1.0 - cdf(statistic))
    return min(1.0, max(0.0, p))


def average_ranks(values: Sequence[float]) -> tuple[np.ndarray, list[int]]:
    array = np.asarray(values, dtype=float)
    order = np.argsort(array, kind="mergesort")
    sorted_values = array[order]
    ranks = np.empty(len(array), dtype=float)
    ties: list[int] = []
    start = 0
    while start < len(array):
        end = start + 1
        while end < len(array) and sorted_values[end] == sorted_values[start]:
            end += 1
        ranks[order[start:end]] = (start + 1 + end) / 2.0
        if end - start > 1:
            ties.append(end - start)
        start = end
    return ranks, ties


def percentile(values: Sequence[float], q: float | Sequence[float]) -> Any:
    return np.percentile(np.asarray(values, dtype=float), q, method="linear")


def bootstrap_ci(function, settings: dict[str, Any], label: str, level: float | None = None) -> dict[str, Any]:
    """Percentile bootstrap helper; caller supplies a deterministic sampler.

    The resolved PCG64 seed and requested/valid resample counts are always exposed
    so an interval can be independently reproduced without relying on global RNG
    state.  Degenerate resamples are omitted, never converted to zero.
    """
    confidence = settings["confidence_level"] if level is None else level
    samples = int(settings["bootstrap_samples"])
    seed = stable_seed(int(settings["random_seed"]), label)
    metadata = {
        "confidence_level": confidence,
        "method": "deterministic percentile bootstrap; NumPy PCG64; linear percentile",
        "samples": samples, "requested_samples": samples, "seed": seed,
    }
    if samples < 20:
        return {"low": None, "high": None, **metadata, "valid_samples": 0,
                "reason": "At least 20 bootstrap samples are required"}
    values = function(samples, seed)
    finite = np.asarray([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    if len(finite) < max(20, samples // 2):
        return {"low": None, "high": None, **metadata, "valid_samples": int(len(finite)),
                "reason": "Too many degenerate bootstrap resamples"}
    alpha = 1.0 - confidence
    low, high = percentile(finite, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return {
        "low": float(low), "high": float(high), **metadata,
        "valid_samples": int(len(finite)),
    }


# ---------------------------------------------------------------------------
# Input contracts, inventory, plans, and typed table loading.
# ---------------------------------------------------------------------------

def decode_bytes(data: bytes, explicit: str | None = None) -> tuple[str, str]:
    encodings = [explicit] if explicit else []
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        encodings += ["utf-16"]
    elif data.startswith(b"\xef\xbb\xbf"):
        encodings += ["utf-8-sig"]
    encodings += ["utf-8-sig", "utf-8", "gb18030", "cp1252"]
    attempted = []
    for encoding in encodings:
        if not encoding or encoding in attempted:
            continue
        attempted.append(encoding)
        try:
            return data.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            pass
    raise SourceError(f"Could not decode text; attempted {attempted}")


def detect_delimiter(text: str, suffix: str, explicit: str | None = None) -> str:
    if explicit:
        return {"\\t": "\t", "tab": "\t"}.get(explicit, explicit)
    if suffix == ".tsv":
        return "\t"
    sample = text[:65536]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in [",", "\t", ";", "|"]}
        return max(counts, key=counts.get) if max(counts.values()) else ","


def at_path(value: Any, records_key: str | None) -> Any:
    if not records_key:
        return value
    current = value
    for token in records_key.split("."):
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and int(token) < len(current):
            current = current[int(token)]
        else:
            raise SourceError(f"records_key path not found at {token!r}: {records_key}")
    return current


def records_from_json(value: Any, records_key: str | None) -> list[dict[str, Any]]:
    value = at_path(value, records_key)
    if isinstance(value, dict):
        for key in ("records", "data", "rows"):
            if isinstance(value.get(key), list):
                value = value[key]
                break
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise SourceError("JSON input must resolve to an array of record objects")
    return value


def _semicolons_outside_sql_strings(query: str) -> list[int]:
    positions = []
    quote = None
    index = 0
    while index < len(query):
        char = query[index]
        if quote:
            if char == quote:
                if index + 1 < len(query) and query[index + 1] == quote:
                    index += 2
                    continue
                quote = None
        elif char in "'\"`":
            quote = char
        elif char == "[":
            quote = "]"
        elif char == ";":
            positions.append(index)
        index += 1
    return positions


def validate_select_query(query: str) -> str:
    if not isinstance(query, str) or not query.strip():
        raise SourceError("SQLite source requires a nonempty SELECT query")
    cleaned = query.strip()
    positions = _semicolons_outside_sql_strings(cleaned)
    if positions:
        if len(positions) > 1 or positions[0] != len(cleaned) - 1:
            raise SourceError("Multiple SQL statements are rejected")
        cleaned = cleaned[:-1].rstrip()
        if _semicolons_outside_sql_strings(cleaned):
            raise SourceError("Multiple SQL statements are rejected")
    without_comments = re.sub(r"/\*.*?\*/|--[^\r\n]*", " ", cleaned, flags=re.S)
    if not re.match(r"^\s*(SELECT|WITH)\b", without_comments, flags=re.I):
        raise SourceError("Only SELECT/WITH read queries are allowed")
    # Authorizer below is the definitive guard; reject obvious writes early too.
    if re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX)\b", without_comments, re.I):
        raise SourceError("SQL mutation/administrative tokens are rejected")
    return cleaned


def sqlite_readonly_connection(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"

    def authorizer(action, _arg1, _arg2, _database, _source):
        allowed = {
            sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
        }
        # PRAGMA is needed only for inventory table_info and remains read-only.
        if action == sqlite3.SQLITE_PRAGMA and str(_arg1).lower() == "table_info" and _arg2 is not None:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY

    connection = sqlite3.connect(uri, uri=True)
    connection.set_authorizer(authorizer)
    return connection


def sqlite_inventory(path: Path) -> list[dict[str, Any]]:
    result = []
    try:
        connection = sqlite_readonly_connection(path)
        try:
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            for (name,) in tables:
                escaped = str(name).replace("'", "''")
                columns = connection.execute(f"PRAGMA table_info('{escaped}')").fetchall()
                result.append({"table": name, "columns": [{"name": c[1], "declared_type": c[2]} for c in columns]})
        finally:
            connection.close()
    except (sqlite3.Error, SourceError) as exc:
        result.append({"error": f"SQLite inspection failed: {exc}"})
    return result


def balanced_json_value(text: str, start: int) -> Any | None:
    while start < len(text) and text[start].isspace():
        start += 1
    if start >= len(text) or text[start] not in "[{":
        return None
    stack = []
    quote = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                quote = False
            continue
        if char == '"':
            quote = True
        elif char in "[{":
            stack.append("}" if char == "{" else "]")
        elif char in "]}":
            if not stack or char != stack[-1]:
                return None
            stack.pop()
            if not stack:
                try:
                    return json.loads(text[start:index + 1])
                except json.JSONDecodeError:
                    return None
    return None


def extract_task_contract(text: str) -> dict[str, Any] | None:
    match = re.search(r'["\']?output_contract["\']?\s*[:=]', text)
    if not match:
        return None
    return balanced_json_value(text, match.end())


def evidence(input_dir: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"case_id": None, "output_contract": None, "evidence_files": []}
    candidates = sorted(input_dir.rglob("*"), key=lambda p: p.as_posix()) if input_dir.exists() else []
    task_files = [p for p in candidates if p.is_file() and p.name.lower() == "task.md"]
    case_files = [p for p in candidates if p.is_file() and p.name.lower() == "case.json"]
    if task_files:
        path = task_files[0]
        text, encoding = decode_bytes(path.read_bytes())
        result["evidence_files"].append({"path": str(path), "encoding": encoding})
        contract = extract_task_contract(text)
        if isinstance(contract, dict):
            result["output_contract"] = contract
        id_match = re.search(r'["\']?case_id["\']?\s*[:=]\s*["\']([^"\'\r\n]+)', text)
        if id_match:
            result["case_id"] = id_match.group(1)
    if case_files:
        path = case_files[0]
        try:
            case = read_json(path)
            result["evidence_files"].append({"path": str(path), "encoding": "utf-8-sig"})
            if isinstance(case, dict):
                if case.get("case_id") is not None:
                    result["case_id"] = case["case_id"]
                if isinstance(case.get("output_contract"), dict):
                    result["output_contract"] = case["output_contract"]
        except (OSError, json.JSONDecodeError) as exc:
            result["evidence_error"] = f"Could not parse case.json: {exc}"
    return result


def infer_kind(values: Iterable[Any]) -> str:
    nonempty = [v for v in values if v is not None and str(v).strip() != ""]
    if nonempty and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in nonempty):
        return "number"
    if nonempty:
        try:
            for value in nonempty:
                float(str(value).strip())
            return "number"
        except ValueError:
            pass
    return "categorical"


def inspect_delimited(path: Path, source: dict[str, Any] | None = None) -> tuple[list[str], list[dict[str, Any]], str, str]:
    source = source or {}
    data = path.read_bytes()
    text, encoding = decode_bytes(data, source.get("encoding"))
    delimiter = detect_delimiter(text, path.suffix.lower(), source.get("delimiter"))
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise SourceError("Delimited input requires unique, nonempty column names")
    rows = [dict(row) for row in reader]
    if any(None in row for row in rows):
        raise SourceError("A delimited row has more values than the header")
    return list(reader.fieldnames), rows, encoding, delimiter


def build_inventory(input_dir: Path, work_dir: Path, output_dir: Path | None = None) -> dict[str, Any]:
    originals = work_dir / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    output_originals = output_dir / "original" if output_dir is not None else None
    if output_originals is not None:
        output_originals.mkdir(parents=True, exist_ok=True)
    entries = []
    for path in sorted(input_dir.rglob("*"), key=lambda p: p.as_posix()):
        if not path.is_file():
            continue
        relative = path.relative_to(input_dir)
        resolved = path.resolve()
        try:
            resolved.relative_to(input_dir.resolve())
        except ValueError:
            entries.append({"path": relative.as_posix(), "error": "Symlink escapes input; not read"})
            continue
        data = path.read_bytes()
        digest = sha256_bytes(data)
        snapshot_relative = Path(*relative.parts)
        snapshot = originals / snapshot_relative
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(data)
        suffix = path.suffix.lower()
        entry: dict[str, Any] = {
            "path": relative.as_posix(), "size_bytes": len(data), "sha256": digest,
            "snapshot_path": str(snapshot), "snapshot_sha256": sha256_file(snapshot),
            "role": "evidence" if path.name.lower() in {"task.md", "case.json"} else "candidate_data",
            "supported_data_format": suffix in SUPPORTED_SUFFIXES,
        }
        if output_originals is not None:
            output_original = output_originals / snapshot_relative
            output_original.parent.mkdir(parents=True, exist_ok=True)
            output_original.write_bytes(data)
            entry["output_original_path"] = (Path("original") / snapshot_relative).as_posix()
            entry["output_original_sha256"] = sha256_file(output_original)
        if suffix in SUPPORTED_SUFFIXES and entry["role"] != "evidence":
            try:
                if suffix in SQLITE_SUFFIXES:
                    entry["format"] = "sqlite"
                    entry["tables"] = sqlite_inventory(path)
                elif suffix == ".xlsx":
                    entry["format"] = "xlsx"
                    entry["available"] = importlib.util.find_spec("openpyxl") is not None
                    if not entry["available"]:
                        entry["error"] = "XLSX requires openpyxl already installed; no install will be attempted"
                elif suffix in {".json", ".jsonl"}:
                    text, encoding = decode_bytes(data)
                    entry.update({"format": suffix[1:], "encoding": encoding})
                    if suffix == ".json":
                        records = records_from_json(json.loads(text), None)
                    else:
                        records = [json.loads(line) for line in text.splitlines() if line.strip()]
                    if any(not isinstance(row, dict) for row in records):
                        raise SourceError("JSONL rows must be objects")
                    columns = list(dict.fromkeys(str(k) for row in records for k in row))
                    entry.update({"columns": columns, "rows_n": len(records),
                                  "inferred_kinds": {c: infer_kind(row.get(c) for row in records) for c in columns}})
                else:
                    columns, rows, encoding, delimiter = inspect_delimited(path)
                    entry.update({"format": suffix[1:], "encoding": encoding, "delimiter": delimiter,
                                  "columns": columns, "rows_n": len(rows),
                                  "inferred_kinds": {c: infer_kind(row.get(c) for row in rows) for c in columns}})
            except (SourceError, json.JSONDecodeError, csv.Error, OSError) as exc:
                entry["error"] = str(exc)
        entries.append(entry)
    return {
        "schema_version": SCHEMA_VERSION,
        "input_root": str(input_dir.resolve()),
        "originals_policy": "Byte-for-byte copies under work/originals and output/original with SHA-256; current source and both snapshots verified again at execution", 
        "sources": entries,
    }


def make_plan_template(inventory: dict[str, Any]) -> dict[str, Any]:
    tables = []
    for entry in inventory["sources"]:
        if not entry.get("supported_data_format") or entry.get("role") == "evidence":
            continue
        path = entry["path"]
        if entry.get("format") == "sqlite":
            for table_info in entry.get("tables", []):
                if "table" not in table_info:
                    continue
                name = table_info["table"]
                quoted = name.replace('"', '""')
                columns = [c["name"] for c in table_info.get("columns", [])]
                tables.append({
                    "name": f"{Path(path).stem}_{name}", "enabled": False,
                    "source": {"path": path, "format": "sqlite", "query": f'SELECT * FROM "{quoted}"'},
                    "units": {}, "missing_sentinels": {}, 
                    "duplicates": {"keys": [], "action": "flag", "drop_exact_duplicates": False},
                    "fields": {c: {"kind": "categorical", "unit": "", "decimal_separator": ".", "thousands_separators": []} for c in columns},
                })
        elif entry.get("format") == "xlsx":
            tables.append({
                "name": Path(path).stem, "enabled": False,
                "source": {"path": path, "format": "xlsx", "sheet": None},
                "units": {}, "missing_sentinels": {},
                "duplicates": {"keys": [], "action": "flag", "drop_exact_duplicates": False}, "fields": {},
            })
        else:
            fields = {c: {"kind": kind, "unit": "", "decimal_separator": ".", "thousands_separators": []}
                      for c, kind in entry.get("inferred_kinds", {}).items()}
            source = {"path": path, "format": entry.get("format"), "encoding": entry.get("encoding")}
            if "delimiter" in entry:
                source["delimiter"] = entry["delimiter"]
            if entry.get("format") in {"json", "jsonl"}:
                source["records_key"] = None
            tables.append({
                "name": Path(path).stem, "enabled": False, "source": source,
                "units": {}, "missing_sentinels": {},
                "duplicates": {"keys": [], "action": "flag", "drop_exact_duplicates": False}, "fields": fields,
            })
    example = {
        "id": "example_disabled_descriptive", "enabled": False,
        "table": tables[0]["name"] if tables else "flag_visible_table_name",
        "kind": "descriptive", "fields": [], "outcome": None, "group": None,
        "predictors": [], "pair_id": None, "design": "independent", "test": "auto",
        "alternative": "two-sided", "posthoc": None, "missing": "analysis_complete_case",
        "title": "Disabled example: enable only after confirming fields and units",
        "question": "flag_visible_research_question",
    }
    return {
        "schema_version": SCHEMA_VERSION, "settings": dict(DEFAULT_SETTINGS),
        "schema_notes": {
            "activation": "All tables and analyses are disabled by default. Set enabled=true only after reviewing source-inventory.json.",
            "descriptive_fields": "For descriptive analyses, list fields in analysis.fields. Other kinds use outcome/group/predictors/pair_id.",
            "units": "Every numeric field requires a truthful unit in fields[field].unit or units[field]; use no silent conversion.",
            "missing": "Only analysis_complete_case is supported; no imputation or population inference is performed.",
            "duplicates": "Exact rows are excluded only with action=exclude_exact AND drop_exact_duplicates=true. Conflicting key duplicates are flagged and retained.",
            "correlation_test": "test may be auto, pearson, or spearman for correlation. Regression accepts se_type=conventional or HC3.",
            "contingency": "outcome is the row field and group is the column field; sparse RxC tables are partial unless monte_carlo=true.",
        },
        "tables": tables, "analyses": [example],
    }


class TypedTable:
    def __init__(self, name: str, columns: list[str], raw_rows: list[dict[str, Any]],
                 clean_rows: list[dict[str, Any]], audit: dict[str, Any], source: dict[str, Any],
                 all_clean_rows: list[dict[str, Any]] | None = None,
                 row_audit: list[dict[str, Any]] | None = None):
        self.name = name
        self.columns = columns
        # raw_rows always retains every source row, including explicitly excluded
        # exact duplicates.  clean_rows remains the eligible analysis population,
        # preserving all historical analysis semantics.
        self.raw_rows = raw_rows
        self.clean_rows = clean_rows
        self.all_clean_rows = all_clean_rows if all_clean_rows is not None else list(clean_rows)
        self.row_audit = row_audit if row_audit is not None else []
        self.audit = audit
        self.source = source

    def values(self, field: str) -> list[Any]:
        return [row.get(field) for row in self.clean_rows]

    def index_rows(self, fields: Sequence[str]) -> list[dict[str, Any]]:
        return [row for row in self.clean_rows if all(row.get(field) is not None for field in fields)]


def parse_number(value: Any, config: dict[str, Any]) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, np.number)):
        result = float(value)
        return result if math.isfinite(result) else None
    text = str(value).strip()
    if not text:
        return None
    thousands = config.get("thousands_separators", [])
    if isinstance(thousands, str):
        thousands = [thousands]
    for separator in thousands or []:
        if separator:
            text = text.replace(str(separator), "")
    decimal = config.get("decimal_separator", ".") or "."
    if decimal != ".":
        if "." in text and decimal in text:
            raise ValueError("Ambiguous numeric value with both decimal separators")
        text = text.replace(decimal, ".")
    try:
        result = float(text)
    except ValueError as exc:
        raise ValueError(f"Not numeric: {value!r}") from exc
    if not math.isfinite(result):
        return None
    return result


def load_table(table_spec: dict[str, Any], input_dir: Path) -> TypedTable:
    source = dict(table_spec.get("source") or {})
    if "sqlite" in source and isinstance(source["sqlite"], dict):
        sqlite_source = source["sqlite"]
        source.setdefault("path", sqlite_source.get("path"))
        source.setdefault("query", sqlite_source.get("query"))
        source.setdefault("table", sqlite_source.get("table"))
        source.setdefault("format", "sqlite")
    if not source.get("path"):
        raise SourceError("Each enabled table must explicitly identify source.path")
    path = inside_path(input_dir, source["path"])
    suffix = path.suffix.lower()
    file_format = (source.get("format") or {".tsv": "tsv", ".jsonl": "jsonl"}.get(suffix, suffix.lstrip("."))).lower()
    source_audit: dict[str, Any] = {"path": path.relative_to(input_dir.resolve()).as_posix(), "format": file_format}
    if file_format in SQLITE_SUFFIXES or file_format == "sqlite":
        query = source.get("query")
        if not query:
            if not source.get("table"):
                raise SourceError("SQLite source requires source.query or source.table")
            table_name = str(source["table"])
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_ ]*$", table_name):
                raise SourceError("Unsafe SQLite table name; use an explicit SELECT query")
            query = f'SELECT * FROM "{table_name.replace(chr(34), chr(34) * 2)}"'
        query = validate_select_query(query)
        connection = sqlite_readonly_connection(path)
        try:
            cursor = connection.execute(query)
            if cursor.description is None:
                raise SourceError("SQLite query returned no columns")
            columns = [item[0] for item in cursor.description]
            raw_rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        except sqlite3.Error as exc:
            raise SourceError(f"Read-only SQLite query failed: {exc}") from exc
        finally:
            connection.close()
        source_audit["query"] = query
        source_audit["read_only_uri"] = "SQLite read-only URI with mode=ro; absolute local URI omitted from portable results"
    elif file_format in {"csv", "tsv", "txt"}:
        columns, raw_rows, encoding, delimiter = inspect_delimited(path, source)
        source_audit.update({"encoding": encoding, "delimiter": delimiter})
    elif file_format in {"json", "jsonl"}:
        text, encoding = decode_bytes(path.read_bytes(), source.get("encoding"))
        if file_format == "json":
            raw_rows = records_from_json(json.loads(text), source.get("records_key"))
        else:
            raw_rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            if any(not isinstance(row, dict) for row in raw_rows):
                raise SourceError("Every JSONL row must be an object")
        columns = list(dict.fromkeys(str(k) for row in raw_rows for k in row))
        source_audit.update({"encoding": encoding, "records_key": source.get("records_key")})
    elif file_format == "xlsx":
        if importlib.util.find_spec("openpyxl") is None:
            raise SourceError("XLSX declared but openpyxl is unavailable; convert to CSV or install it outside this engine")
        import openpyxl  # type: ignore
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = workbook[source["sheet"]] if source.get("sheet") else workbook.active
            iterator = sheet.iter_rows(values_only=True)
            try:
                header = next(iterator)
            except StopIteration as exc:
                raise SourceError("XLSX sheet is empty") from exc
            columns = [str(v) for v in header]
            raw_rows = [dict(zip(columns, row)) for row in iterator]
            source_audit.update({"sheet": sheet.title, "openpyxl_version": openpyxl.__version__})
        finally:
            workbook.close()
    else:
        raise SourceError(f"Unsupported source format: {file_format}")
    if len(columns) != len(set(columns)) or any(not c for c in columns):
        raise SourceError("Source columns must be unique and nonempty")

    fields = table_spec.get("fields") or {}
    units = table_spec.get("units") or {}
    sentinels = table_spec.get("missing_sentinels") or {}
    for field in fields:
        if field not in columns:
            raise SourceError(f"Declared field {field!r} does not exist in source columns {columns}")
    conversion_errors: Counter = Counter()
    missing_tokens: Counter = Counter()
    clean_rows = []
    row_audit: list[dict[str, Any]] = []
    scientific_changes: list[dict[str, Any]] = []
    table_name = str(table_spec.get("name"))
    source_name = path.relative_to(input_dir.resolve()).as_posix()
    for source_index, raw in enumerate(raw_rows):
        clean = dict(raw)
        conversion_metadata: dict[str, Any] = {}
        missing_metadata: dict[str, Any] = {}
        for field, config in fields.items():
            kind = config.get("kind", "categorical")
            value = raw.get(field)
            field_sentinels = sentinels.get(field, [])
            if not isinstance(field_sentinels, list):
                field_sentinels = [field_sentinels]
            is_missing = value is None or (isinstance(value, str) and value.strip() == "")
            missing_reason = "blank_or_null" if is_missing else None
            if str(value) in {str(v) for v in field_sentinels}:
                is_missing = True
                missing_reason = "declared_missing_sentinel"
            if is_missing:
                clean[field] = None
                missing_tokens[str(value)] += 1
                missing_metadata[field] = {"original": _json_safe(value), "reason": missing_reason}
                continue
            try:
                if kind == "number":
                    merged = dict(config)
                    if field in units and not merged.get("unit"):
                        merged["unit"] = units[field]
                    clean[field] = parse_number(value, merged)
                    if clean[field] is None:
                        missing_tokens[str(value)] += 1
                        message = "Numeric value is not finite"
                        conversion_errors[field] += 1
                        conversion_metadata[field] = {"original": _json_safe(value), "cleaned": None,
                                                      "reason": message}
                        missing_metadata[field] = {"original": _json_safe(value), "reason": "numeric_conversion_failure"}
                        scientific_changes.append({
                            "record_type": "scientific_data_change", "table": table_name,
                            "source_row": source_index, "source_row_index": source_index, "field": field,
                            "original": _json_safe(value), "cleaned": None, "action": "convert_to_missing",
                            "reason": message,
                            "rule": "Declared numeric conversion rejects nonfinite values; observation remains missing with no imputation",
                            "source": source_name,
                        })
                elif kind == "date":
                    text = str(value).strip()
                    _datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
                    clean[field] = text
                elif kind == "categorical":
                    clean[field] = str(value)
                else:
                    raise SourceError(f"Unsupported kind {kind!r} for {field}")
            except (ValueError, TypeError) as exc:
                clean[field] = None
                conversion_errors[field] += 1
                conversion_metadata[field] = {"original": _json_safe(value), "cleaned": None,
                                              "reason": str(exc)}
                missing_metadata[field] = {"original": _json_safe(value), "reason": "conversion_failure"}
                if kind == "number":
                    scientific_changes.append({
                        "record_type": "scientific_data_change", "table": table_name,
                        "source_row": source_index, "source_row_index": source_index, "field": field,
                        "original": _json_safe(value), "cleaned": None, "action": "convert_to_missing",
                        "reason": str(exc),
                        "rule": "Declared numeric conversion failed and the value remains missing; no imputation is applied",
                        "source": source_name,
                    })
        clean_rows.append(clean)
        row_audit.append({"source_row_index": source_index, "conversion_errors": conversion_metadata,
                          "missing_fields": missing_metadata})

    raw_signatures = [canonical([row.get(c) for c in columns]) for row in raw_rows]
    counts = Counter(raw_signatures)
    exact_extra = sum(n - 1 for n in counts.values())
    exact_groups = sum(1 for n in counts.values() if n > 1)
    duplicates = table_spec.get("duplicates") or {}
    keys = duplicates.get("keys") or []
    for key in keys:
        if key not in columns:
            raise SourceError(f"Duplicate key {key!r} does not exist")
    key_groups: dict[str, list[int]] = defaultdict(list)
    if keys:
        for index, raw in enumerate(raw_rows):
            key_groups[canonical([raw.get(k) for k in keys])].append(index)
    conflict_groups = 0
    conflict_rows = 0
    conflict_indices: set[int] = set()
    for indices in key_groups.values():
        signatures = {raw_signatures[i] for i in indices}
        if len(indices) > 1 and len(signatures) > 1:
            conflict_groups += 1
            conflict_rows += len(indices)
            conflict_indices.update(indices)
    exclude_exact = duplicates.get("action") == "exclude_exact" and duplicates.get("drop_exact_duplicates") is True
    indices_to_keep = []
    seen: dict[str, int] = {}
    exact_excluded = 0
    for index, signature in enumerate(raw_signatures):
        duplicate_of = seen.get(signature)
        details = row_audit[index]
        details["exact_duplicate"] = duplicate_of is not None
        details["exact_duplicate_of_source_row"] = duplicate_of
        details["same_key_conflict"] = index in conflict_indices
        if exclude_exact and duplicate_of is not None:
            exact_excluded += 1
            details["included"] = False
            details["status"] = "excluded_exact_duplicate"
            details["excluded_reason"] = f"Exact duplicate of original source row {duplicate_of}"
            scientific_changes.append({
                "record_type": "scientific_data_change", "table": table_name,
                "source_row": index, "source_row_index": index, "field": None,
                "original": _json_safe(raw_rows[index]), "cleaned": None, "action": "exclude_exact_duplicate",
                "reason": f"Exact duplicate of original source row {duplicate_of}; excluded only by explicit duplicate policy",
                "rule": "duplicates.action=exclude_exact AND duplicates.drop_exact_duplicates=true; first occurrence retained",
                "source": source_name, "duplicate_of_source_row": duplicate_of,
            })
            continue
        details["included"] = True
        details["status"] = "included"
        details["excluded_reason"] = None
        seen.setdefault(signature, index)
        indices_to_keep.append(index)
    all_clean_rows = list(clean_rows)
    eligible_clean_rows = [clean_rows[i] for i in indices_to_keep]
    source_audit["sha256"] = sha256_file(path)
    audit = {
        "raw_n": len(raw_signatures), "eligible_n": len(eligible_clean_rows),
        "exact_duplicate_groups": exact_groups, "exact_duplicate_rows_beyond_first": exact_extra,
        "exact_duplicates_excluded": exact_excluded,
        "duplicate_policy": {"keys": keys, "action": duplicates.get("action", "flag"),
                             "drop_exact_duplicates": duplicates.get("drop_exact_duplicates", False),
                             "effective": "exclude_exact" if exclude_exact else "flag_and_include"},
        "same_key_conflicting_groups": conflict_groups, "same_key_conflicting_rows": conflict_rows,
        "conversion_errors": dict(conversion_errors), "missing_tokens": dict(missing_tokens),
        "scientific_changes": scientific_changes, "all_original_raw_clean_rows_retained": True,
        "imputation": "none", "source": source_audit,
        "source_sha256": sha256_file(path),
    }
    return TypedTable(table_name, columns, raw_rows, eligible_clean_rows, audit, source,
                      all_clean_rows=all_clean_rows, row_audit=row_audit)


def row_csv_value(value: Any) -> Any:
    """Keep scalar cells readable and nested values canonical/unambiguous."""
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return canonical(value)
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        return _json_safe(value)
    return value


def export_analysis_population(table: TypedTable, output_dir: Path) -> str:
    """Export one auditable raw/clean row for every original source row."""
    relative = Path("tables") / f"{slug(table.name)}-analysis-population.csv"
    path = output_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata_columns = [
        "source_row_index", "status", "included", "excluded_reason",
        "exact_duplicate", "exact_duplicate_of_source_row", "same_key_conflict",
        "conversion_error_fields", "conversion_error_metadata",
        "missing_fields", "missing_field_metadata",
    ]
    raw_columns = [f"raw__{field}" for field in table.columns]
    clean_columns = [f"clean__{field}" for field in table.columns]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(metadata_columns + raw_columns + clean_columns)
        for index, (raw, clean, details) in enumerate(zip(
                table.raw_rows, table.all_clean_rows, table.row_audit)):
            conversion = details.get("conversion_errors", {})
            missing = details.get("missing_fields", {})
            writer.writerow([
                index, details.get("status"), int(bool(details.get("included"))),
                details.get("excluded_reason") or "",
                int(bool(details.get("exact_duplicate"))),
                "" if details.get("exact_duplicate_of_source_row") is None else details["exact_duplicate_of_source_row"],
                int(bool(details.get("same_key_conflict"))),
                canonical(sorted(conversion)), canonical(conversion),
                canonical(sorted(missing)), canonical(missing),
            ] + [row_csv_value(raw.get(field)) for field in table.columns]
              + [row_csv_value(clean.get(field)) for field in table.columns])
    table.audit["row_table"] = relative.as_posix()
    table.audit["row_table_sha256"] = sha256_file(path)
    return relative.as_posix()


# ---------------------------------------------------------------------------
# Descriptive statistics and diagnostics.
# ---------------------------------------------------------------------------

def numeric_summary(values: Sequence[float], confidence_level: float = 0.95) -> dict[str, Any]:
    array = np.asarray(values, dtype=float)
    n = len(array)
    result: dict[str, Any] = {"n": n}
    if n == 0:
        result.update({"reason": "No nonmissing numeric observations"})
        return result
    mean = float(np.mean(array))
    sd = float(np.std(array, ddof=1)) if n >= 2 else None
    variance = sd**2 if sd is not None else None
    q1, median, q3 = [float(v) for v in percentile(array, [25, 50, 75])]
    iqr = q3 - q1
    lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    iqr_mask = (array < lower) | (array > upper) if iqr > 0 else np.zeros(n, dtype=bool)
    deviations = np.abs(array - median)
    mad = float(np.median(deviations))
    if mad > 0:
        robust_z = 0.6744897501960817 * (array - median) / mad
        robust_mask = np.abs(robust_z) > 3.5
        robust_reason = None
    else:
        robust_z = None
        robust_mask = np.zeros(n, dtype=bool)
        robust_reason = "MAD is zero; robust z outliers are not defined (no values excluded)"
    centered = array - mean
    m2 = float(np.mean(centered**2))
    if m2 > 0:
        skewness = float(np.mean(centered**3) / m2**1.5)
        excess_kurtosis = float(np.mean(centered**4) / m2**2 - 3.0)
    else:
        skewness = None
        excess_kurtosis = None
    result.update({
        "mean": mean, "sample_sd": sd, "sample_variance": variance,
        "standard_error": sd / math.sqrt(n) if sd is not None else None,
        "min": float(np.min(array)), "q1": q1, "median": median, "q3": q3,
        "max": float(np.max(array)), "iqr": iqr, "range": float(np.max(array) - np.min(array)),
        "skewness": skewness, "excess_kurtosis": excess_kurtosis,
        "mad": mad, "mad_definition": "median absolute deviation from the median, unscaled",
        "percentile_method": "NumPy linear (type 7): (n-1)q interpolation",
        "moment_convention": "Skewness and excess kurtosis use population central moments; sample SD/variance use ddof=1",
        "outliers": {
            "iqr_1_5_n": int(np.sum(iqr_mask)), "iqr_1_5_indices_zero_based": np.flatnonzero(iqr_mask).tolist(),
            "iqr_lower_fence": lower, "iqr_upper_fence": upper,
            "robust_mad_n": int(np.sum(robust_mask)), "robust_mad_indices_zero_based": np.flatnonzero(robust_mask).tolist(),
            "robust_mad_rule": "|0.67448975*(x-median)/MAD| > 3.5", "robust_reason": robust_reason,
            "action": "flag_only_no_exclusion",
        },
    })
    if n >= 2 and sd is not None:
        critical = t_ppf(1.0 - (1.0 - confidence_level) / 2.0, n - 1)
        half = critical * sd / math.sqrt(n)
        result["mean_ci"] = {"low": mean - half, "high": mean + half,
                              "confidence_level": confidence_level, "method": "Student t"} 
    else:
        result["mean_ci"] = {"low": None, "high": None, "reason": "At least two observations are required"}
    return result


def categorical_summary(values: Sequence[Any]) -> dict[str, Any]:
    counts = Counter(str(v) for v in values if v is not None)
    n = sum(counts.values())
    return {
        "n": n, "counts": dict(sorted(counts.items())),
        "proportions": {key: value / n for key, value in sorted(counts.items())} if n else {},
    }


def normality_diagnostic(values: Sequence[float], scipy_module: Any = None) -> dict[str, Any]:
    array = np.asarray(values, dtype=float)
    n = len(array)
    if n < 3:
        return {"method": "not_run", "n": n, "p_value": None,
                "limitation": "Normality diagnostics require at least three observations"}
    if n >= 3 and n <= 5000 and scipy_module is not None:
        try:
            statistic, p_value = scipy_module.stats.shapiro(array)
            return {"method": "Shapiro-Wilk", "implementation": "scipy.stats.shapiro",
                    "scipy_version": scipy_module.__version__, "statistic": float(statistic),
                    "p_value": float(p_value), "n": n}
        except (ValueError, ArithmeticError) as exc:
            return {"method": "Shapiro-Wilk attempted", "n": n, "p_value": None,
                    "limitation": str(exc)}
    if np.all(array == array[0]):
        return {"method": "Jarque-Bera fallback", "statistic": None, "p_value": None, "n": n,
                "limitation": "Zero variance; normality is not testable"}
    centered = array - np.mean(array)
    m2 = float(np.mean(centered**2))
    skew = float(np.mean(centered**3) / m2**1.5)
    kurt = float(np.mean(centered**4) / m2**2)
    jb = n / 6.0 * (skew**2 + (kurt - 3.0) ** 2 / 4.0)
    return {
        "method": "Jarque-Bera fallback", "implementation": "sample central moments; chi-square df=2 asymptotic",
        "statistic": jb, "p_value": chi2_sf(jb, 2), "skewness": skew, "kurtosis": kurt, "n": n,
        "limitation": "SciPy unavailable or n>5000; Jarque-Bera is asymptotic and unreliable for small samples",
    }


def brown_forsythe(groups: Sequence[Sequence[float]]) -> dict[str, Any]:
    arrays = [np.asarray(g, dtype=float) for g in groups]
    k = len(arrays)
    n_total = sum(len(g) for g in arrays)
    if k < 2 or n_total <= k or any(len(g) == 0 for g in arrays):
        return {"method": "Brown-Forsythe (Levene median)", "f": None, "p_value": None,
                "reason": "Requires nonempty groups and residual degrees of freedom"}
    transformed = [np.abs(g - np.median(g)) for g in arrays]
    grand = np.mean(np.concatenate(transformed))
    ss_between = sum(len(g) * (float(np.mean(g)) - float(grand))**2 for g in transformed)
    ss_within = sum(float(np.sum((g - np.mean(g))**2)) for g in transformed)
    df1, df2 = k - 1, n_total - k
    if ss_within == 0:
        f_value = 0.0 if ss_between == 0 else math.inf
        p_value = 1.0 if ss_between == 0 else 0.0
        reason = "Within-group transformed variance is zero"
    else:
        msb, msw = ss_between / df1, ss_within / df2
        f_value = msb / msw
        p_value = f_sf(f_value, df1, df2)
        reason = None
    return {"method": "Brown-Forsythe (Levene median absolute deviations)",
            "f": f_value, "df1": df1, "df2": df2, "p_value": p_value, "reason": reason}


def regression_fit(x: Sequence[float], y: Sequence[float]) -> tuple[float, float, np.ndarray]:
    x_array, y_array = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    x_mean = float(np.mean(x_array))
    y_mean = float(np.mean(y_array))
    ssx = float(np.sum((x_array - x_mean)**2))
    if ssx == 0:
        raise AnalysisError("Predictor has zero variance")
    slope = float(np.sum((x_array - x_mean) * (y_array - y_mean)) / ssx)
    intercept = y_mean - slope * x_mean
    return slope, intercept, y_array - (intercept + slope * x_array)


def t_inference(statistic: float, df: int, alternative: str) -> float:
    if math.isinf(statistic):
        if alternative == "two-sided":
            return 0.0
        return 0.0 if (statistic > 0 and alternative == "greater") or (statistic < 0 and alternative == "less") else 1.0
    if alternative == "two-sided":
        return min(1.0, 2.0 * t_sf(abs(statistic), df))
    if alternative == "greater":
        return t_sf(statistic, df)
    return t_cdf(statistic, df)


def normal_inference(z: float, alternative: str) -> float:
    if alternative == "two-sided":
        return min(1.0, 2.0 * normal_sf(abs(z)))
    return normal_sf(z) if alternative == "greater" else normal_cdf(z)


def hedges_g(first: np.ndarray, second: np.ndarray, confidence: float) -> dict[str, Any]:
    n1, n2 = len(first), len(second)
    if n1 < 2 or n2 < 2:
        return {"value": None, "reason": "Hedges g requires n>=2 per group"}
    df = n1 + n2 - 2
    pooled_variance = ((n1 - 1) * np.var(first, ddof=1) + (n2 - 1) * np.var(second, ddof=1)) / df
    if pooled_variance <= 0:
        return {"value": None, "reason": "Pooled SD is zero; standardized effect is undefined"}
    correction = 1.0 - 3.0 / (4.0 * (n1 + n2) - 9.0)
    d = (float(np.mean(first)) - float(np.mean(second))) / math.sqrt(float(pooled_variance))
    g = correction * d
    variance = correction**2 * ((n1 + n2) / (n1 * n2) + d**2 / (2.0 * df))
    critical = normal_ppf(1 - (1 - confidence) / 2)
    half = critical * math.sqrt(variance)
    return {
        "value": g, "correction_J": correction, "pooled_sd": math.sqrt(float(pooled_variance)),
        "sign": "positive means first_group mean > second_group mean",
        "ci": {"low": g - half, "high": g + half, "confidence_level": confidence,
               "method": "normal approximation; approximate CI, not exact"},
    }


def welch_two_sample(first: Sequence[float], second: Sequence[float], settings: dict[str, Any],
                     alternative: str = "two-sided", confidence: float | None = None) -> dict[str, Any]:
    a, b = np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        raise AnalysisError("Welch t requires at least two numeric observations per group")
    mean1, mean2 = float(np.mean(a)), float(np.mean(b))
    var1, var2 = float(np.var(a, ddof=1)), float(np.var(b, ddof=1))
    level = settings["confidence_level"] if confidence is None else confidence
    difference = mean1 - mean2
    se2 = var1 / n1 + var2 / n2
    if se2 == 0:
        raise AnalysisError("Welch t is undefined when both groups have zero variance")
    df = se2**2 / ((var1 / n1)**2 / (n1 - 1) + (var2 / n2)**2 / (n2 - 1))
    se = math.sqrt(se2)
    statistic = difference / se
    critical = t_ppf(1 - (1 - level) / 2, df)
    return {
        "test": "welch_t", "mean_difference": difference, "difference_orientation": "first_group - second_group",
        "welch_df": df, "t": statistic, "p_value": t_inference(statistic, df, alternative),
        "alternative": alternative,
        "ci": {"low": difference - critical * se, "high": difference + critical * se,
               "confidence_level": level, "method": "Welch-Satterthwaite t"},
        "standard_error": se,
        "hedges_g": hedges_g(a, b, level),
    }


def student_two_sample(first: Sequence[float], second: Sequence[float], settings: dict[str, Any],
                       alternative: str) -> dict[str, Any]:
    a, b = np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        raise AnalysisError("Student t requires at least two observations per group")
    var1, var2 = float(np.var(a, ddof=1)), float(np.var(b, ddof=1))
    df = n1 + n2 - 2
    pooled = ((n1 - 1) * var1 + (n2 - 1) * var2) / df
    if pooled == 0:
        raise AnalysisError("Student t is undefined when pooled variance is zero")
    difference = float(np.mean(a) - np.mean(b))
    se = math.sqrt(pooled * (1 / n1 + 1 / n2))
    statistic = difference / se
    critical = t_ppf(1 - (1 - settings["confidence_level"]) / 2, df)
    return {"test": "student_t", "mean_difference": difference, "difference_orientation": "first_group - second_group",
            "df": df, "t": statistic, "p_value": t_inference(statistic, df, alternative),
            "assumption": "Equal population variances assumed because Student t was explicitly requested; not auto-selected",
            "ci": {"low": difference - critical * se, "high": difference + critical * se,
                   "confidence_level": settings["confidence_level"], "method": "pooled Student t"},
            "hedges_g": hedges_g(a, b, settings["confidence_level"])}


def hodges_lehmann(first: np.ndarray, second: np.ndarray) -> float:
    # Vectorized construction is exact: all pairwise first-second differences.
    return float(np.median((first[:, None] - second[None, :]).ravel()))


def independent_rank_biserial(first: np.ndarray, second: np.ndarray) -> float:
    """Rank-biserial correlation with first-minus-second orientation."""
    combined = np.concatenate([first, second])
    ranks, _ = average_ranks(combined)
    n1, n2 = len(first), len(second)
    u1 = float(np.sum(ranks[:n1])) - n1 * (n1 + 1) / 2.0
    return 2.0 * u1 / (n1 * n2) - 1.0


def matched_rank_biserial(nonzero_differences: np.ndarray) -> float | None:
    """Matched rank-biserial effect after excluding zero paired differences."""
    nonzero = np.asarray(nonzero_differences, dtype=float)
    nonzero = nonzero[nonzero != 0]
    if not len(nonzero):
        return None
    ranks, _ = average_ranks(np.abs(nonzero))
    w_plus = float(np.sum(ranks[nonzero > 0]))
    w_minus = float(np.sum(ranks[nonzero < 0]))
    denominator = w_plus + w_minus
    return (w_plus - w_minus) / denominator if denominator else None


def mann_whitney(first: Sequence[float], second: Sequence[float], settings: dict[str, Any],
                 alternative: str, label: str, confidence: float | None = None) -> dict[str, Any]:
    a, b = np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    n1, n2 = len(a), len(b)
    if n1 < 1 or n2 < 1:
        raise AnalysisError("Mann-Whitney requires at least one observation per group")
    combined = np.concatenate([a, b])
    ranks, ties = average_ranks(combined)
    rank1 = float(np.sum(ranks[:n1]))
    u1 = rank1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    n = n1 + n2
    mean_u = n1 * n2 / 2.0
    tie_term = sum(t**3 - t for t in ties)
    variance = n1 * n2 / 12.0 * ((n + 1) - tie_term / (n * (n - 1))) if n > 1 else 0.0
    if variance <= 0:
        raise AnalysisError("Mann-Whitney normal approximation is undefined because all values are tied")
    if alternative == "greater":
        z = (u1 - mean_u - 0.5) / math.sqrt(variance)
    elif alternative == "less":
        z = (u1 - mean_u + 0.5) / math.sqrt(variance)
    else:
        z = math.copysign(max(0.0, abs(u1 - mean_u) - 0.5) / math.sqrt(variance), u1 - mean_u)
    hl = hodges_lehmann(a, b)

    def sampler(samples: int, seed: int):
        rng = np.random.default_rng(seed)
        for _ in range(samples):
            yield hodges_lehmann(rng.choice(a, size=n1, replace=True), rng.choice(b, size=n2, replace=True))

    def effect_sampler(samples: int, seed: int):
        rng = np.random.default_rng(seed)
        for _ in range(samples):
            # Groups are resampled independently at their original sizes.
            resampled_first = rng.choice(a, size=n1, replace=True)
            resampled_second = rng.choice(b, size=n2, replace=True)
            yield independent_rank_biserial(resampled_first, resampled_second)

    level = settings["confidence_level"] if confidence is None else confidence
    effect_ci = bootstrap_ci(effect_sampler, settings, label + ":rank-biserial", level)
    effect_ci.update({
        "method": "deterministic percentile bootstrap of rank-biserial r=2*U_first/(n_first*n_second)-1; independent within-group resampling; NumPy PCG64; linear percentile",
        "resampling_design": "independent groups, separately with replacement at original group sizes",
        "sign": "positive means first-group values tend to exceed second-group values; first minus second orientation",
    })
    return {
        "test": "mann_whitney", "u_first_group": u1, "u_second_group": u2,
        "u_reported": u1 if alternative == "greater" else (u2 if alternative == "less" else min(u1, u2)),
        "z": z, "p_value": normal_inference(z, alternative), "alternative": alternative,
        "p_method": "tie-corrected normal approximation with 0.5 continuity correction",
        "tie_sizes": ties, "rank_biserial": 2.0 * u1 / (n1 * n2) - 1.0,
        "rank_biserial_orientation": "positive means first-group values tend to exceed second-group values",
        "rank_biserial_ci": effect_ci,
        "hodges_lehmann": hl, "hodges_lehmann_orientation": "median of all pairwise first_group - second_group differences",
        "hodges_lehmann_ci": bootstrap_ci(sampler, settings, label + ":HL", level),
    }


def paired_numeric(first: Sequence[float], second: Sequence[float], settings: dict[str, Any],
                   test: str, alternative: str, label: str) -> dict[str, Any]:
    a, b = np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    if len(a) != len(b) or len(a) < 2:
        raise AnalysisError("Paired analysis requires at least two aligned pairs")
    differences = a - b
    n = len(differences)
    if test == "paired_t":
        mean = float(np.mean(differences))
        sd = float(np.std(differences, ddof=1))
        if sd == 0:
            raise AnalysisError("Paired t is undefined because paired differences have zero variance")
        se = sd / math.sqrt(n)
        statistic = mean / se
        df = n - 1
        critical = t_ppf(1 - (1 - settings["confidence_level"]) / 2, df)
        dz = mean / sd
        dz_standard_error = math.sqrt(1.0 / n + dz**2 / (2.0 * (n - 1)))
        dz_critical = normal_ppf(1 - (1 - settings["confidence_level"]) / 2)
        dz_ci = {
            "low": dz - dz_critical * dz_standard_error,
            "high": dz + dz_critical * dz_standard_error,
            "confidence_level": settings["confidence_level"],
            "standard_error": dz_standard_error,
            "method": "approximate two-sided normal interval using SE(dz)=sqrt(1/n + dz^2/(2*(n-1)))",
            "approximation": "Normal approximation for paired Cohen dz; not an exact small-sample interval",
        }
        return {"test": "paired_t", "pairs_n": n, "mean_difference": mean,
                "difference_orientation": "first_group - second_group after exact pair_id alignment",
                "df": df, "t": statistic, "p_value": t_inference(statistic, df, alternative),
                "ci": {"low": mean - critical * se, "high": mean + critical * se,
                       "confidence_level": settings["confidence_level"], "method": "paired t"},
                "dz": dz, "dz_orientation": "mean paired difference divided by its sample SD",
                "dz_ci": dz_ci}
    if test != "wilcoxon":
        raise AnalysisError(f"Unsupported paired test {test}")
    mask = differences != 0
    nonzero = differences[mask]
    zeros_n = n - len(nonzero)
    if len(nonzero) < 2:
        raise AnalysisError("Wilcoxon requires at least two nonzero paired differences")
    ranks, ties = average_ranks(np.abs(nonzero))
    w_plus = float(np.sum(ranks[nonzero > 0]))
    w_minus = float(np.sum(ranks[nonzero < 0]))
    count = len(nonzero)
    mean_w = count * (count + 1) / 4.0
    variance = count * (count + 1) * (2 * count + 1) / 24.0 - sum(t**3 - t for t in ties) / 48.0
    if variance <= 0:
        raise AnalysisError("Wilcoxon variance is zero after tie/zero handling")
    if alternative == "greater":
        z = (w_plus - mean_w - 0.5) / math.sqrt(variance)
    elif alternative == "less":
        z = (w_plus - mean_w + 0.5) / math.sqrt(variance)
    else:
        z = math.copysign(max(0.0, abs(w_plus - mean_w) - 0.5) / math.sqrt(variance), w_plus - mean_w)
    walsh = np.asarray([(differences[i] + differences[j]) / 2.0 for i in range(n) for j in range(i, n)])
    estimate = float(np.median(walsh))

    def sampler(samples: int, seed: int):
        rng = np.random.default_rng(seed)
        for _ in range(samples):
            resample = rng.choice(differences, size=n, replace=True)
            values = [(resample[i] + resample[j]) / 2.0 for i in range(n) for j in range(i, n)]
            yield float(np.median(values))

    def effect_sampler(samples: int, seed: int):
        rng = np.random.default_rng(seed)
        for _ in range(samples):
            # Draw pairs, compute first-second, then discard zeros within each
            # resample.  An all-zero resample has no defined matched effect.
            resample = rng.choice(differences, size=n, replace=True)
            yield matched_rank_biserial(resample[resample != 0])

    effect_ci = bootstrap_ci(effect_sampler, settings, label + ":rank-biserial-matched")
    effect_ci.update({
        "method": "deterministic paired percentile bootstrap of matched rank-biserial (W_plus-W_minus)/(W_plus+W_minus); zeros excluded per resample; NumPy PCG64; linear percentile",
        "resampling_design": "aligned pairs resampled with replacement; zero differences removed separately in every resample",
        "degenerate_rule": "All-zero resamples return None; intervals require enough nondegenerate resamples",
        "sign": "positive means first-group values tend to exceed paired second-group values; first minus second orientation",
    })
    return {"test": "wilcoxon", "pairs_n": n, "nonzero_pairs_n": count, "zero_differences_n": zeros_n,
            "w_plus": w_plus, "w_minus": w_minus, "z": z, "p_value": normal_inference(z, alternative),
            "p_method": "zero-excluded, average-tie signed-rank normal approximation with continuity correction; zero exclusions recorded",
            "tie_sizes_absolute_ranks": ties,
            "rank_biserial_matched": (w_plus - w_minus) / (w_plus + w_minus) if w_plus + w_minus else None,
            "rank_biserial_matched_ci": effect_ci,
            "walsh_median": estimate, "walsh_definition": "median of (d_i+d_j)/2 for i<=j, d=first-second",
            "walsh_median_ci": bootstrap_ci(sampler, settings, label + ":Walsh")}


# ---------------------------------------------------------------------------
# Multi-group tests, correlation, contingency tables, and regression.
# ---------------------------------------------------------------------------

def anova_standard(groups: Sequence[Sequence[float]]) -> dict[str, Any]:
    arrays = [np.asarray(g, dtype=float) for g in groups]
    k = len(arrays)
    if k < 3 or any(len(g) < 2 for g in arrays):
        raise AnalysisError("Standard ANOVA requires at least three groups with n>=2 each")
    n_total = sum(len(g) for g in arrays)
    grand = float(np.mean(np.concatenate(arrays)))
    ss_between = sum(len(g) * (float(np.mean(g)) - grand)**2 for g in arrays)
    ss_within = sum(float(np.sum((g - np.mean(g))**2)) for g in arrays)
    ss_total = ss_between + ss_within
    df1, df2 = k - 1, n_total - k
    if ss_within == 0 or ss_total == 0:
        raise AnalysisError("ANOVA is undefined with zero within-group or total variance")
    f_value = (ss_between / df1) / (ss_within / df2)
    eta = ss_between / ss_total
    omega = (ss_between - df1 * (ss_within / df2)) / (ss_total + ss_within / df2)
    return {"test": "anova", "f": f_value, "df1": df1, "df2": df2, "p_value": f_sf(f_value, df1, df2),
            "ss_between": ss_between, "ss_within": ss_within, "ss_total": ss_total,
            "eta_squared": eta, "omega_squared": omega,
            "effect_labels": "Classical one-way ANOVA eta squared and bias-adjusted omega squared"}


def anova_welch(groups: Sequence[Sequence[float]]) -> dict[str, Any]:
    arrays = [np.asarray(g, dtype=float) for g in groups]
    k = len(arrays)
    if k < 3 or any(len(g) < 2 for g in arrays):
        raise AnalysisError("Welch ANOVA requires at least three groups with n>=2 each")
    variances = [float(np.var(g, ddof=1)) for g in arrays]
    if any(v <= 0 for v in variances):
        raise AnalysisError("Welch ANOVA weights are undefined when any group variance is zero")
    weights = np.asarray([len(g) / v for g, v in zip(arrays, variances)], dtype=float)
    means = np.asarray([np.mean(g) for g in arrays], dtype=float)
    ns = np.asarray([len(g) for g in arrays], dtype=float)
    weight_sum = float(np.sum(weights))
    weighted_mean = float(np.sum(weights * means) / weight_sum)
    correction = float(np.sum((1.0 - weights / weight_sum)**2 / (ns - 1.0)))
    if correction <= 0:
        raise AnalysisError("Welch ANOVA correction has zero denominator")
    numerator = float(np.sum(weights * (means - weighted_mean)**2) / (k - 1))
    f_value = numerator / (1.0 + 2.0 * (k - 2.0) / (k*k - 1.0) * correction)
    df2 = (k*k - 1.0) / (3.0 * correction)
    classical = anova_standard(groups)
    return {"test": "welch_anova", "f": f_value, "df1": k - 1, "df2": df2,
            "p_value": f_sf(f_value, k - 1, df2), "weights": weights.tolist(),
            "weighted_grand_mean": weighted_mean, "welch_correction_sum": correction,
            "formula": "weights=n_i/s_i^2; A=sum(w_i*(mean_i-weighted_mean)^2)/(k-1); B=sum((1-w_i/W)^2/(n_i-1)); F=A/(1+2*(k-2)/(k^2-1)*B); df2=(k^2-1)/(3B)",
            "eta_squared": classical["eta_squared"], "omega_squared": classical["omega_squared"],
            "effect_labels": "UNADJUSTED descriptive classical sums-of-squares effects alongside Welch ANOVA; not Welch-adjusted inference"}


def classical_anova_effects(groups: Sequence[Sequence[float]]) -> tuple[float | None, float | None]:
    """Return ordinary sums-of-squares eta/omega, including for Welch display.

    These effects are deliberately unadjusted descriptive estimands.  Bootstrap
    resampling estimates their sampling uncertainty without relabelling them as
    Welch-adjusted effect sizes.
    """
    arrays = [np.asarray(group, dtype=float) for group in groups]
    if len(arrays) < 3 or any(len(group) < 2 for group in arrays):
        return None, None
    all_values = np.concatenate(arrays)
    grand = float(np.mean(all_values))
    ss_between = sum(len(group) * (float(np.mean(group)) - grand)**2 for group in arrays)
    ss_within = sum(float(np.sum((group - np.mean(group))**2)) for group in arrays)
    ss_total = ss_between + ss_within
    df1 = len(arrays) - 1
    df2 = len(all_values) - len(arrays)
    if ss_total <= 0 or df2 <= 0:
        return None, None
    eta = ss_between / ss_total
    mse = ss_within / df2
    denominator = ss_total + mse
    omega = (ss_between - df1 * mse) / denominator if denominator > 0 else None
    return eta, omega


def anova_effect_cis(groups: Sequence[Sequence[float]], settings: dict[str, Any],
                     label: str) -> dict[str, Any]:
    """Deterministic within-group bootstrap CIs for classical ANOVA effects."""
    arrays = [np.asarray(group, dtype=float) for group in groups]

    def interval(effect_index: int, effect_name: str) -> dict[str, Any]:
        def sampler(samples: int, seed: int):
            rng = np.random.default_rng(seed)
            for _ in range(samples):
                resampled = [rng.choice(group, size=len(group), replace=True) for group in arrays]
                yield classical_anova_effects(resampled)[effect_index]

        result = bootstrap_ci(sampler, settings, label + ":" + effect_name)
        result.update({
            "method": "deterministic independent within-group percentile bootstrap; NumPy PCG64; linear percentile",
            "resampling_design": "Each observed group resampled independently with replacement at its original size",
            "effect_estimand": "Unadjusted classical sums-of-squares effect, not a Welch-adjusted effect",
            "sign_note": "Omega-squared estimates and interval bounds may be negative; values are not truncated",
        })
        return result

    return {"eta_squared_ci": interval(0, "eta-squared"),
            "omega_squared_ci": interval(1, "omega-squared")}


def kruskal_wallis(groups: Sequence[Sequence[float]], settings: dict[str, Any], label: str,
                   bootstrap: bool = False) -> dict[str, Any]:
    arrays = [np.asarray(g, dtype=float) for g in groups]
    if len(arrays) < 3 or any(len(g) < 1 for g in arrays):
        raise AnalysisError("Kruskal-Wallis requires at least three nonempty groups")
    combined = np.concatenate(arrays)
    ranks, ties = average_ranks(combined)
    ns = [len(g) for g in arrays]
    n = len(combined)
    offset = 0
    rank_sums = []
    for size in ns:
        rank_sums.append(float(np.sum(ranks[offset:offset + size])))
        offset += size
    h = 12.0 / (n * (n + 1.0)) * sum(r*r / size for r, size in zip(rank_sums, ns)) - 3.0 * (n + 1.0)
    tie_correction = 1.0 - sum(t**3 - t for t in ties) / (n**3 - n)
    if tie_correction <= 0:
        raise AnalysisError("Kruskal-Wallis is undefined because all observations are tied")
    h /= tie_correction
    df = len(arrays) - 1
    result: dict[str, Any] = {
        "test": "kruskal", "h": h, "tie_corrected_h": h, "tie_correction": tie_correction,
        "df": df, "p_value": chi2_sf(h, df), "tie_sizes": ties,
        "epsilon_squared": h / (n - 1), "epsilon_squared_formula": "tie-corrected H/(N-1)",
    }
    if bootstrap:
        def statistic(sample_groups):
            values = np.concatenate(sample_groups)
            sample_ranks, sample_ties = average_ranks(values)
            total = len(values)
            correction = 1.0 - sum(t**3 - t for t in sample_ties) / (total**3 - total)
            if correction <= 0:
                return None
            sums = []
            start = 0
            for group in sample_groups:
                sums.append(float(np.sum(sample_ranks[start:start + len(group)])))
                start += len(group)
            value = 12.0 / (total * (total + 1)) * sum(r*r / len(g) for r, g in zip(sums, sample_groups)) - 3 * (total + 1)
            return (value / correction) / (total - 1)

        def sampler(samples: int, seed: int):
            rng = np.random.default_rng(seed)
            for _ in range(samples):
                yield statistic([rng.choice(g, size=len(g), replace=True) for g in arrays])
        result["epsilon_squared_ci"] = bootstrap_ci(sampler, settings, label + ":KW-epsilon")
    return result


def holm_adjust(p_values: Sequence[float | None]) -> list[float | None]:
    valid = [(i, p) for i, p in enumerate(p_values) if p is not None and math.isfinite(p)]
    valid.sort(key=lambda item: (item[1], item[0]))
    adjusted: list[float | None] = [None] * len(p_values)
    running = 0.0
    m = len(valid)
    for rank, (index, p) in enumerate(valid):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[index] = running
    return adjusted


def group_diagnostics(groups: Sequence[Sequence[float]], field_configs: dict[str, Any],
                      scipy_module: Any) -> dict[str, Any]:
    normality = [normality_diagnostic(g, scipy_module) for g in groups]
    summaries = [numeric_summary(g) for g in groups]
    ordinal = any(field_configs.get("scale") == "ordinal" for field_configs in [field_configs])
    small = any(len(g) < 8 for g in groups)
    small_non_normal = any(len(g) < 30 and d.get("p_value") is not None and d["p_value"] < 0.01
                           for g, d in zip(groups, normality))
    outlier_rule = any(s.get("n", 0) and s.get("outliers", {}).get("iqr_1_5_n", 0) / s["n"] > 0.10
                       for s in summaries)
    homogeneity = brown_forsythe(groups)
    return {"normality_by_group": normality, "brown_forsythe": homogeneity,
            "ordinal_scale": ordinal, "any_group_n_below_8": small,
            "small_sample_severe_non_normality": small_non_normal,
            "iqr_outlier_fraction_above_0_10": outlier_rule,
            "thresholds": {"small_n": 8, "small_sample_upper_n": 30, "severe_non_normality_p": 0.01,
                           "iqr_outlier_fraction": 0.10}}


def auto_group_test(groups: Sequence[Sequence[float]], design: str, outcome_config: dict[str, Any],
                    alpha: float, scipy_module: Any) -> tuple[str, dict[str, Any]]:
    diagnostics = group_diagnostics(groups, outcome_config, scipy_module)
    if design == "paired":
        selected = "wilcoxon" if (diagnostics["ordinal_scale"] or diagnostics["any_group_n_below_8"]
                                    or diagnostics["small_sample_severe_non_normality"]
                                    or diagnostics["iqr_outlier_fraction_above_0_10"]) else "paired_t"
        tree = "paired: diagnostics are computed on aligned first-minus-second differences; Wilcoxon if ordinal OR n<8 OR (n<30 and difference-normality p<0.01) OR >10% IQR outliers in differences; otherwise paired t. Brown-Forsythe is not a paired-design selector."
    elif len(groups) == 2:
        nonparametric = (diagnostics["ordinal_scale"] or diagnostics["any_group_n_below_8"]
                         or diagnostics["small_sample_severe_non_normality"] or diagnostics["iqr_outlier_fraction_above_0_10"])
        selected = "mann_whitney" if nonparametric else "welch_t"
        tree = "independent two continuous groups: Welch t by default; Mann-Whitney if ordinal OR any n<8 OR (any n<30 and any normality p<0.01) OR any group's IQR-outlier fraction>0.10. Equal-variance diagnostics never switch auto to Student t."
    else:
        nonparametric = (diagnostics["ordinal_scale"] or diagnostics["any_group_n_below_8"]
                         or diagnostics["small_sample_severe_non_normality"] or diagnostics["iqr_outlier_fraction_above_0_10"])
        if nonparametric:
            selected = "kruskal"
            reason = "ordinal/small/severe-non-normal/outlier rule triggered"
        else:
            p = diagnostics["brown_forsythe"].get("p_value")
            if p is not None and p < alpha:
                selected = "welch_anova"
                reason = f"Brown-Forsythe p < alpha ({alpha})"
            else:
                selected = "anova"
                reason = "Brown-Forsythe does not indicate heteroscedasticity (or is not testable); limitations retained"
        tree = f"independent 3+: Kruskal if ordinal OR any n<8 OR (any n<30 and normality p<0.01) OR IQR-outlier fraction>0.10; else Welch ANOVA if Brown-Forsythe p<alpha, otherwise standard ANOVA. Selection reason: {reason}."
    diagnostics["exact_decision_tree"] = tree
    diagnostics["selection_rule"] = "Fixed diagnostic/design rule only; p-values of candidate outcome tests are never compared or minimized"
    diagnostics["selected_test"] = selected
    return selected, diagnostics


def correlation_result(x: Sequence[float], y: Sequence[float], settings: dict[str, Any], method: str,
                       alternative: str, label: str, use_permutation: bool = False) -> dict[str, Any]:
    x_array, y_array = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    n = len(x_array)
    if n < 3:
        raise AnalysisError("Correlation requires at least three complete pairs")
    if np.std(x_array) == 0 or np.std(y_array) == 0:
        raise AnalysisError("Correlation is undefined with a zero-variance variable")
    if method == "spearman":
        x_values, x_ties = average_ranks(x_array)
        y_values, y_ties = average_ranks(y_array)
    elif method == "pearson":
        x_values, y_values = x_array, y_array
        x_ties = y_ties = []
    else:
        raise AnalysisError(f"Unknown correlation method {method}")
    xc, yc = x_values - np.mean(x_values), y_values - np.mean(y_values)
    denominator = math.sqrt(float(np.sum(xc*xc) * np.sum(yc*yc)))
    if denominator == 0:
        raise AnalysisError("Correlation is undefined after ranking because a ranked variable is constant")
    coefficient = float(np.sum(xc * yc) / denominator)
    coefficient = min(1.0, max(-1.0, coefficient))
    df = n - 2
    if abs(coefficient) == 1:
        statistic = math.copysign(math.inf, coefficient)
    else:
        statistic = coefficient * math.sqrt(df / (1.0 - coefficient**2))
    result: dict[str, Any] = {
        "test": method, "n": n, "coefficient": coefficient, "coefficient_name": "Spearman rho" if method == "spearman" else "Pearson r",
        "df": df, "t": statistic, "p_value": t_inference(statistic, df, alternative), "alternative": alternative,
        "x_tie_sizes": x_ties, "y_tie_sizes": y_ties,
    }
    slope, intercept, _ = regression_fit(x_array, y_array)
    result["linear_descriptive_fit"] = {"slope": slope, "intercept": intercept,
                                         "note": "Descriptive OLS fit on original x/y; not causal and not the Spearman estimand"}
    if method == "pearson":
        if n >= 4 and abs(coefficient) < 1:
            z = math.atanh(coefficient)
            se = 1 / math.sqrt(n - 3)
            critical = normal_ppf(1 - (1 - settings["confidence_level"]) / 2)
            result["ci"] = {"low": math.tanh(z - critical * se), "high": math.tanh(z + critical * se),
                            "confidence_level": settings["confidence_level"], "method": "Fisher z transformation"}
        else:
            result["ci"] = {"low": None, "high": None, "reason": "Fisher z CI requires n>=4 and |r|<1"}
    else:
        result["p_method"] = "asymptotic t approximation on average ranks (df=n-2); ties retained in ranks"

        def sampler(samples: int, seed: int):
            rng = np.random.default_rng(seed)
            for _ in range(samples):
                indices = rng.integers(0, n, size=n)
                xr, _ = average_ranks(x_array[indices])
                yr, _ = average_ranks(y_array[indices])
                if np.std(xr) == 0 or np.std(yr) == 0:
                    yield None
                else:
                    yield float(np.corrcoef(xr, yr)[0, 1])
        result["ci"] = bootstrap_ci(sampler, settings, label + ":Spearman")
        if use_permutation:
            permutations = int(settings["permutation_samples"])
            if permutations < 20:
                result["permutation"] = {"p_value": None, "reason": "At least 20 permutations required"}
            else:
                rng = np.random.default_rng(stable_seed(int(settings["random_seed"]), label + ":permutation"))
                exceed = 0
                valid = 0
                for _ in range(permutations):
                    shuffled = rng.permutation(y_array)
                    yr, _ = average_ranks(shuffled)
                    if np.std(yr) == 0:
                        continue
                    value = float(np.corrcoef(x_values, yr)[0, 1])
                    valid += 1
                    if alternative == "two-sided" and abs(value) >= abs(coefficient) - 1e-12:
                        exceed += 1
                    elif alternative == "greater" and value >= coefficient - 1e-12:
                        exceed += 1
                    elif alternative == "less" and value <= coefficient + 1e-12:
                        exceed += 1
                p_mc = (exceed + 1) / (valid + 1) if valid else None
                result["permutation"] = {"p_value": p_mc, "requested_samples": permutations, "valid_samples": valid,
                                          "exceedances": exceed, "method": "deterministic Monte Carlo label permutation with plus-one correction"}
                result["p_value_asymptotic_t"] = result["p_value"]
                result["p_value"] = p_mc
    return result


def fisher_exact_2x2(table: Sequence[Sequence[int]], alternative: str = "two-sided") -> dict[str, Any]:
    a, b = int(table[0][0]), int(table[0][1])
    c, d = int(table[1][0]), int(table[1][1])
    if min(a, b, c, d) < 0:
        raise AnalysisError("Counts cannot be negative")
    r1, r2, c1, c2 = a + b, c + d, a + c, b + d
    n = r1 + r2
    if n == 0 or min(r1, r2, c1, c2) == 0:
        raise AnalysisError("Fisher exact requires nonzero row and column margins")
    denominator = math.comb(n, r1)
    lo, hi = max(0, r1 - c2), min(r1, c1)
    support = list(range(lo, hi + 1))
    probabilities = {x: math.comb(c1, x) * math.comb(c2, r1 - x) / denominator for x in support}
    observed = probabilities[a]
    tolerance = 1e-12 * max(1.0, observed)
    if alternative == "two-sided":
        p_value = sum(p for p in probabilities.values() if p <= observed + tolerance)
    elif alternative == "less":
        p_value = sum(p for x, p in probabilities.items() if x <= a)
    else:
        p_value = sum(p for x, p in probabilities.items() if x >= a)
    return {"test": "fisher_exact", "p_value": min(1.0, p_value), "alternative": alternative,
            "observed_cell_probability": observed, "support_first_cell": support,
            "method": "Exact fixed-margin hypergeometric enumeration; two-sided sums probabilities <= observed within 1e-12 relative tolerance",
            "including_tables_first_cell": [x for x, p in probabilities.items()
                                               if (p <= observed + tolerance if alternative == "two-sided" else
                                                   (x <= a if alternative == "less" else x >= a))]}


def cramers_v_from_counts(counts: np.ndarray) -> float | None:
    """Cramer's V, returning None rather than dividing by empty resample margins."""
    array = np.asarray(counts, dtype=float)
    n = float(np.sum(array))
    if n <= 0 or np.any(np.sum(array, axis=0) == 0) or np.any(np.sum(array, axis=1) == 0):
        return None
    expected = np.outer(np.sum(array, axis=1), np.sum(array, axis=0)) / n
    chi2 = float(np.sum((array - expected)**2 / expected))
    denominator = n * (min(array.shape) - 1)
    return math.sqrt(max(0.0, chi2) / denominator) if denominator else None


def contingency_result(observed: Sequence[Sequence[int]], settings: dict[str, Any], test: str,
                       alternative: str, monte_carlo: bool, label: str) -> dict[str, Any]:
    counts = np.asarray(observed, dtype=int)
    if counts.ndim != 2 or min(counts.shape) < 2:
        raise AnalysisError("Contingency analysis requires at least a 2x2 table after complete-case filtering")
    n = int(np.sum(counts))
    if n == 0 or np.any(np.sum(counts, axis=0) == 0) or np.any(np.sum(counts, axis=1) == 0):
        raise AnalysisError("Contingency table has an empty margin")
    row_sums = np.sum(counts, axis=1)
    col_sums = np.sum(counts, axis=0)
    expected = np.outer(row_sums, col_sums) / n
    chi2 = float(np.sum((counts - expected)**2 / expected))
    df = (counts.shape[0] - 1) * (counts.shape[1] - 1)
    p_chi = chi2_sf(chi2, df)
    denom_v = n * (min(counts.shape) - 1)
    sparse_n = int(np.sum(expected < 5))
    sparse_fraction = sparse_n / expected.size
    sparse = sparse_n > 0 and (counts.shape != (2, 2) or sparse_fraction > 0.20)
    # Reconstruct paired row/column observations from each observed cell and
    # resample those pairs jointly.  The expanded ordering within a cell is
    # arbitrary but fixed, and all resamples share that deterministic ordering.
    bootstrap_rows = np.concatenate([np.repeat(i, int(row_sums[i])) for i in range(counts.shape[0])])
    bootstrap_columns = np.concatenate([
        np.repeat(np.arange(counts.shape[1]), counts[i]) for i in range(counts.shape[0])
    ])

    def effect_sampler(samples: int, seed: int):
        rng = np.random.default_rng(seed)
        for _ in range(samples):
            indices = rng.integers(0, n, size=n)
            resampled = np.zeros_like(counts)
            np.add.at(resampled, (bootstrap_rows[indices], bootstrap_columns[indices]), 1)
            yield cramers_v_from_counts(resampled)

    effect_ci = bootstrap_ci(effect_sampler, settings, label + ":CramersV")
    effect_ci.update({
        "method": "deterministic row-paired percentile bootstrap of Cramer's V=sqrt(chi2/(n*(min(R,C)-1))); NumPy PCG64; linear percentile",
        "resampling_design": "observed row/column label pairs expanded from cells and resampled jointly with replacement at original n",
        "degenerate_rule": "Resamples with an empty row or column margin return None; no plus-one or Haldane correction is used",
        "definition": "Uncorrected Cramer's V; original table dimensions retained",
        "sign": "Nonnegative association magnitude; Cramer's V has no directional sign",
        "haldane_correction": "none",
    })
    result: dict[str, Any] = {
        "n": n, "observed": counts.tolist(), "expected": expected.tolist(),
        "chi_square": {"statistic": chi2, "df": df, "p_value": p_chi,
                       "method": "Pearson asymptotic chi-square", "inference_valid": not sparse},
        "cramers_v": math.sqrt(chi2 / denom_v) if denom_v else None,
        "cramers_v_definition": "sqrt(chi2/(n*(min(R,C)-1))); nonnegative, uncorrected association magnitude with no directional sign",
        "cramers_v_ci": effect_ci,
        "expected_below_5_n": sparse_n, "expected_below_5_fraction": sparse_fraction,
    }
    if counts.shape == (2, 2):
        fisher = fisher_exact_2x2(counts, alternative)
        result["fisher_exact"] = fisher
        a, b = counts[0]
        c, d = counts[1]
        result["odds_orientation"] = "Unconditional sample odds ratio (a*d)/(b*c): odds of column 1 versus column 2 in row 1 divided by that odds in row 2"
        if min(counts.ravel()) > 0:
            odds = float(a * d / (b * c))
            se = math.sqrt(sum(1.0 / int(cell) for cell in counts.ravel()))
            critical = normal_ppf(1 - (1 - settings["confidence_level"]) / 2)
            result["odds_ratio"] = odds
            result["odds_ratio_ci"] = {"low": math.exp(math.log(odds) - critical * se),
                                        "high": math.exp(math.log(odds) + critical * se),
                                        "confidence_level": settings["confidence_level"], "method": "Wald CI on log unconditional sample OR"}
        else:
            result["odds_ratio"] = None
            result["odds_ratio_ci"] = {"low": None, "high": None,
                                        "reason": "Zero cell: unconditional OR or its Wald CI undefined; no Haldane correction was added"}
        selected = "fisher_exact" if test in {"auto", "fisher_exact"} else "chi_square"
        if test not in {"auto", "fisher_exact", "chi_square"}:
            raise AnalysisError(f"Unsupported contingency test {test}")
        result["selected_test"] = selected
        result["status"] = "success"
        if selected == "chi_square" and sparse:
            result["status"] = "partial"
            result["warning"] = "Sparse expected counts: asymptotic chi-square inference is retained only as explicitly invalid diagnostic output; use Fisher exact"
        return result
    if test == "fisher_exact":
        raise AnalysisError("Fisher exact enumeration is implemented only for 2x2 tables")
    result["selected_test"] = "chi_square"
    if sparse and monte_carlo:
        permutations = int(settings["permutation_samples"])
        if permutations < 20:
            result["status"] = "partial"
            result["warning"] = "Sparse RxC table and too few requested Monte Carlo permutations"
            return result
        # Permuting paired column labels within the flattened row assignments preserves both margins.
        row_labels = np.concatenate([np.repeat(i, row_sums[i]) for i in range(counts.shape[0])])
        col_labels = np.concatenate([np.repeat(np.arange(counts.shape[1]), counts[i]) for i in range(counts.shape[0])])
        rng = np.random.default_rng(stable_seed(int(settings["random_seed"]), label + ":contingency"))
        exceed = 0
        for _ in range(permutations):
            shuffled = rng.permutation(col_labels)
            permuted = np.zeros_like(counts)
            np.add.at(permuted, (row_labels, shuffled), 1)
            stat = float(np.sum((permuted - expected)**2 / expected))
            if stat >= chi2 - 1e-12:
                exceed += 1
        result["monte_carlo"] = {"p_value": (exceed + 1) / (permutations + 1), "samples": permutations,
                                  "exceedances": exceed, "method": "deterministic fixed-margin label permutation with plus-one correction"}
        result["selected_test"] = "monte_carlo_chi_square"
        result["status"] = "success"
    elif sparse:
        result["status"] = "partial"
        result["warning"] = "Sparse RxC expected counts: asymptotic chi-square is explicitly marked invalid. Enable monte_carlo=true for fixed-margin Monte Carlo inference; exact RxC Fisher is not implemented."
    else:
        result["status"] = "success"
    return result


def breusch_pagan_lm(residuals: Sequence[float], design: np.ndarray, predictor_df: int,
                     perfect_fit: bool = False) -> dict[str, Any]:
    """Breusch-Pagan LM = n*R2 from OLS of squared residuals on the OLS design."""
    residual_array = np.asarray(residuals, dtype=float)
    design_array = np.asarray(design, dtype=float)
    n = len(residual_array)
    base = {
        "method": "Breusch-Pagan LM: n*R2 from auxiliary OLS of squared residuals on the same intercept and predictor design",
        "df": int(predictor_df), "reference_distribution": "asymptotic chi-square with df equal to the number of predictors (intercept excluded)",
        "assumptions": "Independent observations, a correctly specified conditional mean, finite error moments, and the usual large-sample Breusch-Pagan conditions; results can be sensitive to nonnormality",
        "se_policy": "Diagnostic only: this test never automatically selects or changes conventional/HC3 standard errors",
    }
    if perfect_fit:
        return {**base, "statistic": None, "lm": None, "p_value": None,
                "auxiliary_r_squared": None,
                "reason": "Perfect fit/zero residual sum of squares: squared residuals have no usable variation, so BP and Cook influence summaries are undefined"}
    squared = residual_array**2
    auxiliary_sst = float(np.sum((squared - np.mean(squared))**2))
    auxiliary_scale = max(np.finfo(float).tiny, float(np.sum(squared**2)))
    if auxiliary_sst <= np.finfo(float).eps * auxiliary_scale * max(1, n):
        return {**base, "statistic": None, "lm": None, "p_value": None,
                "auxiliary_r_squared": None,
                "reason": "Zero residual variance or constant squared residuals: auxiliary R2 and the BP LM statistic are undefined"}
    auxiliary_coefficients, _, _, _ = np.linalg.lstsq(design_array, squared, rcond=None)
    auxiliary_residuals = squared - design_array @ auxiliary_coefficients
    auxiliary_sse = max(0.0, float(np.sum(auxiliary_residuals**2)))
    auxiliary_r2 = min(1.0, max(0.0, 1.0 - auxiliary_sse / auxiliary_sst))
    lm = n * auxiliary_r2
    return {**base, "statistic": lm, "lm": lm, "p_value": chi2_sf(lm, int(predictor_df)),
            "auxiliary_r_squared": auxiliary_r2, "auxiliary_n": n, "reason": None}


def ols_regression(y: Sequence[float], predictors: Sequence[Sequence[float]], names: Sequence[str],
                   settings: dict[str, Any], se_type: str, scipy_module: Any) -> dict[str, Any]:
    y_array = np.asarray(y, dtype=float)
    columns = [np.asarray(p, dtype=float) for p in predictors]
    n = len(y_array)
    if not columns:
        raise AnalysisError("Regression requires at least one numeric predictor")
    if any(len(p) != n for p in columns):
        raise AnalysisError("Internal regression predictor length mismatch")
    design = np.column_stack([np.ones(n)] + columns)
    parameter_names = ["intercept"] + list(names)
    rank = int(np.linalg.matrix_rank(design))
    p = design.shape[1]
    df_residual = n - p
    if n <= p:
        raise AnalysisError(f"Insufficient complete cases: n={n}, parameters including intercept={p}; residual df must be positive")
    if rank < p:
        raise AnalysisError(f"Design matrix is collinear/rank deficient: rank={rank}, columns={p}; zero-variance predictors are not silently dropped")
    if np.std(y_array) == 0:
        raise AnalysisError("Regression outcome has zero variance")
    xtx_inverse = np.linalg.inv(design.T @ design)
    coefficients, _, _, _ = np.linalg.lstsq(design, y_array, rcond=None)
    fitted = design @ coefficients
    residuals = y_array - fitted
    sse = float(np.sum(residuals**2))
    centered = y_array - np.mean(y_array)
    sst = float(np.sum(centered**2))
    mse = sse / df_residual
    se_mode = se_type.upper()
    if se_mode not in {"CONVENTIONAL", "HC3"}:
        raise AnalysisError("se_type must be conventional or HC3")
    leverage = np.asarray([design[i] @ xtx_inverse @ design[i] for i in range(n)])
    if se_mode == "HC3":
        if np.any(1.0 - leverage <= 1e-12):
            raise AnalysisError("HC3 is undefined for leverage equal to one")
        scaled = (residuals / (1.0 - leverage))**2
        meat = design.T @ (design * scaled[:, None])
        covariance = xtx_inverse @ meat @ xtx_inverse
        se_method = "HC3: inv(X'X) X' diag((e_i/(1-h_ii))^2) X inv(X'X); t reference df=n-p"
    else:
        covariance = mse * xtx_inverse
        se_method = "Conventional homoscedastic OLS SE: sigma^2 inv(X'X)"
    standard_errors = np.sqrt(np.maximum(0.0, np.diag(covariance)))
    critical = t_ppf(1 - (1 - settings["confidence_level"]) / 2, df_residual)
    records = []
    for index, name in enumerate(parameter_names):
        estimate = float(coefficients[index])
        se = float(standard_errors[index])
        if se == 0:
            statistic = math.copysign(math.inf, estimate) if estimate != 0 else None
            p_value = None if statistic is None else t_inference(statistic, df_residual, "two-sided")
        else:
            statistic = estimate / se
            p_value = t_inference(statistic, df_residual, "two-sided")
        records.append({"term": name, "estimate": estimate, "std_error": se, "t": statistic,
                        "df": df_residual, "p_value": p_value,
                        "ci": {"low": estimate - critical * se, "high": estimate + critical * se,
                               "confidence_level": settings["confidence_level"]}})
    r2 = 1.0 - sse / sst if sst > 0 else None
    adjusted = 1.0 - (1.0 - r2) * (n - 1) / df_residual if r2 is not None else None
    perfect_fit = sse <= np.finfo(float).eps * max(np.finfo(float).tiny, sst) * max(1, n)
    bp = breusch_pagan_lm(residuals, design, p - 1, perfect_fit=perfect_fit)
    if perfect_fit:
        influence = {
            "cooks_distance": [None] * n, "cooks_distance_for_plot": [0.0] * n,
            "cooks_distance_formula": "e_i^2/(p*MSE) * h_ii/(1-h_ii)^2; undefined when MSE=0",
            "max_cooks_distance": None, "n_above_4_over_n": None,
            "reason": "Perfect fit/numerically zero SSE implies MSE=0; Cook's distance and its threshold count are undefined (zero plotting placeholders are not diagnostics)",
            "threshold": 4.0 / n, "leverage": leverage.tolist(),
            "plot_placeholder": True,
        }
    else:
        cook = residuals**2 / (p * mse) * leverage / (1.0 - leverage)**2
        influence = {
            "cooks_distance": cook.tolist(), "cooks_distance_for_plot": cook.tolist(),
            "cooks_distance_formula": "e_i^2/(p*MSE) * h_ii/(1-h_ii)^2",
            "max_cooks_distance": float(np.max(cook)), "n_above_4_over_n": int(np.sum(cook > 4.0 / n)),
            "reason": None, "threshold": 4.0 / n, "leverage": leverage.tolist(),
            "plot_placeholder": False,
        }
    return {
        "test": "ols_regression", "n": n, "parameters_n": p, "rank": rank, "df_residual": df_residual,
        "coefficients": records, "se_type": se_mode, "se_method": se_method,
        "r_squared": r2, "adjusted_r_squared": adjusted, "residual_rmse": math.sqrt(mse),
        "perfect_fit": perfect_fit, "breusch_pagan": bp,
        "residual_normality": ({"method": "not_run", "statistic": None, "p_value": None, "n": n,
                                   "limitation": "Perfect fit/zero SSE: residual normality has no useful diagnostic variation"}
                                  if perfect_fit else normality_diagnostic(residuals, scipy_module)),
        "influence": influence,
        "residuals": residuals.tolist(), "fitted": fitted.tolist(),
        "interpretation_limit": "Associations only; no causal identification or claim is made; BP is diagnostic and never an automatic SE switch",
    }


# ---------------------------------------------------------------------------
# Analysis execution and rendering. Every figure/table is generated at runtime.
# ---------------------------------------------------------------------------

def category_label(value: Any) -> str:
    if isinstance(value, (float, np.floating)):
        return format(float(value), ".15g")
    return str(value)


def align_paired_rows(relevant: Sequence[dict[str, Any]], group_names: Sequence[str], group_field: str,
                      pair_field: str, outcome: str) -> tuple[list[str], list[float], list[float]]:
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in relevant:
        key = (category_label(row[pair_field]), category_label(row[group_field]))
        by_pair[key].append(row)
    duplicate_pairs = [list(key) for key, values in by_pair.items() if len(values) != 1]
    if duplicate_pairs:
        raise AnalysisError(f"Paired alignment failed: duplicate pair_id/group entries {duplicate_pairs[:10]}")
    pair_sets = [{key[0] for key in by_pair if key[1] == name} for name in group_names]
    if pair_sets[0] != pair_sets[1]:
        raise AnalysisError("Paired alignment failed: pair_id sets differ between groups; incomplete pairs are not dropped")
    ordered_pairs = sorted(pair_sets[0])
    first = [float(by_pair[(pair, group_names[0])][0][outcome]) for pair in ordered_pairs]
    second = [float(by_pair[(pair, group_names[1])][0][outcome]) for pair in ordered_pairs]
    return ordered_pairs, first, second


def flatten_scalars(value: Any, prefix: str = "") -> list[tuple[str, Any]]:
    rows = []
    if isinstance(value, dict):
        for key in sorted(value):
            if key in {"residuals", "fitted", "cooks_distance", "leverage"}:
                continue
            path = f"{prefix}.{key}" if prefix else str(key)
            rows.extend(flatten_scalars(value[key], path))
    elif isinstance(value, list):
        if all(not isinstance(item, (dict, list)) for item in value):
            if len(value) <= 50:
                rows.append((prefix, canonical(value)))
        else:
            for index, item in enumerate(value):
                rows.extend(flatten_scalars(item, f"{prefix}[{index}]"))
    elif value is None or isinstance(value, (str, int, float, bool)):
        rows.append((prefix, value))
    return rows


def format_result_number(value: Any, probability: bool = False) -> str:
    """Compact, meaningful precision that never reports a nonzero p-value as zero."""
    if value is None:
        return "not available"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return "not available"
    if probability and number <= 0:
        return "<1e-300"
    if number != 0 and abs(number) < 1e-4:
        return format(number, ".3e")
    return format(number, ".6g")


def probability_text(value: Any, label: str = "p") -> str:
    if value is None:
        return f"{label}=not available"
    try:
        if math.isfinite(float(value)) and float(value) <= 0:
            return f"{label}<1e-300"
    except (TypeError, ValueError):
        pass
    return f"{label}={format_result_number(value, probability=True)}"


def ci_text(ci: Any, unit: str | None = None) -> str:
    suffix = f" {unit}" if unit else ""
    if not isinstance(ci, dict):
        return "CI not available"
    level = ci.get("confidence_level")
    level_text = f"{100 * float(level):g}% " if level is not None else ""
    if ci.get("low") is None or ci.get("high") is None:
        return f"{level_text}CI unavailable ({ci.get('reason', 'degenerate or insufficient evidence')})"
    return (f"{level_text}CI [{format_result_number(ci['low'])}{suffix}, "
            f"{format_result_number(ci['high'])}{suffix}]")


def alpha_decision_text(p_value: Any, alpha: Any, label: str = "Alpha decision") -> str:
    if p_value is None or alpha is None:
        return f"{label}: unavailable because valid p/alpha output is missing; missing evidence is not evidence of no effect"
    try:
        p = float(p_value)
        threshold = float(alpha)
    except (TypeError, ValueError):
        return f"{label}: unavailable because valid p/alpha output is missing"
    if not math.isfinite(p):
        return f"{label}: unavailable because valid p/alpha output is missing"
    decision = "reject" if p < threshold else "do_not_reject"
    return f"{label}: {decision} at alpha={format_result_number(threshold)}; {probability_text(p)}"


def estimate_effect_text(name: str, value: Any, ci: Any = None, unit: str | None = None) -> str:
    suffix = f" {unit}" if unit else ""
    text = f"{name}={format_result_number(value)}{suffix}"
    if ci is not None:
        text += f", {ci_text(ci, unit)}"
    return text


def interpret_analysis(result: dict[str, Any]) -> str:
    """Deterministic prose derived only from one structured analysis result."""
    analysis_id = result.get("id", "analysis")
    kind = result.get("kind", "unknown")
    status = result.get("status", "error")
    if status == "error" or (not result.get("statistics") and not result.get("fields")):
        return (f"{analysis_id}: Missing output: status={status}; {result.get('error', 'required structured output is unavailable')}. "
                "No estimate, alpha decision, practical interpretation, or causal conclusion is available; missing output is not evidence of no effect.")
    alpha = result.get("alpha")
    parts = []
    if status == "partial":
        parts.append(f"Partial output: {result.get('error', 'some requested output or valid inference is missing')}; missing output is not evidence of no effect.")
    if kind == "descriptive":
        parts.append(f"{analysis_id}: Descriptive analysis of observed analysis rows in table {result.get('table')}; no hypothesis test was selected, so no alpha decision applies.")
        for field, summary in (result.get("fields") or {}).items():
            unit = summary.get("unit")
            unit_text = unit or "unit unknown"
            base = (f"Field {field} ({unit_text}): eligible_n={summary.get('eligible_n')}, analytic_n={summary.get('analytic_n')}, "
                    f"missing_n={summary.get('missing_n')}")
            if summary.get("kind") == "number":
                base += f"; mean={format_result_number(summary.get('mean'))} {unit_text}, {ci_text(summary.get('mean_ci'), unit)}"
                base += f"; median={format_result_number(summary.get('median'))} {unit_text}, sample SD={format_result_number(summary.get('sample_sd'))} {unit_text}"
            else:
                base += f"; observed category counts={canonical(summary.get('counts', {}))}"
            parts.append(base + ".")
        parts.append("These summaries describe only the observed analysis rows; they do not generalize beyond those rows, establish practical importance, or support a causal claim.")
        return " ".join(parts)
    if kind == "group_comparison":
        statistics = result.get("statistics") or {}
        selected = result.get("selected_test") or statistics.get("test")
        order = result.get("group_order") or []
        outcome = result.get("outcome")
        unit = (result.get("units") or {}).get(outcome)
        unit_text = unit or "unit unknown"
        parts.append(f"{analysis_id}: Selected test={selected}; design={result.get('design')}; outcome={outcome} ({unit_text}); group order={canonical(order)}.")
        test = statistics.get("test")
        if test in {"welch_t", "student_t", "paired_t"}:
            parts.append(estimate_effect_text("Mean difference (first group minus second group)", statistics.get("mean_difference"), statistics.get("ci"), unit) + ".")
            if test == "paired_t":
                parts.append(estimate_effect_text("Paired Cohen dz", statistics.get("dz"), statistics.get("dz_ci")) +
                             "; dz interval is a normal approximation using SE=sqrt(1/n + dz^2/(2*(n-1))).")
            elif statistics.get("hedges_g"):
                parts.append(estimate_effect_text("Hedges g (first minus second orientation)", statistics["hedges_g"].get("value"), statistics["hedges_g"].get("ci")) + ".")
        elif test == "mann_whitney":
            parts.append(estimate_effect_text("Hodges-Lehmann location shift (median pairwise first minus second)", statistics.get("hodges_lehmann"), statistics.get("hodges_lehmann_ci"), unit) + ".")
            parts.append(estimate_effect_text("Rank-biserial effect (first minus second orientation)", statistics.get("rank_biserial"), statistics.get("rank_biserial_ci")) + ".")
        elif test == "wilcoxon":
            parts.append(estimate_effect_text("Walsh median of paired first-minus-second averages", statistics.get("walsh_median"), statistics.get("walsh_median_ci"), unit) + ".")
            parts.append(estimate_effect_text("Matched rank-biserial effect (first minus second orientation)", statistics.get("rank_biserial_matched"), statistics.get("rank_biserial_matched_ci")) + ".")
        else:
            for group in result.get("group_descriptives") or []:
                parts.append(f"Group {group.get('group')}: mean={format_result_number(group.get('mean'))} {unit_text}, {ci_text(group.get('mean_ci'), unit)}.")
            if "eta_squared" in statistics:
                parts.append(estimate_effect_text("Classical eta_squared", statistics.get("eta_squared"), statistics.get("eta_squared_ci")) + ".")
            if "omega_squared" in statistics:
                parts.append(estimate_effect_text("Classical omega_squared (negative estimates are not truncated)", statistics.get("omega_squared"), statistics.get("omega_squared_ci")) + ".")
            if "epsilon_squared" in statistics:
                parts.append(estimate_effect_text("Kruskal epsilon_squared", statistics.get("epsilon_squared"), statistics.get("epsilon_squared_ci")) + ".")
        stat_parts = []
        for key in ("t", "z", "f", "h", "u_reported", "w_plus"):
            if statistics.get(key) is not None:
                stat_parts.append(f"{key}={format_result_number(statistics[key])}")
        if statistics.get("df") is not None:
            stat_parts.append(f"df={format_result_number(statistics['df'])}")
        if statistics.get("welch_df") is not None:
            stat_parts.append(f"df={format_result_number(statistics['welch_df'])}")
        if statistics.get("df1") is not None:
            stat_parts.append(f"df=({format_result_number(statistics['df1'])}, {format_result_number(statistics['df2'])})")
        stat_parts.append(probability_text(statistics.get("p_value")))
        parts.append("Inference: " + ", ".join(stat_parts) + "; " + alpha_decision_text(statistics.get("p_value"), alpha) + ".")
        posthoc = result.get("posthoc") or {}
        if posthoc.get("comparisons"):
            parts.append("Posthoc decisions below use Holm-adjusted p-values only; unadjusted p-values are not treated as adjusted:")
            for comparison in posthoc["comparisons"]:
                comparison_text = (f"{comparison.get('first_group')} minus {comparison.get('second_group')}: {comparison.get('estimate_name')}={format_result_number(comparison.get('estimate'))} {unit_text}, "
                                   f"familywise {ci_text(comparison.get('familywise_bonferroni_ci'), unit)}")
                if "effect" in comparison:
                    comparison_text += f"; {comparison.get('effect_name')}={format_result_number(comparison.get('effect'))}, {ci_text(comparison.get('effect_ci'))}"
                parts.append(comparison_text + f"; {probability_text(comparison.get('holm_adjusted_p'), 'Holm-adjusted p')}; "
                             f"{alpha_decision_text(comparison.get('holm_adjusted_p'), alpha, 'Holm alpha decision')}.")
        parts.append("The decision concerns statistical evidence, not practical importance; use the estimates and intervals for practical interpretation. Group differences do not by themselves establish causality.")
        return " ".join(parts)
    if kind == "correlation":
        statistics = result.get("statistics") or {}
        units = result.get("units") or {}
        parts.append(f"{analysis_id}: Selected {result.get('selected_test')} association between predictor {result.get('predictor')} ({units.get(result.get('predictor')) or 'unit unknown'}) and outcome {result.get('outcome')} ({units.get(result.get('outcome')) or 'unit unknown'}).")
        parts.append(estimate_effect_text(statistics.get("coefficient_name", "correlation"), statistics.get("coefficient"), statistics.get("ci")) + ".")
        parts.append(f"n={statistics.get('n')}, t={format_result_number(statistics.get('t'))}, df={format_result_number(statistics.get('df'))}, {probability_text(statistics.get('p_value'))}; {alpha_decision_text(statistics.get('p_value'), alpha)}.")
        parts.append("This is an observed association, not a causal effect; statistical significance does not establish practical importance, and missing evidence does not show absence of association.")
        return " ".join(parts)
    if kind == "regression":
        statistics = result.get("statistics") or {}
        units = result.get("units") or {}
        outcome = result.get("outcome")
        parts.append(f"{analysis_id}: Selected test=ols_regression; design=OLS with intercept on complete analysis rows; outcome={outcome} ({units.get(outcome) or 'unit unknown'}), predictors={canonical(result.get('predictors'))}, planned SE type={statistics.get('se_type')}, n={statistics.get('n')}, residual df={statistics.get('df_residual')}. Group order is not applicable to this regression design.")
        for coefficient in statistics.get("coefficients") or []:
            term = coefficient.get("term")
            if term == "intercept":
                unit = units.get(outcome)
            elif units.get(outcome) and units.get(term):
                unit = f"{units[outcome]}/{units[term]}"
            elif units.get(outcome):
                unit = f"{units[outcome]} per {term} (predictor unit unknown)"
            else:
                unit = None
            parts.append(f"Coefficient {term}: estimate={format_result_number(coefficient.get('estimate'))} {unit or 'unit not fully specified'}, {ci_text(coefficient.get('ci'), unit)}, "
                         f"t={format_result_number(coefficient.get('t'))}, df={format_result_number(coefficient.get('df'))}, {probability_text(coefficient.get('p_value'))}; {alpha_decision_text(coefficient.get('p_value'), alpha)}.")
        parts.append(f"Observed R_squared={format_result_number(statistics.get('r_squared'))}.")
        bp = statistics.get("breusch_pagan") or {}
        parts.append(f"Breusch-Pagan diagnostic: LM={format_result_number(bp.get('statistic'))}, df={format_result_number(bp.get('df'))}, {probability_text(bp.get('p_value'))}"
                     + (f"; {bp.get('reason')}" if bp.get("reason") else "") + ". BP assumes independent observations, a correctly specified mean, finite error moments, and large-sample conditions, can be sensitive to nonnormality, and is not an automatic SE switch.")
        parts.append("Regression estimates describe associations in the complete analysis rows and do not establish causality; coefficient significance is not practical importance.")
        return " ".join(parts)
    if kind == "contingency":
        statistics = result.get("statistics") or {}
        selected = result.get("selected_test")
        parts.append(f"{analysis_id}: Selected {selected} for observed paired categorical rows; row field={result.get('outcome_row_field')} with categories={canonical(result.get('row_categories'))}; column field={result.get('group_column_field')} with categories={canonical(result.get('column_categories'))}; n={statistics.get('n')} (category counts, not measurement units).")
        chi = statistics.get("chi_square") or {}
        parts.append(f"Chi-square diagnostic: statistic={format_result_number(chi.get('statistic'))}, df={format_result_number(chi.get('df'))}, {probability_text(chi.get('p_value'))}, inference_valid={chi.get('inference_valid')}.")
        p_value = None
        if selected == "fisher_exact":
            p_value = (statistics.get("fisher_exact") or {}).get("p_value")
            parts.append(f"Fisher exact {probability_text(p_value)}.")
        elif selected == "monte_carlo_chi_square":
            p_value = (statistics.get("monte_carlo") or {}).get("p_value")
            parts.append(f"Fixed-margin Monte Carlo {probability_text(p_value)}.")
        elif selected == "chi_square" and chi.get("inference_valid"):
            p_value = chi.get("p_value")
        if "odds_ratio" in statistics:
            parts.append(estimate_effect_text("Unconditional odds ratio", statistics.get("odds_ratio"), statistics.get("odds_ratio_ci")) + ".")
        parts.append(estimate_effect_text("Cramer's V (nonnegative association magnitude; no directional sign)", statistics.get("cramers_v"), statistics.get("cramers_v_ci")) + ".")
        parts.append(alpha_decision_text(p_value, alpha) + ".")
        parts.append("Statistical association is not practical importance or causation; sparse/invalid or missing inference is missing evidence, not evidence of independence.")
        return " ".join(parts)
    return f"{analysis_id}: Missing output: no deterministic interpretation is implemented for kind={kind}; no alpha, practical, or causal conclusion is available."


def render_interpretation_markdown(analyses: Sequence[dict[str, Any]]) -> str:
    lines = ["# Deterministic result interpretation", "",
             "Every paragraph below is generated only from its structured analysis result. Statistical significance, practical meaning, missing evidence, and causality are distinct.", ""]
    if not analyses:
        lines += ["Missing output: no enabled analysis result is available. No scientific claim can be drawn.", ""]
    for analysis in analyses:
        lines += [f"## {analysis.get('id', 'analysis')}", "",
                  analysis.get("interpretation") or
                  "Missing output: this analysis has no interpretation because its structured result is unavailable; missing output is not evidence of no effect.", ""]
    return "\n".join(lines)


class AnalysisRunner:
    def __init__(self, tables: dict[str, TypedTable], table_specs: dict[str, dict[str, Any]],
                 settings: dict[str, Any], output_dir: Path, scipy_module: Any):
        self.tables = tables
        self.table_specs = table_specs
        self.settings = settings
        self.output_dir = output_dir
        self.scipy = scipy_module
        self.figures: list[str] = []
        self.tables_written: list[str] = []
        self._plot = None
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt
        self._plot = plt

    def field_config(self, table_name: str, field: str) -> dict[str, Any]:
        return (self.table_specs[table_name].get("fields") or {}).get(field, {})

    def unit(self, table_name: str, field: str) -> str | None:
        spec = self.table_specs[table_name]
        config = self.field_config(table_name, field)
        value = config.get("unit") or (spec.get("units") or {}).get(field)
        return str(value) if value not in {None, ""} else None

    def require_fields(self, table: TypedTable, fields: Sequence[str]) -> None:
        for field in fields:
            if not field or field not in table.columns:
                raise AnalysisError(f"Field {field!r} does not exist in source columns for table {table.name}")
            if field not in (self.table_specs[table.name].get("fields") or {}):
                raise AnalysisError(f"Field {field!r} must have an explicit kind/unit declaration in the table plan")

    def require_numeric(self, table: TypedTable, fields: Sequence[str]) -> None:
        for field in fields:
            config = self.field_config(table.name, field)
            if config.get("kind") != "number":
                raise AnalysisError(f"Field {field!r} must be declared kind=number for this analysis")

    def base_result(self, analysis: dict[str, Any], table: TypedTable) -> dict[str, Any]:
        return {
            "id": analysis["id"], "kind": analysis["kind"], "title": analysis.get("title"),
            "question": analysis.get("question"), "table": table.name, "status": "success",
            "alpha": self.settings["alpha"], "confidence_level": self.settings["confidence_level"],
            "source": table.audit["source"], "source_raw_n": table.audit["raw_n"],
            "row_table": table.audit.get("row_table"), "row_table_sha256": table.audit.get("row_table_sha256"),
            "row_tables": {table.name: table.audit.get("row_table")},
            "complete_case_policy": "Per-analysis complete cases only; no imputation; no population inference",
            "duplicates": {k: table.audit[k] for k in (
                "exact_duplicate_groups", "exact_duplicate_rows_beyond_first", "exact_duplicates_excluded",
                "same_key_conflicting_groups", "same_key_conflicting_rows", "duplicate_policy")},
            "outlier_policy": "IQR 1.5 and robust MAD flags only; never silently excluded",
        }

    def new_figure_path(self, analysis_id: str, name: str) -> tuple[Path, str]:
        relative = Path("figures") / f"{slug(analysis_id)}-{slug(name)}.png"
        path = self.output_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        self.figures.append(relative.as_posix())
        return path, relative.as_posix()

    def save_figure(self, figure: Any, path: Path) -> None:
        figure.tight_layout()
        figure.savefig(path, dpi=140, metadata={"Software": "research-statistical-analysis deterministic Agg renderer"})
        self._plot.close(figure)
        if not path.is_file() or path.stat().st_size < 100:
            raise AnalysisError(f"Figure was not rendered correctly: {path.name}")

    def plot_descriptive(self, result: dict[str, Any], table: TypedTable, fields: Sequence[str]) -> None:
        plt = self._plot
        for field in fields:
            config = self.field_config(table.name, field)
            values = [row.get(field) for row in table.clean_rows if row.get(field) is not None]
            unit = self.unit(table.name, field)
            label = f"{field}" + (f" ({unit})" if unit else " (unit unknown)" if config.get("kind") == "number" else "")
            if config.get("kind") == "number":
                array = np.asarray(values, dtype=float)
                if not len(array):
                    continue
                figure, axes = plt.subplots(1, 2, figsize=(9, 4))
                axes[0].hist(array, bins="auto", color="#4477AA", edgecolor="white")
                axes[0].set_xlabel(label)
                axes[0].set_ylabel("Observed count")
                axes[0].set_title(f"Histogram: {field}")
                axes[1].boxplot(array, tick_labels=[field])  # Default orientation is vertical across supported Matplotlib versions.
                axes[1].set_ylabel(label)
                axes[1].set_title("Boxplot (outliers flagged, retained)")
                path, relative = self.new_figure_path(result["id"], field)
                self.save_figure(figure, path)
                result["figures"].append(relative)
            elif config.get("kind") in {"categorical", "date"}:
                counts = Counter(category_label(v) for v in values)
                if not counts:
                    continue
                items = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:30]
                figure, axis = plt.subplots(figsize=(max(7, len(items) * 0.45), 4.5))
                axis.bar([x[0] for x in items], [x[1] for x in items], color="#66CCEE")
                axis.set_ylabel("Observed count")
                axis.set_title(f"{field}: categorical counts" + (" (top 30; no imputation)" if len(counts) > 30 else ""))
                axis.tick_params(axis="x", rotation=45)
                path, relative = self.new_figure_path(result["id"], field)
                self.save_figure(figure, path)
                result["figures"].append(relative)

    def plot_groups(self, result: dict[str, Any], group_names: Sequence[str], groups: Sequence[Sequence[float]],
                    outcome: str, unit: str | None) -> None:
        plt = self._plot
        nonempty = [(name, np.asarray(values, dtype=float)) for name, values in zip(group_names, groups) if len(values)]
        if not nonempty:
            return
        figure, axis = plt.subplots(figsize=(max(7, 1.5 * len(nonempty)), 5))
        axis.boxplot([v for _, v in nonempty], tick_labels=[name for name, _ in nonempty])
        rng = np.random.default_rng(stable_seed(int(self.settings["random_seed"]), result["id"] + ":jitter"))
        for index, (_, values) in enumerate(nonempty, start=1):
            jitter = rng.uniform(-0.07, 0.07, size=len(values))
            axis.scatter(np.full(len(values), index) + jitter, values, s=18, alpha=0.65, color="#EE6677")
        axis.set_xlabel("Group")
        axis.set_ylabel(outcome + (f" ({unit})" if unit else " (unit unknown)"))
        axis.set_title("Observed values by group; boxplot and deterministic jitter")
        path, relative = self.new_figure_path(result["id"], "groups")
        self.save_figure(figure, path)
        result["figures"].append(relative)

    def plot_paired(self, result: dict[str, Any], group_names: Sequence[str],
                    groups: Sequence[Sequence[float]], outcome: str, unit: str | None) -> None:
        """Visualize each aligned pair; a naive independent-group boxplot is insufficient."""
        plt = self._plot
        first, second = np.asarray(groups[0], dtype=float), np.asarray(groups[1], dtype=float)
        if len(first) != len(second) or not len(first):
            return
        figure, axis = plt.subplots(figsize=(7, 5))
        for index, (before, after) in enumerate(zip(first, second)):
            axis.plot([0, 1], [before, after], color="#666666", alpha=0.55, linewidth=1)
            axis.scatter([0, 1], [before, after], s=24, color="#4477AA", alpha=0.85)
        axis.set_xlim(-0.35, 1.35)
        axis.set_xticks([0, 1], list(group_names))
        axis.set_ylabel(outcome + (f" ({unit})" if unit else " (unit unknown)"))
        axis.set_title(f"Aligned pairs (n={len(first)}); each line is one pair")
        path, relative = self.new_figure_path(result["id"], "aligned-pairs")
        self.save_figure(figure, path)
        result["figures"].append(relative)

    def plot_correlation(self, result: dict[str, Any], x: Sequence[float], y: Sequence[float],
                         x_name: str, y_name: str, x_unit: str | None, y_unit: str | None) -> None:
        plt = self._plot
        figure, axis = plt.subplots(figsize=(7, 5))
        axis.scatter(x, y, s=28, alpha=0.75, color="#228833")
        statistics = result["statistics"]
        fit = statistics.get("linear_descriptive_fit")
        if fit:
            x_array = np.asarray(x, dtype=float)
            grid = np.linspace(float(np.min(x_array)), float(np.max(x_array)), 100)
            axis.plot(grid, fit["intercept"] + fit["slope"] * grid, color="#AA3377", label="Descriptive OLS line")
            axis.legend()
        axis.set_xlabel(x_name + (f" ({x_unit})" if x_unit else " (unit unknown)"))
        axis.set_ylabel(y_name + (f" ({y_unit})" if y_unit else " (unit unknown)"))
        axis.set_title(f"Observed paired values; {statistics['coefficient_name']} analysis")
        path, relative = self.new_figure_path(result["id"], "scatter")
        self.save_figure(figure, path)
        result["figures"].append(relative)

    def plot_regression(self, result: dict[str, Any], outcome: str, unit: str | None) -> None:
        plt = self._plot
        statistics = result["statistics"]
        fitted = np.asarray(statistics["fitted"], dtype=float)
        residuals = np.asarray(statistics["residuals"], dtype=float)
        cooks = np.asarray(statistics["influence"]["cooks_distance_for_plot"], dtype=float)
        figure, axes = plt.subplots(1, 2, figsize=(10, 4.5))
        axes[0].scatter(fitted, residuals, s=25, color="#4477AA")
        axes[0].axhline(0, color="black", linewidth=1)
        axes[0].set_xlabel("Fitted value" + (f" ({unit})" if unit else " (unit unknown)"))
        axes[0].set_ylabel("Observed residual" + (f" ({unit})" if unit else " (unit unknown)"))
        axes[0].set_title(f"Residuals vs fitted: {outcome}")
        if statistics["influence"].get("plot_placeholder"):
            axes[1].text(0.5, 0.5, "Cook's distance unavailable\n(perfect fit; MSE = 0)",
                         ha="center", va="center", transform=axes[1].transAxes)
            axes[1].set_ylim(0, 1)
        else:
            axes[1].stem(np.arange(len(cooks)), cooks, basefmt=" ")
            axes[1].axhline(statistics["influence"]["threshold"], color="#EE6677", linestyle="--", label="4/n flag")
            axes[1].legend()
        axes[1].set_xlabel("Complete-case observation index (zero based)")
        axes[1].set_ylabel("Cook's distance")
        axes[1].set_title("Influence diagnostic (flags only; null when undefined)")
        path, relative = self.new_figure_path(result["id"], "residual-diagnostics")
        self.save_figure(figure, path)
        result["figures"].append(relative)

    def plot_contingency(self, result: dict[str, Any], observed: list[list[int]], rows: list[str], columns: list[str]) -> None:
        plt = self._plot
        counts = np.asarray(observed)
        x = np.arange(len(rows))
        width = 0.8 / len(columns)
        figure, axis = plt.subplots(figsize=(max(7, len(rows) * 1.3), 5))
        for j, column in enumerate(columns):
            axis.bar(x - 0.4 + width * (j + 0.5), counts[:, j], width=width, label=column)
        axis.set_xticks(x, rows)
        axis.set_xlabel("Row category")
        axis.set_ylabel("Observed count")
        axis.set_title("Observed contingency counts (complete cases)")
        axis.legend(title="Column category")
        path, relative = self.new_figure_path(result["id"], "observed-counts")
        self.save_figure(figure, path)
        result["figures"].append(relative)

    def run_descriptive(self, analysis: dict[str, Any]) -> dict[str, Any]:
        table = self.tables[analysis["table"]]
        fields = analysis.get("fields") or []
        if not isinstance(fields, list) or not fields:
            raise AnalysisError("Descriptive analysis requires an explicit nonempty fields list")
        self.require_fields(table, fields)
        result = self.base_result(analysis, table)
        result.update({"raw_n": table.audit["raw_n"], "eligible_n": table.audit["eligible_n"],
                       "analytic_n": table.audit["eligible_n"], "missing_n": None,
                       "count_note": "Top-level descriptive analytic_n is eligible rows; per-field analytic_n/missing_n are field-specific complete cases",
                       "figures": [], "fields": {}, "units": {}})
        for field in fields:
            config = self.field_config(table.name, field)
            unit = self.unit(table.name, field)
            result["units"][field] = unit
            values = [row.get(field) for row in table.clean_rows]
            nonmissing = [v for v in values if v is not None]
            common = {
                "kind": config.get("kind"), "unit": unit, "unit_status": "known" if unit else "unknown" if config.get("kind") == "number" else "not_applicable",
                "raw_n": table.audit["raw_n"], "eligible_n": table.audit["eligible_n"],
                "analytic_n": len(nonmissing), "missing_n": len(values) - len(nonmissing),
                "unique_n": len({canonical(v) for v in nonmissing}),
                "exact_duplicate_rows_beyond_first": table.audit["exact_duplicate_rows_beyond_first"],
                "exact_duplicates_excluded": table.audit["exact_duplicates_excluded"],
                "conversion_error_n": table.audit["conversion_errors"].get(field, 0),
            }
            if config.get("kind") == "number":
                summary = dict(common)
                summary.update(numeric_summary(nonmissing, self.settings["confidence_level"]))
            else:
                summary = dict(common)
                summary.update(categorical_summary(nonmissing))
            result["fields"][field] = summary
        self.plot_descriptive(result, table, fields)
        return result

    def run_group_comparison(self, analysis: dict[str, Any]) -> dict[str, Any]:
        table = self.tables[analysis["table"]]
        outcome, group_field = analysis.get("outcome"), analysis.get("group")
        design = analysis.get("design", "independent")
        pair_field = analysis.get("pair_id")
        required = [outcome, group_field] + ([pair_field] if design == "paired" else [])
        if design not in {"independent", "paired"}:
            raise AnalysisError("design must be independent or paired")
        if design == "paired" and not pair_field:
            raise AnalysisError("Paired design requires pair_id")
        self.require_fields(table, required)
        self.require_numeric(table, [outcome])
        requested_test = analysis.get("test", "auto")
        if requested_test not in GROUP_TESTS - {"chi_square", "fisher_exact"}:
            raise AnalysisError(f"Unsupported group comparison test {requested_test}")
        alternative = analysis.get("alternative", "two-sided")
        if alternative not in {"two-sided", "less", "greater"}:
            raise AnalysisError("alternative must be two-sided, less, or greater")
        result = self.base_result(analysis, table)
        result.update({"design": design, "outcome": outcome, "group_field": group_field,
                       "units": {outcome: self.unit(table.name, outcome)}, "figures": []})
        if design == "paired":
            relevant = [row for row in table.clean_rows if row.get(group_field) is not None]
            if any(row.get(pair_field) is None for row in relevant):
                raise AnalysisError("Paired alignment failed: a grouped row has missing pair_id; incomplete pairs are not dropped")
            if any(row.get(outcome) is None for row in relevant):
                raise AnalysisError("Paired alignment failed: an aligned pair has missing/non-numeric outcome; incomplete pairs are not dropped")
        rows = table.index_rows(required)
        group_names = sorted({category_label(row[group_field]) for row in rows})
        requested_order = analysis.get("group_order")
        if requested_order is not None:
            group_names = [str(v) for v in requested_order]
        if len(group_names) < 2:
            raise AnalysisError("Group comparison requires at least two observed groups")
        observed_names = {category_label(row[group_field]) for row in rows}
        if set(group_names) != observed_names or len(set(group_names)) != len(group_names):
            raise AnalysisError("group_order must contain every observed group exactly once; no silent group filtering or repeated names")
        if design == "paired" and len(group_names) != 2:
            raise AnalysisError("Paired comparison requires exactly two groups")
        if design != "paired" and requested_test in {"paired_t", "wilcoxon"}:
            raise AnalysisError(f"{requested_test} requires design=paired")
        if design == "paired" and requested_test not in {"auto", "paired_t", "wilcoxon"}:
            raise AnalysisError("Paired design permits auto, paired_t, or wilcoxon")
        groups: list[list[float]] = [[float(row[outcome]) for row in rows if category_label(row[group_field]) == name]
                                     for name in group_names]
        result["group_order"] = group_names
        result["group_descriptives"] = [{"group": name, **numeric_summary(values, self.settings["confidence_level"])}
                                         for name, values in zip(group_names, groups)]
        result["raw_n"] = table.audit["raw_n"]
        result["eligible_n"] = table.audit["eligible_n"]
        result["analytic_n"] = len(rows)
        result["missing_n"] = table.audit["eligible_n"] - len(rows)
        result["groups_with_insufficient_n"] = [name for name, values in zip(group_names, groups) if len(values) < 2]
        outcome_config = self.field_config(table.name, outcome)
        selected = requested_test
        label = analysis["id"]
        if design == "paired":
            ordered_pairs, first, second = align_paired_rows(relevant, group_names, group_field, pair_field, outcome)
            differences = np.asarray(first) - np.asarray(second)
            diagnostics = group_diagnostics([differences], outcome_config, self.scipy)
            diagnostics["paired_diagnostic_variable"] = "Aligned first_group - second_group differences, not separate original groups"
            if selected == "auto":
                selected, diagnostics = auto_group_test([differences], design, outcome_config, self.settings["alpha"], self.scipy)
                diagnostics["paired_diagnostic_variable"] = "Aligned first_group - second_group differences, not separate original groups"
        else:
            diagnostics = group_diagnostics(groups, outcome_config, self.scipy)
            if selected == "auto":
                selected, diagnostics = auto_group_test(groups, design, outcome_config, self.settings["alpha"], self.scipy)
        diagnostics["selection_rule"] = "Explicitly requested test; auto diagnostic rule not invoked" if requested_test != "auto" else diagnostics["selection_rule"]
        result["diagnostics"] = diagnostics
        if design == "paired":
            statistics = paired_numeric(first, second, self.settings, selected, alternative, label)
            result["analytic_n"] = len(ordered_pairs)
            result["aligned_pair_ids_sha256"] = sha256_bytes(canonical(ordered_pairs).encode("utf-8"))
            groups = [first, second]
        elif len(group_names) == 2:
            if selected in {"anova", "welch_anova", "kruskal"}:
                raise AnalysisError(f"{selected} requires at least three groups")
            if selected in {"welch_t", "auto"}:
                statistics = welch_two_sample(groups[0], groups[1], self.settings, alternative)
            elif selected == "student_t":
                statistics = student_two_sample(groups[0], groups[1], self.settings, alternative)
            elif selected == "mann_whitney":
                statistics = mann_whitney(groups[0], groups[1], self.settings, alternative, label)
            else:
                raise AnalysisError(f"Unsupported two-group test {selected}")
        else:
            if selected in {"welch_t", "student_t", "mann_whitney"}:
                raise AnalysisError(f"{selected} is implemented for exactly two groups; use posthoc=holm for pairwise analyses")
            if selected == "anova":
                statistics = anova_standard(groups)
                statistics.update(anova_effect_cis(groups, self.settings, label))
            elif selected == "welch_anova":
                statistics = anova_welch(groups)
                statistics.update(anova_effect_cis(groups, self.settings, label + ":welch"))
            elif selected == "kruskal":
                statistics = kruskal_wallis(groups, self.settings, label, bool(analysis.get("bootstrap", True)))
            else:
                raise AnalysisError(f"Unsupported multi-group test {selected}")
        result["selected_test"] = selected
        result["statistics"] = statistics
        posthoc = analysis.get("posthoc")
        if posthoc not in {None, "holm"}:
            raise AnalysisError("posthoc must be null or holm")
        if posthoc == "holm" and design == "independent" and len(group_names) >= 3:
            comparisons = []
            p_values = []
            method = "mann_whitney" if selected == "kruskal" else "welch_t"
            for i in range(len(group_names)):
                for j in range(i + 1, len(group_names)):
                    pair_label = f"{label}:posthoc:{i}:{j}"
                    if method == "mann_whitney":
                        pairwise = mann_whitney(groups[i], groups[j], self.settings, "two-sided", pair_label,
                                                1.0 - self.settings["alpha"] / (len(group_names) * (len(group_names)-1) / 2))
                        estimate, ci = pairwise["hodges_lehmann"], pairwise["hodges_lehmann_ci"]
                        estimate_name = "Hodges-Lehmann first minus second"
                        effect_name, effect, effect_ci = "Rank-biserial first minus second", pairwise["rank_biserial"], pairwise["rank_biserial_ci"]
                    else:
                        pairwise = welch_two_sample(groups[i], groups[j], self.settings, "two-sided",
                                                    1.0 - self.settings["alpha"] / (len(group_names) * (len(group_names)-1) / 2))
                        estimate, ci = pairwise["mean_difference"], pairwise["ci"]
                        estimate_name = "Mean difference first minus second"
                        effect_name, effect, effect_ci = "Hedges g first minus second", pairwise["hedges_g"].get("value"), pairwise["hedges_g"].get("ci")
                    comparisons.append({"first_group": group_names[i], "second_group": group_names[j], "test": method,
                                        "estimate_name": estimate_name, "estimate": estimate,
                                        "effect_name": effect_name, "effect": effect, "effect_ci": effect_ci,
                                        "familywise_bonferroni_ci": ci, "unadjusted_p": pairwise["p_value"]})
                    p_values.append(pairwise["p_value"])
            adjusted = holm_adjust(p_values)
            for comparison, p_adjusted in zip(comparisons, adjusted):
                comparison["holm_adjusted_p"] = p_adjusted
            result["posthoc"] = {"method": "All pairwise " + method + "; Holm adjusted two-sided p; familywise Bonferroni CIs",
                                 "comparisons_n": len(comparisons), "comparisons": comparisons}
        elif posthoc == "holm":
            result["posthoc"] = {"status": "not_applicable", "reason": "Posthoc Holm is only for independent comparisons with 3+ groups"}
        if design == "paired":
            self.plot_paired(result, group_names, groups, outcome, self.unit(table.name, outcome))
        else:
            self.plot_groups(result, group_names, groups, outcome, self.unit(table.name, outcome))
        return result

    def run_correlation(self, analysis: dict[str, Any]) -> dict[str, Any]:
        table = self.tables[analysis["table"]]
        y_field = analysis.get("outcome")
        predictors = analysis.get("predictors") or []
        x_field = analysis.get("x") or (predictors[0] if predictors else None)
        self.require_fields(table, [x_field, y_field])
        self.require_numeric(table, [x_field, y_field])
        rows = table.index_rows([x_field, y_field])
        x = np.asarray([row[x_field] for row in rows], dtype=float)
        y = np.asarray([row[y_field] for row in rows], dtype=float)
        method = analysis.get("test", "auto")
        if method not in {"auto", "pearson", "spearman"}:
            raise AnalysisError("Correlation test must be auto, pearson, or spearman")
        alternative = analysis.get("alternative", "two-sided")
        if alternative not in {"two-sided", "less", "greater"}:
            raise AnalysisError("alternative must be two-sided, less, or greater")
        if len(x) < 3:
            raise AnalysisError("Correlation requires at least three complete pairs")
        normality_x = normality_diagnostic(x, self.scipy)
        normality_y = normality_diagnostic(y, self.scipy)
        summary_x, summary_y = numeric_summary(x), numeric_summary(y)
        pearson = float(np.corrcoef(x, y)[0, 1]) if np.std(x) > 0 and np.std(y) > 0 else None
        spearman = None
        if pearson is not None:
            xr, _ = average_ranks(x)
            yr, _ = average_ranks(y)
            spearman = float(np.corrcoef(xr, yr)[0, 1]) if np.std(xr) and np.std(yr) else None
        slope, intercept, residuals = regression_fit(x, y)
        n = len(x)
        centered_x = x - np.mean(x)
        leverage = 1.0 / n + centered_x**2 / np.sum(centered_x**2)
        mse = float(np.sum(residuals**2) / (n - 2))
        cooks = residuals**2 / (2 * mse) * leverage / (1 - leverage)**2 if mse > 0 else np.full(n, np.inf)
        diagnostics = {
            "x_normality": normality_x, "y_normality": normality_y,
            "x_iqr_outliers_n": summary_x["outliers"]["iqr_1_5_n"],
            "y_iqr_outliers_n": summary_y["outliers"]["iqr_1_5_n"],
            "pearson_r_for_decision_only": pearson, "spearman_rho_for_decision_only": spearman,
            "absolute_pearson_spearman_difference": abs(pearson - spearman) if pearson is not None and spearman is not None else None,
            "max_cooks_distance_simple_OLS": float(np.max(cooks)),
            "influential_outlier_rule": bool(np.any(cooks > 4.0 / n)),
        }
        if method == "auto":
            continuous = all(self.field_config(table.name, f).get("scale", "continuous") == "continuous" for f in [x_field, y_field])
            normal_enough = all(d.get("p_value") is not None and d["p_value"] >= 0.01 for d in [normality_x, normality_y])
            linear_consistent = pearson is not None and spearman is not None and abs(pearson - spearman) <= 0.20
            no_iqr = diagnostics["x_iqr_outliers_n"] == 0 and diagnostics["y_iqr_outliers_n"] == 0
            use_pearson = continuous and n >= 30 and normal_enough and linear_consistent and no_iqr and not diagnostics["influential_outlier_rule"]
            selected = "pearson" if use_pearson else "spearman"
            diagnostics["exact_decision_tree"] = "Pearson only if both fields continuous AND n>=30 AND both normality p>=0.01 AND |Pearson-Spearman|<=0.20 AND zero IQR outliers in both AND no simple-OLS Cook's D>4/n; otherwise Spearman. Candidate test p-values are never used."
        else:
            selected = method
            diagnostics["exact_decision_tree"] = "Not used: method explicitly planned"
        diagnostics["selected_test"] = selected
        result = self.base_result(analysis, table)
        result.update({"outcome": y_field, "predictor": x_field, "raw_n": table.audit["raw_n"],
                       "eligible_n": table.audit["eligible_n"], "analytic_n": n,
                       "missing_n": table.audit["eligible_n"] - n, "diagnostics": diagnostics,
                       "selected_test": selected,
                       "units": {x_field: self.unit(table.name, x_field), y_field: self.unit(table.name, y_field)},
                       "figures": []})
        result["statistics"] = correlation_result(x, y, self.settings, selected, alternative, analysis["id"],
                                                   bool(analysis.get("use_permutation")))
        self.plot_correlation(result, x, y, x_field, y_field, self.unit(table.name, x_field), self.unit(table.name, y_field))
        return result

    def run_contingency(self, analysis: dict[str, Any]) -> dict[str, Any]:
        table = self.tables[analysis["table"]]
        row_field, column_field = analysis.get("outcome"), analysis.get("group")
        self.require_fields(table, [row_field, column_field])
        rows = table.index_rows([row_field, column_field])
        row_names = sorted({category_label(row[row_field]) for row in rows})
        column_names = sorted({category_label(row[column_field]) for row in rows})
        observed = [[sum(1 for row in rows if category_label(row[row_field]) == r and category_label(row[column_field]) == c)
                     for c in column_names] for r in row_names]
        result = self.base_result(analysis, table)
        result.update({"outcome_row_field": row_field, "group_column_field": column_field,
                       "raw_n": table.audit["raw_n"], "eligible_n": table.audit["eligible_n"],
                       "analytic_n": len(rows), "missing_n": table.audit["eligible_n"] - len(rows),
                       "row_categories": row_names, "column_categories": column_names, "figures": []})
        statistics = contingency_result(observed, self.settings, analysis.get("test", "auto"),
                                        analysis.get("alternative", "two-sided"), bool(analysis.get("monte_carlo")),
                                        analysis["id"])
        result["statistics"] = statistics
        result["selected_test"] = statistics.get("selected_test")
        if statistics.get("status") == "partial":
            result["status"] = "partial"
            result["error"] = statistics.get("warning")
        self.plot_contingency(result, observed, row_names, column_names)
        return result

    def run_regression(self, analysis: dict[str, Any]) -> dict[str, Any]:
        table = self.tables[analysis["table"]]
        outcome = analysis.get("outcome")
        predictors = analysis.get("predictors") or []
        if not predictors:
            raise AnalysisError("Regression requires explicit numeric predictors")
        self.require_fields(table, [outcome] + list(predictors))
        self.require_numeric(table, [outcome] + list(predictors))
        rows = table.index_rows([outcome] + list(predictors))
        y = [row[outcome] for row in rows]
        x = [[row[p] for row in rows] for p in predictors]
        se_type = str(analysis.get("se_type", "conventional"))
        robust_planned = bool(analysis.get("heteroscedasticity") or analysis.get("influence_robust"))
        if robust_planned and "se_type" not in analysis:
            se_type = "HC3"
        elif robust_planned and se_type.lower() != "hc3":
            raise AnalysisError("Heteroscedasticity/influence was explicitly planned; set se_type=HC3 rather than conventional")
        result = self.base_result(analysis, table)
        result.update({"outcome": outcome, "predictors": predictors, "raw_n": table.audit["raw_n"],
                       "eligible_n": table.audit["eligible_n"], "analytic_n": len(rows),
                       "missing_n": table.audit["eligible_n"] - len(rows),
                       "units": {field: self.unit(table.name, field) for field in [outcome] + list(predictors)}, "figures": []})
        result["statistics"] = ols_regression(y, x, predictors, self.settings, se_type, self.scipy)
        self.plot_regression(result, outcome, self.unit(table.name, outcome))
        return result

    def export_analysis_table(self, result: dict[str, Any]) -> None:
        relative = Path("tables") / f"{slug(result['id'])}-statistics.csv"
        path = self.output_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["analysis_id", "status", "path", "value_json"])
            for scalar_path, value in flatten_scalars(result.get("statistics", result.get("fields", {}))):
                writer.writerow([result["id"], result["status"], scalar_path, canonical(value)])
        result["table_files"] = [relative.as_posix()]
        self.tables_written.append(relative.as_posix())
        if result["kind"] == "contingency":
            for name in ("observed", "expected"):
                matrix = result["statistics"].get(name)
                if matrix is None:
                    continue
                matrix_relative = Path("tables") / f"{slug(result['id'])}-{name}.csv"
                matrix_path = self.output_dir / matrix_relative
                with matrix_path.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(["row_category"] + result["column_categories"])
                    for category, row in zip(result["row_categories"], matrix):
                        writer.writerow([category] + list(row))
                result["table_files"].append(matrix_relative.as_posix())
                self.tables_written.append(matrix_relative.as_posix())

    def run(self, analysis: dict[str, Any]) -> dict[str, Any]:
        try:
            if analysis["kind"] == "descriptive":
                result = self.run_descriptive(analysis)
            elif analysis["kind"] == "group_comparison":
                result = self.run_group_comparison(analysis)
            elif analysis["kind"] == "correlation":
                result = self.run_correlation(analysis)
            elif analysis["kind"] == "regression":
                result = self.run_regression(analysis)
            elif analysis["kind"] == "contingency":
                result = self.run_contingency(analysis)
            else:
                raise AnalysisError(f"Unknown analysis kind {analysis['kind']}")
        except (AnalysisError, SourceError, ValueError, TypeError, ArithmeticError) as exc:
            table = self.tables.get(analysis.get("table"))
            result = {
                "id": analysis.get("id"), "kind": analysis.get("kind"), "table": analysis.get("table"),
                "status": "error", "error": str(exc),
                "action": "Revise the explicit plan/source fields or supply sufficient nonmissing observations; no fallback test was chosen to obscure this failure",
                "raw_n": table.audit["raw_n"] if table else None,
                "figures": [], "table_files": [],
            }
            if table:
                try:
                    self.export_analysis_table(result)
                except OSError:
                    pass
        else:
            self.export_analysis_table(result)
        result["interpretation"] = interpret_analysis(result)
        return result


# ---------------------------------------------------------------------------
# Output contracts, quality reporting, reconciliation, and the two-pass CLI.
# ---------------------------------------------------------------------------

COMMON_CONTRACT_FIELDS = [
    "case_id", "status", "results", "statistics", "analysis_results", "quality_report",
    "interpretation", "figures", "code", "run_log", "change_records", "sources", "uncertainty",
]


def contract_shape(contract: dict[str, Any] | None) -> tuple[dict[str, Any], set[str], bool]:
    if not contract:
        return {name: {} for name in COMMON_CONTRACT_FIELDS}, set(COMMON_CONTRACT_FIELDS), True
    if isinstance(contract.get("properties"), dict):
        properties = dict(contract["properties"])
        required = set(contract.get("required") or [])
        return properties, required, False
    # A direct mapping preserves every declared top-level key and treats each as required.
    return dict(contract), set(contract), False


def result_value_for_field(name: str, descriptor: Any, context: dict[str, Any]) -> Any:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    schema = descriptor if isinstance(descriptor, dict) and "type" in descriptor else {}
    expected_type = schema.get("type")
    if isinstance(expected_type, list):
        expected_type = next((t for t in expected_type if t != "null"), expected_type[0] if expected_type else None)
    if not expected_type and isinstance(descriptor, list):
        expected_type = "array"
    elif not expected_type and isinstance(descriptor, dict) and "type" not in descriptor:
        expected_type = "object"
    analyses = context["payload"]["analyses"]
    if normalized in {"results", "analysisresults"}:
        return {"analyses": analyses} if expected_type == "object" else analyses
    if normalized in {"statistics", "statisticalresults"}:
        return analyses if expected_type == "array" else context["payload"]
    if normalized in {"qualityreport", "qualityreportpath"}:
        return "quality-report.md"
    if normalized in {"interpretation", "interpretationpath", "report", "reportpath", "resultsreport", "resultsreportpath"}:
        if normalized.endswith("path") or expected_type == "string" or isinstance(descriptor, str):
            return "interpretation.md"
        interpretations = [str(a.get("interpretation") or "Missing output: no interpretation is available")
                           for a in analyses]
        joined = "\n\n".join(interpretations)
        if expected_type == "array":
            return interpretations or (["Missing output: no analysis interpretations are available"] if analyses == [] else [])
        return {"path": "interpretation.md", "joined": joined,
                "analyses": [{"id": a.get("id"), "interpretation": a.get("interpretation")} for a in analyses]}
    if normalized in {"figures", "figurepaths", "figurelist", "visualizations", "visualizationpaths"}:
        return "\n".join(context["figures"]) if expected_type == "string" else context["figures"]
    if normalized in {"code", "codepath", "script", "scriptpath"}:
        return "scripts/run.py"
    if normalized in {"runlog", "runlogpath"}:
        return "run-log.json"
    if normalized in {"logs", "log", "logpath", "logfile"}:
        if expected_type == "array":
            return ["run-log.json"]
        if expected_type == "object":
            return {"run_log": "run-log.json"}
        return "run-log.json"
    if normalized in {"changerecords", "changes", "changelog"}:
        return "changes.jsonl" if expected_type == "string" or isinstance(descriptor, str) else context["change_records"]
    if normalized in {"changerecordspath", "changespath", "changelogpath"}:
        return "changes.jsonl"
    if normalized in {"sources", "sourceinventory", "sourceinventories"}:
        return "source-inventory.json" if expected_type == "string" or isinstance(descriptor, str) else context["sources"]
    if normalized in {"sourceinventorypath"}:
        return "source-inventory.json"
    if normalized in {"uncertainty", "uncertainties", "limitations"}:
        return "\n".join(context["uncertainty"]) if expected_type == "string" else context["uncertainty"]
    if normalized == "caseid":
        return context["case_id"]
    if normalized == "status":
        return context["status"]
    return FLAG_VISIBLE


def materialize_contract(contract: dict[str, Any] | None, context: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    properties, required, is_default = contract_shape(contract)
    result = {}
    issues = []
    for name, descriptor in properties.items():
        result[name] = result_value_for_field(name, descriptor, context)
        if result[name] == FLAG_VISIBLE:
            issues.append({
                "severity": "partial" if name in required or is_default else "warning", "code": "unknown_contract_field",
                "field": name, "message": f"Required contract field {name!r} has no safe semantic mapping; left flag_visible"
                if name in required else f"Optional unknown field {name!r} left flag_visible",
                "action": "Map this field explicitly in the output contract or remove it before completion",
            })
    missing_required = sorted(required - set(properties))
    for name in missing_required:
        result[name] = FLAG_VISIBLE
        issues.append({"severity": "partial", "code": "required_field_not_in_properties", "field": name,
                       "message": f"JSON Schema required field {name!r} was not declared in properties",
                       "action": "Declare and populate the required field"})
    # case_id/status are always retained even if a minimal contract omitted them.
    result.setdefault("case_id", context["case_id"])
    result.setdefault("status", context["status"])
    return result, issues


def render_quality_markdown(payload: dict[str, Any], quality: dict[str, Any], figures: Sequence[str]) -> str:
    """Render exclusively from the structured analysis payload and quality object."""
    lines = [
        "# Statistical analysis quality report", "",
        f"- Case: `{payload.get('case_id')}`",
        f"- Analysis status: **{payload.get('status')}**",
        f"- Enabled analyses represented: {len(payload.get('analyses', []))}",
        "- Inference scope: observed complete cases only; no imputation and no population causal claim.",
        "- Percentiles: NumPy linear; exact duplicate exclusion requires both opt-ins.",
        "- Deterministic prose: [interpretation.md](interpretation.md); it distinguishes missing evidence, significance, practical meaning, and causality.",
        "", "## Analyses", "",
    ]
    if not payload.get("analyses"):
        lines += ["No enabled analysis has produced a result. See actionable issues below.", ""]
    for analysis in payload.get("analyses", []):
        lines += [f"### {analysis.get('id')} — {analysis.get('kind')}", "",
                  f"- Status: **{analysis.get('status')}**",
                  f"- Table/source: `{analysis.get('table')}`; source SHA-256: `{analysis.get('source', {}).get('sha256', analysis.get('source', {}).get('source_sha256', 'see source audit'))}`",
                  f"- Complete cases: {analysis.get('analytic_n', 'not available')}; missing/excluded from eligible rows: {analysis.get('missing_n', 'not available')}", ""]
        if analysis.get("error"):
            lines += [f"> Actionable error: {analysis['error']}", ""]
        machine = analysis.get("statistics", analysis.get("fields", {}))
        lines += ["| Structured result path | Value |", "|---|---:|"]
        scalar_rows = flatten_scalars(machine)
        if not scalar_rows:
            lines += ["| No scalar result available | flag_visible |"]
        for path, value in scalar_rows:
            display = str(value).replace("|", "\\|")
            lines.append(f"| `{path}` | {display} |")
        lines.append("")
    lines += ["## Figures", ""]
    if figures:
        lines.extend(f"- [{path}]({path})" for path in figures)
    else:
        lines.append("No runtime figures were successfully generated.")
    lines += ["", "## Quality issues and uncertainty", ""]
    issues = quality.get("issues", [])
    if not issues:
        lines.append("No contract/reconciliation issues detected. Method-specific limitations remain in JSON results.")
    else:
        for issue in issues:
            lines.append(f"- **{issue.get('severity')} / {issue.get('code')}**: {issue.get('message')} Action: {issue.get('action', 'see JSON')}")
    lines += ["", "The machine-readable source for every count above is `statistics.json` / `analysis-results.json`; this report is rendered from those same objects.", ""]
    return "\n".join(lines)


class Engine:
    def __init__(self, input_dir: Path, work_dir: Path, output_dir: Path):
        self.input_dir = input_dir.resolve()
        self.work_dir = work_dir.resolve()
        self.output_dir = output_dir.resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self.output_dir / "figures").mkdir(exist_ok=True)
        (self.output_dir / "tables").mkdir(exist_ok=True)
        self.started_utc = _datetime.datetime.now(_datetime.timezone.utc).isoformat()
        self.changes: list[dict[str, Any]] = []
        self.issues: list[dict[str, Any]] = []
        self.uncertainty: list[str] = []
        self.inventory: dict[str, Any] = {"sources": []}
        self.evidence: dict[str, Any] = {}
        self.row_tables: dict[str, str] = {}
        self.row_audit_expectations: dict[str, dict[str, Any]] = {}
        self.row_tables_by_source: dict[str, str] = {}
        self.case_id: Any = FLAG_VISIBLE
        self.scipy = None
        self.scipy_error = None
        if importlib.util.find_spec("scipy") is not None:
            try:
                import scipy
                import scipy.stats  # Ensure stats is loaded even on non-lazy SciPy versions.
                self.scipy = scipy
            except Exception as exc:  # Optional import can fail because of a broken local binary.
                self.scipy_error = str(exc)
        self.methods = {
            "python": sys.version.split()[0], "numpy": np.__version__,
            "probability_distributions": "Internal regularized incomplete beta/gamma; bisection inverse t; math.erf normal CDF",
            "scipy": {"available": self.scipy is not None,
                      "version": self.scipy.__version__ if self.scipy is not None else None,
                      "actual_use": "Optional Shapiro-Wilk only (3..5000); other inference is internal",
                      "import_error": self.scipy_error},
            "random_generator": "NumPy PCG64 via default_rng with SHA-256-derived per-analysis seeds",
            "plotting": "Matplotlib Agg (version recorded in run-log)",
        }
        if self.scipy is None:
            self.uncertainty.append("SciPy is unavailable: normality diagnostics use Jarque-Bera asymptotic fallback with small-sample limitations; all other implemented methods are unchanged")

    def add_issue(self, code: str, message: str, action: str, severity: str = "partial", **extra: Any) -> None:
        issue = {"severity": severity, "code": code, "message": message, "action": action, **extra}
        signature = canonical(issue)
        if all(canonical(existing) != signature for existing in self.issues):
            self.issues.append(issue)

    def copy_running_code(self) -> None:
        """Preserve byte-identical provenance for the script executing this pass."""
        source = Path(__file__).resolve()
        destination = self.output_dir / "scripts" / "run.py"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source != destination.resolve():
            shutil.copyfile(source, destination)
        if sha256_file(source) != sha256_file(destination):
            raise AnalysisError("Copied running code failed SHA-256 verification")
        self.record(destination, "copy_actual_running_scripts_run_py")

    def record(self, path: Path, action: str) -> None:
        if not path.exists() or not path.is_file():
            return
        try:
            location = path.resolve().relative_to(self.output_dir).as_posix()
        except ValueError:
            try:
                location = "work/" + path.resolve().relative_to(self.work_dir).as_posix()
            except ValueError:
                location = str(path.resolve())
        sequence = len(self.changes) + 1
        self.changes.append({"sequence": sequence, "action": action, "path": location, "sha256": sha256_file(path)})

    def save_json(self, path: Path, value: Any, action: str) -> None:
        write_json(path, value)
        self.record(path, action)

    def save_changes(self) -> None:
        path = self.output_dir / "changes.jsonl"
        text = "".join(json.dumps(_json_safe(item), sort_keys=True, ensure_ascii=False) + "\n" for item in self.changes)
        path.write_text(text, encoding="utf-8")

    def save_run_log(self, prepare: bool, status: str, events: list[dict[str, Any]]) -> None:
        try:
            import matplotlib
            matplotlib_version = matplotlib.__version__
        except Exception:
            matplotlib_version = None
        value = {
            "schema_version": SCHEMA_VERSION, "case_id": self.case_id,
            "mode": "prepare" if prepare else "execute", "status": status,
            "started_utc": self.started_utc, "input": str(self.input_dir),
            "work": str(self.work_dir), "output": str(self.output_dir),
            "command": [sys.executable, str(Path(__file__).resolve()), "--input", str(self.input_dir),
                        "--work", str(self.work_dir), "--output", str(self.output_dir)]
                       + (["--prepare"] if prepare else []),
            "methods": {**self.methods, "plotting": f"Matplotlib Agg {matplotlib_version}"},
            "events": events, "issues": self.issues,
            "network_access": "none used", "package_installation": "none attempted",
        }
        self.save_json(self.output_dir / "run-log.json", value, "write_run_log")

    def initial_payload(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "case_id": self.case_id, "status": "partial", "analyses": [],
                "row_tables": dict(self.row_tables)}

    def source_context(self) -> list[dict[str, Any]]:
        return [{"path": entry.get("path"), "sha256": entry.get("sha256"), "size_bytes": entry.get("size_bytes"),
                 "format": entry.get("format"), "role": entry.get("role"),
                 "output_original_path": entry.get("output_original_path"),
                 "output_original_sha256": entry.get("output_original_sha256"),
                 "row_table": self.row_tables_by_source.get(entry.get("path"))}
                for entry in self.inventory.get("sources", []) if entry.get("supported_data_format")]

    def make_quality(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION, "case_id": self.case_id, "status": payload.get("status"),
            "analysis_results_sha256": sha256_bytes(canonical(payload).encode("utf-8")),
            "issues": self.issues, "uncertainty": self.uncertainty,
            "reconciliation": payload.get("reconciliation", {}),
            "method_versions": self.methods,
        }

    def save_analysis_and_quality(self, payload: dict[str, Any], figures: Sequence[str]) -> None:
        interpretation_path = self.output_dir / "interpretation.md"
        interpretation_path.write_text(render_interpretation_markdown(payload.get("analyses", [])), encoding="utf-8")
        self.record(interpretation_path, "render_interpretation_from_structured_analysis_results")
        # analysis-results.json and statistics.json intentionally serialize the same exact object.
        self.save_json(self.output_dir / "analysis-results.json", payload, "write_analysis_results")
        self.save_json(self.output_dir / "statistics.json", payload, "write_statistics_identical_to_analysis_results")
        quality = self.make_quality(payload)
        self.save_json(self.output_dir / "quality-report.json", quality, "write_quality_report_json")
        report = render_quality_markdown(payload, quality, figures)
        report_path = self.output_dir / "quality-report.md"
        report_path.write_text(report, encoding="utf-8")
        self.record(report_path, "render_quality_report_from_structured_statistics")
        self.save_changes()

    def build_result(self, payload: dict[str, Any], figures: Sequence[str], status: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        context = {
            "payload": payload, "figures": list(figures), "case_id": self.case_id, "status": status,
            "uncertainty": self.uncertainty + [issue["message"] for issue in self.issues],
            "change_records": list(self.changes), "sources": self.source_context(),
        }
        return materialize_contract(self.evidence.get("output_contract"), context)

    def prepare(self) -> int:
        events: list[dict[str, Any]] = []
        self.copy_running_code()
        if not self.input_dir.is_dir():
            self.add_issue("input_missing", f"Input directory does not exist: {self.input_dir}",
                           "Provide an input directory containing actual case evidence", "error")
            self.inventory = {"schema_version": SCHEMA_VERSION, "sources": []}
        else:
            self.inventory = build_inventory(self.input_dir, self.work_dir, self.output_dir)
            events.append({"event": "inventory_and_original_snapshots", "files_n": len(self.inventory["sources"])})
        self.evidence = evidence(self.input_dir) if self.input_dir.is_dir() else {"case_id": None, "output_contract": None}
        self.case_id = self.evidence.get("case_id") or FLAG_VISIBLE
        if self.case_id == FLAG_VISIBLE:
            self.add_issue("case_id_missing", "No case_id was found in task.md/case.json",
                           "Provide case_id in actual case evidence; it is not inferred from data")
        if self.evidence.get("evidence_error"):
            self.add_issue("evidence_parse", self.evidence["evidence_error"], "Correct case.json before execution")
        for entry in self.inventory.get("sources", []):
            if entry.get("error"):
                self.add_issue("source_inventory_warning", f"{entry.get('path')}: {entry['error']}",
                               "Declare a supported, explicit source or provide the optional dependency", "warning")
        for relative in ("source-inventory.json",):
            self.save_json(self.work_dir / relative, self.inventory, "write_work_source_inventory")
            self.save_json(self.output_dir / relative, self.inventory, "write_output_source_inventory")
        template = make_plan_template(self.inventory)
        self.save_json(self.work_dir / "analysis-plan.template.json", template, "write_disabled_plan_template")
        payload = self.initial_payload()
        payload["reconciliation"] = {"prepare_pass": True, "execution_required": True}
        self.add_issue("analysis_plan_required", "Prepare pass complete; no analysis was enabled or executed",
                       "Review template/source inventory, write work/analysis-plan.json with truthful fields and units, then execute")
        self.uncertainty.append("Prepare pass contains inventory and schema only, not scientific findings")
        self.save_analysis_and_quality(payload, [])
        self.save_run_log(True, "partial", events)
        provisional, contract_issues = self.build_result(payload, [], "partial")
        self.issues.extend(issue for issue in contract_issues if issue not in self.issues)
        self.save_json(self.output_dir / "result.json", provisional, "save_early_honest_partial_result")
        self.save_changes()
        return 0

    def load_plan(self) -> dict[str, Any]:
        path = self.work_dir / "analysis-plan.json"
        if not path.is_file():
            raise AnalysisError("work/analysis-plan.json is missing; copy and edit analysis-plan.template.json first")
        try:
            plan = read_json(path)
        except (json.JSONDecodeError, OSError) as exc:
            raise AnalysisError(f"analysis-plan.json could not be parsed: {exc}") from exc
        if not isinstance(plan, dict):
            raise AnalysisError("analysis-plan.json must be a JSON object")
        if str(plan.get("schema_version")) != SCHEMA_VERSION:
            raise AnalysisError(f"Plan schema_version must be {SCHEMA_VERSION}")
        return plan

    def validated_settings(self, plan: dict[str, Any]) -> dict[str, Any]:
        supplied = plan.get("settings") or {}
        if not isinstance(supplied, dict):
            raise AnalysisError("settings must be an object")
        settings = {**DEFAULT_SETTINGS, **supplied}
        try:
            settings["alpha"] = float(settings["alpha"])
            settings["confidence_level"] = float(settings["confidence_level"])
            settings["bootstrap_samples"] = int(settings["bootstrap_samples"])
            settings["permutation_samples"] = int(settings["permutation_samples"])
            settings["random_seed"] = int(settings["random_seed"])
        except (ValueError, TypeError) as exc:
            raise AnalysisError("Settings contain nonnumeric values") from exc
        if not (0 < settings["alpha"] < 1 and 0 < settings["confidence_level"] < 1):
            raise AnalysisError("alpha and confidence_level must be between zero and one")
        if not (0 <= settings["bootstrap_samples"] <= 100000 and 0 <= settings["permutation_samples"] <= 100000):
            raise AnalysisError("bootstrap_samples/permutation_samples must be between 0 and 100000")
        if not math.isclose(settings["confidence_level"], 1 - settings["alpha"], rel_tol=0, abs_tol=1e-12):
            # Inconsistent pairs remain visible, not silently changed.
            self.uncertainty.append("alpha and confidence_level are not complementary; both explicitly planned values were used")
        return settings

    def verify_originals(self) -> bool:
        """Independently verify current source, work snapshot, and final-output snapshot."""
        valid = True
        original_root = (self.output_dir / "original").resolve()
        for entry in self.inventory.get("sources", []):
            if "sha256" not in entry or "path" not in entry:
                continue
            try:
                expected = entry["sha256"]
                current = inside_path(self.input_dir, entry["path"])
                snapshot = Path(entry["snapshot_path"])
                output_relative = entry.get("output_original_path")
                if not isinstance(output_relative, str) or not output_relative:
                    raise SourceError("Inventory lacks output_original_path; rerun --prepare with the current engine")
                output_original = (self.output_dir / output_relative).resolve()
                try:
                    output_original.relative_to(original_root)
                except ValueError as exc:
                    raise SourceError("output_original_path escapes output/original") from exc
                current_hash = sha256_file(current)
                work_hash = sha256_file(snapshot)
                output_hash = sha256_file(output_original)
                hashes_match = (
                    current_hash == expected and work_hash == expected and output_hash == expected
                    and entry.get("snapshot_sha256") == expected
                    and entry.get("output_original_sha256") == expected
                )
                if not hashes_match:
                    valid = False
                    self.add_issue("source_snapshot_mismatch",
                                   f"Current source, work snapshot, or output original changed/missing: {entry['path']}",
                                   "Restore byte-identical source and both snapshots or rerun --prepare; analysis remains blocked",
                                   "error", source=entry["path"])
            except (OSError, SourceError, KeyError, TypeError) as exc:
                valid = False
                self.add_issue("source_verification_failed", f"Could not verify current/work/output originals for {entry.get('path')}: {exc}",
                               "Restore the source and both snapshots; execute never recreates a missing output snapshot", "error",
                               source=entry.get("path"))
        return valid

    def restore_prepared_pass(self, events: list[dict[str, Any]]) -> bool:
        """Resume without replacing original snapshots, preserving cross-pass provenance."""
        inventory_path = self.work_dir / "source-inventory.json"
        if not inventory_path.is_file() or not (self.work_dir / "analysis-plan.template.json").is_file():
            return False
        self.inventory = read_json(inventory_path)
        self.save_json(self.output_dir / "source-inventory.json", self.inventory, "copy_prepared_source_inventory_without_resnapshot")
        self.evidence = evidence(self.input_dir)
        self.case_id = self.evidence.get("case_id") or FLAG_VISIBLE
        if self.case_id == FLAG_VISIBLE:
            self.add_issue("case_id_missing", "No case_id was found in task.md/case.json",
                           "Provide case_id in actual case evidence; it is not inferred from data")
        if self.evidence.get("evidence_error"):
            self.add_issue("evidence_parse", self.evidence["evidence_error"], "Correct case.json before execution")
        for entry in self.inventory.get("sources", []):
            if entry.get("error"):
                self.add_issue("source_inventory_warning", f"{entry.get('path')}: {entry['error']}",
                               "Declare a supported, explicit source or provide the optional dependency", "warning")
        events.append({"event": "restored_prepare_inventory_without_resnapshot", "files_n": len(self.inventory.get("sources", []))})
        payload = self.initial_payload()
        payload["reconciliation"] = {"prepare_pass_restored": True, "execution_pending": True}
        self.save_analysis_and_quality(payload, [])
        self.save_run_log(False, "partial", events)
        early, _ = self.build_result(payload, [], "partial")
        self.save_json(self.output_dir / "result.json", early, "save_execution_checkpoint_against_original_snapshots")
        self.save_changes()
        return True

    def analyze(self) -> int:
        events: list[dict[str, Any]] = []
        try:
            self.copy_running_code()
            if not self.restore_prepared_pass(events):
                self.prepare()
                # A first-pass execution may create the plan template before loading a supplied plan.
                self.issues = [issue for issue in self.issues if issue.get("code") != "analysis_plan_required"]
                self.uncertainty = [u for u in self.uncertainty if not u.startswith("Prepare pass contains")]
            plan = self.load_plan()
            settings = self.validated_settings(plan)
            if not self.verify_originals():
                raise AnalysisError("Source/original snapshot integrity failed; analysis stopped instead of substituting changed bytes")
            enabled_table_specs = [t for t in (plan.get("tables") or []) if isinstance(t, dict) and t.get("enabled") is True]
            enabled_analyses = [a for a in (plan.get("analyses") or []) if isinstance(a, dict) and a.get("enabled") is True]
            if not enabled_analyses:
                self.add_issue("no_enabled_analyses", "No analyses are enabled",
                               "Enable at least one valid analysis; a disabled template cannot yield complete scientific results")
            table_specs = {str(t.get("name")): t for t in enabled_table_specs}
            if len(table_specs) != len(enabled_table_specs):
                self.add_issue("duplicate_table_name", "Enabled table names are not unique", "Give each enabled table a unique name", "error")
            tables: dict[str, TypedTable] = {}
            for spec in enabled_table_specs:
                name = str(spec.get("name"))
                if not name or name == "None":
                    self.add_issue("table_name_missing", "Enabled table lacks a name", "Set a unique table name", "error")
                    continue
                try:
                    table = load_table(spec, self.input_dir)
                    row_relative = export_analysis_population(table, self.output_dir)
                    if row_relative in self.row_tables.values():
                        raise SourceError(f"Safe table filename collision for row export: {row_relative}")
                    self.row_tables[name] = row_relative
                    self.row_tables_by_source[str(table.audit["source"]["path"])] = row_relative
                    self.row_audit_expectations[name] = {
                        **{key: table.audit[key] for key in ("raw_n", "eligible_n", "exact_duplicates_excluded")},
                        "path": row_relative, "sha256": table.audit["row_table_sha256"],
                    }
                    for scientific_change in table.audit.get("scientific_changes", []):
                        self.changes.append({"sequence": len(self.changes) + 1, **scientific_change})
                    self.record(self.output_dir / row_relative, "write_original_row_level_raw_clean_analysis_population")
                    tables[name] = table
                    for field, config in (spec.get("fields") or {}).items():
                        if config.get("kind") == "number":
                            unit = config.get("unit") or (spec.get("units") or {}).get(field)
                            if unit in {None, ""}:
                                self.add_issue("unknown_unit", f"Numeric field {name}.{field} has unknown unit",
                                               "Provide a truthful unit in fields[field].unit or units[field]; no conversion is inferred",
                                               "partial", table=name, field=field)
                    if table.audit["conversion_errors"]:
                        self.uncertainty.append(f"{name}: conversion failures remain missing; counts={table.audit['conversion_errors']}")
                    if table.audit["same_key_conflicting_rows"]:
                        self.uncertainty.append(f"{name}: same-key conflicting rows flagged and retained; count={table.audit['same_key_conflicting_rows']}")
                except (SourceError, OSError, json.JSONDecodeError, csv.Error) as exc:
                    self.add_issue("table_load_failed", f"Table {name}: {exc}",
                                   "Correct the explicit source/path/format/fields; affected analyses remain unsuccessful", "error", table=name)
            analysis_ids = [str(a.get("id")) for a in enabled_analyses]
            if len(set(analysis_ids)) != len(analysis_ids):
                self.add_issue("duplicate_analysis_id", "Enabled analysis IDs are not unique", "Use unique analysis IDs", "error")
            resolved = dict(plan)
            resolved["settings"] = settings
            resolved["resolution"] = {"enabled_tables": list(table_specs), "enabled_analysis_ids": analysis_ids,
                                      "actual_methods": self.methods, "source_root": str(self.input_dir)}
            self.save_json(self.work_dir / "analysis-plan.resolved.json", resolved, "write_resolved_plan")
            self.save_json(self.output_dir / "analysis-plan.resolved.json", resolved, "write_resolved_plan_copy")
            runner = AnalysisRunner(tables, table_specs, settings, self.output_dir, self.scipy)
            results = []
            for analysis in enabled_analyses:
                aid = str(analysis.get("id"))
                table_name = str(analysis.get("table"))
                if not aid or aid == "None":
                    result = {"id": FLAG_VISIBLE, "status": "error", "kind": analysis.get("kind"),
                              "error": "Enabled analysis requires a nonempty id", "figures": [], "table_files": []}
                elif analysis.get("kind") not in ANALYSIS_KINDS:
                    result = {"id": aid, "status": "error", "kind": analysis.get("kind"),
                              "error": f"Unknown analysis kind {analysis.get('kind')}", "figures": [], "table_files": []}
                elif analysis.get("missing", "analysis_complete_case") != "analysis_complete_case":
                    result = {"id": aid, "status": "error", "kind": analysis.get("kind"), "table": table_name,
                              "error": "Only missing=analysis_complete_case is supported; imputation is prohibited", "figures": [], "table_files": []}
                elif table_name not in tables:
                    failed_spec = table_specs.get(table_name, {})
                    failed_source = failed_spec.get("source") or {}
                    optional_xlsx = (failed_source.get("format") == "xlsx" or str(failed_source.get("path", "")).lower().endswith(".xlsx")) and importlib.util.find_spec("openpyxl") is None
                    result = {"id": aid, "status": "partial" if optional_xlsx else "error",
                              "kind": analysis.get("kind"), "table": table_name,
                              "error": "XLSX is declared but openpyxl is unavailable; no analysis was substituted" if optional_xlsx else "Enabled analysis table is missing, disabled, duplicated, or failed source validation",
                              "action": "Convert XLSX to CSV outside this engine or provide preinstalled openpyxl" if optional_xlsx else "Enable and fix the table and every declared source field",
                              "figures": [], "table_files": []}
                else:
                    try:
                        result = runner.run(analysis)
                    except Exception as exc:  # Last-resort honest per-analysis failure, with diagnostic log.
                        result = {"id": aid, "status": "error", "kind": analysis.get("kind"), "table": table_name,
                                  "error": f"Unexpected analysis failure: {type(exc).__name__}: {exc}",
                                  "traceback": traceback.format_exc(limit=8), "figures": [], "table_files": []}
                result["interpretation"] = interpret_analysis(result)
                results.append(result)
                events.append({"event": "analysis_finished", "id": aid, "status": result["status"]})
            payload = {"schema_version": SCHEMA_VERSION, "case_id": self.case_id, "status": "partial", "analyses": results,
                       "row_tables": dict(self.row_tables)}
            figures = list(dict.fromkeys(runner.figures))
            for result in results:
                if result["status"] == "error":
                    self.add_issue("analysis_failed", f"{result.get('id')}: {result.get('error')}",
                                   result.get("action", "Revise this analysis and rerun; other analysis results remain separately inspectable"),
                                   "error", analysis_id=result.get("id"))
                elif result["status"] == "partial":
                    self.add_issue("analysis_partial", f"{result.get('id')}: {result.get('error', 'partial inference')}",
                                   "Address the analysis-specific warning; see statistics.json", "partial", analysis_id=result.get("id"))
            # Initial execution checkpoint remains honest even if final reconciliation fails.
            payload["reconciliation"] = {"checkpoint": "analyses_finished_pending_reconciliation"}
            self.save_analysis_and_quality(payload, figures)
            status = self.determine_status(enabled_analyses, results)
            payload["status"] = status
            result_doc, contract_issues = self.build_result(payload, figures, status)
            self.issues.extend(issue for issue in contract_issues if issue not in self.issues)
            reconciliation = self.reconcile(payload, result_doc, figures, enabled_analyses)
            payload["reconciliation"] = reconciliation
            if not reconciliation["passed"]:
                for failure in reconciliation["failures"]:
                    self.add_issue("reconciliation_failed", failure, "Correct the missing/inconsistent artifact or required contract field", "partial")
            status = self.determine_status(enabled_analyses, results)
            if not reconciliation["passed"]:
                status = "partial" if any(r.get("status") in {"success", "partial"} for r in results) else status
            payload["status"] = status
            result_doc, late_contract_issues = self.build_result(payload, figures, status)
            self.issues.extend(issue for issue in late_contract_issues if issue not in self.issues)
            # Update all aliases if a contract has an unusual case for status.
            for key in result_doc:
                if re.sub(r"[^a-z0-9]", "", key.lower()) == "status":
                    result_doc[key] = status
            self.save_analysis_and_quality(payload, figures)
            self.save_run_log(False, status, events)
            self.save_changes()
            # Rebuild once after run-log/changes so common contract paths and records reflect final artifacts.
            result_doc, _ = self.build_result(payload, figures, status)
            for key in result_doc:
                if re.sub(r"[^a-z0-9]", "", key.lower()) == "status":
                    result_doc[key] = status
            self.save_json(self.output_dir / "result.json", result_doc, "write_final_reconciled_result")
            self.save_changes()
            return 0
        except Exception as exc:
            # Fatal plan/infrastructure errors still leave parseable early/final artifacts.
            self.add_issue("execution_failed", f"{type(exc).__name__}: {exc}",
                           "Fix the plan or execution environment; inspect run-log.json and this actionable error", "error")
            payload = self.initial_payload()
            payload["status"] = "partial"
            payload["reconciliation"] = {"passed": False, "failures": [str(exc)]}
            self.save_analysis_and_quality(payload, [])
            self.save_run_log(False, "partial", events + [{"event": "fatal_error", "error": str(exc),
                                                            "traceback": traceback.format_exc(limit=10)}])
            result_doc, _ = self.build_result(payload, [], "partial")
            self.save_json(self.output_dir / "result.json", result_doc, "write_error_partial_result")
            self.save_changes()
            return 0

    def determine_status(self, enabled_analyses: Sequence[dict[str, Any]], results: Sequence[dict[str, Any]]) -> str:
        if not enabled_analyses:
            return "partial"
        if any(r.get("status") not in {"success"} for r in results) or len(results) != len(enabled_analyses):
            return "partial" if any(r.get("status") in {"success", "partial"} for r in results) else "error"
        if any(issue.get("severity") in {"partial", "error"} for issue in self.issues):
            return "partial"
        return "complete"

    def reconcile_row_exports(self, payload: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        """Reread CSV evidence and independently recompute row counts/means."""
        failures: list[str] = []
        details: dict[str, Any] = {"tables": {}, "numeric_mean_tolerance": {"rtol": 1e-12, "atol": 1e-12}}
        exports: dict[str, list[dict[str, str]]] = {}
        for table_name, expected in self.row_audit_expectations.items():
            relative = self.row_tables.get(table_name) or expected.get("path")
            path = self.output_dir / str(relative)
            try:
                if not path.is_file():
                    raise OSError("row export is missing")
                actual_hash = sha256_file(path)
                if expected.get("sha256") and actual_hash != expected["sha256"]:
                    failures.append(f"Row export SHA-256 changed after analysis for {table_name}: {relative}")
                with path.open("r", encoding="utf-8", newline="") as f:
                    reader = csv.DictReader(f)
                    rows = list(reader)
                    fieldnames = reader.fieldnames or []
                exports[table_name] = rows
                required_columns = {"source_row_index", "status", "included", "exact_duplicate", "same_key_conflict"}
                missing_columns = sorted(required_columns - set(fieldnames))
                if missing_columns:
                    failures.append(f"Row export {relative} lacks required audit columns: {missing_columns}")
                included = [row for row in rows if row.get("status") == "included"]
                excluded_exact = [row for row in rows if row.get("status") == "excluded_exact_duplicate"]
                if any((row.get("status") == "included") != (row.get("included") == "1") for row in rows):
                    failures.append(f"Row export {relative} has inconsistent status/included flags")
                if len(rows) != int(expected["raw_n"]):
                    failures.append(f"Row export {relative} row count {len(rows)} != original raw_n {expected['raw_n']}")
                if len(included) != int(expected["eligible_n"]):
                    failures.append(f"Row export {relative} included rows {len(included)} != eligible_n {expected['eligible_n']}")
                if int(expected["raw_n"]) != int(expected["eligible_n"]) + len(excluded_exact):
                    failures.append(f"Row export {relative} violates raw_n=eligible_n+excluded exact duplicates")
                if len(excluded_exact) != int(expected["exact_duplicates_excluded"]):
                    failures.append(f"Row export {relative} exact-duplicate exclusions {len(excluded_exact)} != {expected['exact_duplicates_excluded']}")
                details["tables"][table_name] = {
                    "path": relative, "actual_raw_n": len(rows), "actual_included_n": len(included),
                    "actual_excluded_exact_duplicate_n": len(excluded_exact), "sha256": actual_hash,
                }
            except (OSError, csv.Error, KeyError, TypeError, ValueError) as exc:
                failures.append(f"Could not independently read/reconcile row export for {table_name}: {exc}")
        rtol, atol = 1e-12, 1e-12
        for analysis in payload.get("analyses", []):
            if analysis.get("kind") != "descriptive":
                continue
            table_name = analysis.get("table")
            rows = exports.get(str(table_name), [])
            expected = self.row_audit_expectations.get(str(table_name), {})
            included = [row for row in rows if row.get("status") == "included"]
            for field, summary in (analysis.get("fields") or {}).items():
                if summary.get("kind") != "number":
                    continue
                try:
                    analytic_n = int(summary["analytic_n"])
                    missing_n = int(summary["missing_n"])
                    eligible_n = int(summary["eligible_n"])
                    if analytic_n + missing_n != eligible_n:
                        failures.append(f"Descriptive {analysis.get('id')}.{field}: analytic_n+missing_n != eligible_n")
                    if eligible_n != int(expected.get("eligible_n", eligible_n)):
                        failures.append(f"Descriptive {analysis.get('id')}.{field}: eligible_n disagrees with table audit")
                    values = []
                    for row in included:
                        cell = row.get(f"clean__{field}", "")
                        if cell is not None and str(cell).strip() != "":
                            values.append(float(cell))
                    if len(values) != analytic_n or eligible_n - len(values) != missing_n:
                        failures.append(f"Descriptive {analysis.get('id')}.{field}: exported clean numeric/missing counts disagree")
                    reported_mean = summary.get("mean")
                    if values and reported_mean is not None:
                        recomputed = math.fsum(values) / len(values)
                        if not math.isclose(float(reported_mean), recomputed, rel_tol=rtol, abs_tol=atol):
                            failures.append(f"Descriptive {analysis.get('id')}.{field}: reported mean {reported_mean} != exported clean mean {recomputed} (rtol={rtol}, atol={atol})")
                        details["tables"].setdefault(str(table_name), {}).setdefault("recomputed_numeric_means", {})[field] = recomputed
                    elif not values and analytic_n != 0:
                        failures.append(f"Descriptive {analysis.get('id')}.{field}: no exported clean values despite analytic_n={analytic_n}")
                except (KeyError, TypeError, ValueError) as exc:
                    failures.append(f"Could not recompute descriptive {analysis.get('id')}.{field} from row CSV: {exc}")
        for change in self.changes:
            action = str(change.get("action", "")).lower()
            if "imput" in action and not any(negation in action for negation in ("no_imput", "nonimput", "without_imput")):
                failures.append(f"Prohibited imputation change action present: {action}")
        return failures, details

    def reconcile(self, payload: dict[str, Any], result_doc: dict[str, Any], figures: Sequence[str],
                  enabled_analyses: Sequence[dict[str, Any]]) -> dict[str, Any]:
        failures = []
        row_failures, row_reconciliation = self.reconcile_row_exports(payload)
        failures.extend(row_failures)
        analysis_ids = [a.get("id") for a in enabled_analyses]
        result_ids = [r.get("id") for r in payload.get("analyses", [])]
        if analysis_ids != result_ids:
            failures.append("Enabled analysis IDs and structured result IDs/order do not reconcile")
        for analysis in payload.get("analyses", []):
            if analysis.get("status") != "success":
                failures.append(f"Analysis {analysis.get('id')} status is {analysis.get('status')}, not success")
            for relative in analysis.get("table_files", []):
                path = self.output_dir / relative
                if not path.is_file() or path.stat().st_size == 0:
                    failures.append(f"Missing/empty analysis table: {relative}")
        for relative in figures:
            path = self.output_dir / relative
            if not path.is_file() or path.stat().st_size < 100:
                failures.append(f"Missing/empty runtime figure: {relative}")
            else:
                with path.open("rb") as f:
                    if f.read(8) != b"\x89PNG\r\n\x1a\n":
                        failures.append(f"Figure is not PNG: {relative}")
        contract = self.evidence.get("output_contract")
        _, required, is_default = contract_shape(contract)
        required_to_check = set(result_doc) if not contract else required
        if is_default:
            required_to_check = set(COMMON_CONTRACT_FIELDS)
        for field in sorted(required_to_check):
            value = result_doc.get(field)
            empty_allowed = re.sub(r"[^a-z0-9]", "", field.lower()) in {"uncertainty", "uncertainties", "changerecords", "changes"}
            unpopulated = value is None or value == FLAG_VISIBLE
            if isinstance(value, (str, list, dict)):
                unpopulated = unpopulated or (len(value) == 0 and not empty_allowed)
            if unpopulated:
                failures.append(f"Required output contract field is unpopulated: {field}")
        for name in ("quality-report.md", "quality-report.json", "run-log.json", "changes.jsonl", "statistics.json",
                     "analysis-results.json", "interpretation.md", "scripts/run.py"):
            if not (self.output_dir / name).is_file():
                failures.append(f"Required artifact missing: {name}")
        script = Path(__file__).resolve()
        copied_script = self.output_dir / "scripts" / "run.py"
        if not script.is_file():
            failures.append("Engine code path no longer exists")
        elif not copied_script.is_file() or sha256_file(script) != sha256_file(copied_script):
            failures.append("Copied scripts/run.py SHA-256 does not match the actual running run.py")
        if not self.verify_originals():
            failures.append("Current source/work/output original snapshot SHA-256 verification failed")
        # Machine statistics reconciliation checks exact object/byte equality, not independent counts.
        stats_path, analyses_path = self.output_dir / "statistics.json", self.output_dir / "analysis-results.json"
        if stats_path.is_file() and analyses_path.is_file():
            if stats_path.read_bytes() != analyses_path.read_bytes():
                failures.append("statistics.json and analysis-results.json are not the same exact machine object")
        if any(issue.get("severity") in {"partial", "error"} for issue in self.issues):
            failures.append("One or more explicit quality/uncertainty issues block complete status")
        return {"passed": not failures, "failures": failures, "row_exports": row_reconciliation,
                "checks": ["enabled analyses successful", "required fields populated", "tables and PNG signatures exist",
                           "statistics/analysis-results exact bytes", "quality/run-log/change/interpretation artifacts exist",
                           "independent row CSV reread: raw/included/excluded counts and numeric means",
                           "no imputation scientific change actions",
                           "current source/work/output original SHA-256 verified before analysis and at reconciliation",
                           "copied running scripts/run.py SHA-256 verified"]}


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Read-only input directory")
    parser.add_argument("--work", required=True, type=Path, help="Work directory for snapshots and plan")
    parser.add_argument("--output", required=True, type=Path, help="Output directory for results/artifacts")
    parser.add_argument("--prepare", action="store_true", help="Inventory/snapshot and write a disabled plan template")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    engine = Engine(args.input, args.work, args.output)
    return engine.prepare() if args.prepare else engine.analyze()


if __name__ == "__main__":
    raise SystemExit(main())
