#!/usr/bin/env python3
"""Auditable, annotation-driven scientific aggregate-table cleaning.

Core runtime: Python standard library only.  XLSX is optional and is read only
when openpyxl is already importable.  Unit conversion is always
    output = (raw + add) * factor
where raw/add/factor are decimal.Decimal values supplied by annotations.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sys
import traceback
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, localcontext

VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"
TABLE_SUFFIXES = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".xlsx", ".xlsm"}
CHANGE_FIELDS = ("table", "row_id", "field", "original", "cleaned", "action", "reason", "rule", "source")
MISSING_STATUS = "missing"
ND_STATUS = "not_detected"
LOD_STATUS = "below_lod"


class DataError(Exception):
    """A material/scientific/input error, not a programming error."""


def json_safe(value):
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(json_safe(value), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def write_jsonl(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(json_safe(record), ensure_ascii=False, sort_keys=True) + "\n")


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def decimal_text(value: Decimal, significant_digits=None) -> str:
    """Round/format only in Decimal; never pass through binary float."""
    if not value.is_finite():
        raise DataError("non-finite Decimal cannot be emitted")
    if value == 0:
        return "0"
    result = value
    if significant_digits is not None:
        if isinstance(significant_digits, bool) or not isinstance(significant_digits, int) or significant_digits < 1:
            raise DataError("significant_digits must be a positive integer")
        with localcontext() as ctx:
            ctx.prec = max(32, significant_digits + len(value.as_tuple().digits) + 4)
            quantum = Decimal(1).scaleb(result.adjusted() - significant_digits + 1)
            result = result.quantize(quantum)
    # Fixed-point output avoids implementation-dependent exponent presentation.
    # Very large exponents retain Decimal's scientific representation instead of
    # allocating an unreasonable string.
    if abs(result.adjusted()) > 10000:
        return str(result.normalize())
    text = format(result, "f")
    # Canonical unrounded decimals drop insignificant zeros.  Explicit
    # significant-digit formatting instead retains quantized trailing zeros
    # (for example 1.20 at three digits) as precision evidence.
    if significant_digits is None and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def text_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(json_safe(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def normalize_text(value, config) -> str:
    text = text_value(value)
    if config.get("nfkc", True):
        text = unicodedata.normalize("NFKC", text)
    if config.get("trim", True):
        text = text.strip()
    if config.get("casefold", True):
        text = text.casefold()
    return text


def normalized_sentinel(value, casefold=False) -> str:
    text = unicodedata.normalize("NFKC", text_value(value)).strip()
    return text.casefold() if casefold else text


def safe_table_name(name: str, used=None) -> str:
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._-") or "table"
    base = base[:80]
    if used is None:
        return base
    candidate = base
    index = 2
    while candidate in used:
        candidate = f"{base}_{index}"
        index += 1
    used.add(candidate)
    return candidate


def relative_output(path: Path, output: Path) -> str:
    return path.relative_to(output).as_posix()


def decode_bytes(raw: bytes, explicit_encoding=None):
    """Decode without replacement characters and retain the encoding evidence."""
    candidates = []
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), {"encoding": "utf-8-sig", "encoding_source": "bom", "candidates": ["utf-8-sig"]}
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32"), {"encoding": "utf-32", "encoding_source": "bom", "candidates": ["utf-32"]}
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), {"encoding": "utf-16", "encoding_source": "bom", "candidates": ["utf-16"]}
    if explicit_encoding:
        try:
            return raw.decode(explicit_encoding), {
                "encoding": explicit_encoding,
                "encoding_source": "annotation",
                "candidates": [explicit_encoding],
            }
        except (LookupError, UnicodeDecodeError) as exc:
            raise DataError(f"annotated encoding {explicit_encoding!r} failed: {exc}") from exc
    # Deterministic fallback order, deliberately recorded as uncertain.  UTF-16
    # without BOM is not guessed.  Latin-1 is last because it decodes all bytes.
    for encoding in ("utf-8", "gb18030", "big5", "shift_jis", "cp1252"):
        try:
            text = raw.decode(encoding)
            if "\x00" in text:
                raise UnicodeDecodeError(encoding, b"", 0, 1, "NUL in textual table")
            candidates.append(encoding)
            return text, {
                "encoding": encoding,
                "encoding_source": "deterministic_fallback",
                "candidates": candidates,
                "uncertain": True,
            }
        except (UnicodeDecodeError, LookupError):
            pass
    try:
        text = raw.decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 is total
        raise DataError(f"no supported text encoding decoded source: {exc}") from exc
    candidates.append("latin-1")
    return text, {
        "encoding": "latin-1",
        "encoding_source": "last_resort_total_decode",
        "candidates": candidates,
        "uncertain": True,
    }


def detect_delimiter(text: str, suffix: str):
    if suffix == ".tsv":
        return "\t", "extension"
    # Count candidate occurrences outside quoted fields on physical lines.  The
    # chosen value is copied to the annotation template and resolved rules.
    reader_text = text[:65536]
    scores = {}
    for delimiter in ("\t", ";", "|", ","):
        counts = []
        for line in reader_text.splitlines()[:30]:
            if not line.strip():
                continue
            try:
                counts.append(sum(1 for row in csv.reader([line], delimiter=delimiter) for _ in row) - 1)
            except csv.Error:
                counts.append(0)
        positive = [n for n in counts if n > 0]
        scores[delimiter] = (len(positive), len(set(positive)) == 1, sum(positive))
    delimiter = max(scores, key=lambda key: scores[key])
    if scores[delimiter][0] == 0:
        return ",", "default_single_column"
    return delimiter, "recorded_inventory_detection"


def records_from_json_value(value, records_key=None):
    if records_key:
        current = value
        for part in str(records_key).split("."):
            if not isinstance(current, dict) or part not in current:
                raise DataError(f"records_key {records_key!r} not found")
            current = current[part]
        value = current
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        raise DataError("JSON source must be an object, an array, or records_key selecting an array")
    records = []
    for index, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise DataError(f"JSON record {index} is not an object")
        records.append(dict(item))
    return records


def column_union(records):
    headers = []
    seen = set()
    for record in records:
        for key in record:
            key = str(key)
            if key not in seen:
                seen.add(key)
                headers.append(key)
    return headers


def parse_delimited(text: str, delimiter: str):
    if not isinstance(delimiter, str) or len(delimiter) != 1:
        raise DataError("delimiter must be exactly one character (',', '\\t', ';', or '|')")
    if delimiter not in (",", "\t", ";", "|"):
        raise DataError("only CSV comma, TSV tab, semicolon, and pipe delimiters are supported")
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        headers = reader.fieldnames or []
        if any(header is None or header == "" for header in headers):
            raise DataError("empty header names are not supported")
        if len(set(headers)) != len(headers):
            raise DataError("duplicate header names would destroy source values")
        records = []
        for line_number, record in enumerate(reader, 2):
            if None in record:
                raise DataError(f"row at source line {line_number} has more cells than the header")
            if all(text_value(value) == "" for value in record.values()):
                # Preserve a physical record containing delimiters; DictReader
                # already ignores completely blank lines.
                if any(delimiter in text_value(value) for value in record.values()):
                    pass
            records.append({str(key): value for key, value in record.items()})
        return headers, records
    except csv.Error as exc:
        raise DataError(f"malformed delimited source: {exc}") from exc


def read_source(path: Path, source: dict):
    """Return raw bytes, headers, records, and decoding/layout provenance."""
    if not path.is_file():
        raise DataError(f"source is not a regular file: {source.get('path')}")
    raw = path.read_bytes()
    fmt = str(source.get("format") or path.suffix.lower().lstrip(".")).lower()
    if fmt == "ndjson":
        fmt = "jsonl"
    metadata = {"format": fmt, "raw_file_sha256": sha256_bytes(raw), "bytes": len(raw)}
    if fmt in ("xlsx", "xlsm"):
        try:
            import openpyxl  # type: ignore
        except ImportError as exc:
            raise DataError("XLSX source requires openpyxl already installed; core has no XLSX dependency") from exc
        try:
            workbook = openpyxl.load_workbook(path, read_only=True, data_only=False)
            sheet_name = source.get("sheet")
            if sheet_name is None:
                if len(workbook.sheetnames) != 1:
                    raise DataError("XLSX with multiple sheets requires an explicit source.sheet")
                sheet_name = workbook.sheetnames[0]
            if sheet_name not in workbook.sheetnames:
                raise DataError(f"XLSX sheet {sheet_name!r} does not exist")
            sheet = workbook[sheet_name]
            iterator = sheet.iter_rows(values_only=True)
            headers = [text_value(value) for value in next(iterator, ())]
            if not headers or any(not value for value in headers) or len(set(headers)) != len(headers):
                raise DataError("XLSX headers must be nonempty and unique")
            records = []
            for values in iterator:
                if all(value is None for value in values):
                    continue
                padded = list(values) + [None] * max(0, len(headers) - len(values))
                if len(padded) > len(headers) and any(value is not None for value in padded[len(headers):]):
                    raise DataError("XLSX row has values beyond the declared header")
                records.append(dict(zip(headers, padded[:len(headers)])))
            metadata.update({"encoding": "xlsx-cell-values", "encoding_source": "openpyxl", "sheet": sheet_name})
            return raw, headers, records, metadata
        except DataError:
            raise
        except Exception as exc:
            # openpyxl exceptions are library/input failures and become partial.
            raise DataError(f"XLSX read failed: {exc}") from exc
    if fmt not in ("csv", "tsv", "txt", "json", "jsonl"):
        raise DataError(f"unsupported source format {fmt!r}")
    text, encoding = decode_bytes(raw, source.get("encoding"))
    metadata.update(encoding)
    if fmt in ("csv", "tsv", "txt"):
        delimiter = source.get("delimiter")
        delimiter_source = "annotation"
        if delimiter is None:
            delimiter, delimiter_source = detect_delimiter(text, path.suffix.lower())
        headers, records = parse_delimited(text, delimiter)
        metadata.update({"delimiter": delimiter, "delimiter_source": delimiter_source})
    elif fmt == "jsonl":
        records = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line, parse_float=Decimal, parse_int=Decimal)
            except (json.JSONDecodeError, InvalidOperation) as exc:
                raise DataError(f"JSONL record at line {line_number} is invalid: {exc}") from exc
            if not isinstance(item, dict):
                raise DataError(f"JSONL line {line_number} is not an object")
            records.append(item)
        headers = column_union(records)
    else:
        try:
            value = json.loads(text, parse_float=Decimal, parse_int=Decimal)
        except (json.JSONDecodeError, InvalidOperation) as exc:
            raise DataError(f"invalid JSON source: {exc}") from exc
        records = records_from_json_value(value, source.get("records_key"))
        headers = column_union(records)
        metadata["records_key"] = source.get("records_key")
    return raw, headers, records, metadata


def source_path(input_dir: Path, configured: str) -> Path:
    if not isinstance(configured, str) or not configured:
        raise DataError("source.path must be a nonempty path relative to input")
    # Reject traversal before resolve as well as verifying resolved containment.
    pure = PureWindowsPath(configured)
    if pure.is_absolute() or Path(configured).is_absolute() or ".." in pure.parts:
        raise DataError("source.path must remain relative to input without '..'")
    base = input_dir.resolve()
    path = (input_dir / Path(configured)).resolve()
    try:
        path.relative_to(base)
    except ValueError as exc:
        raise DataError("source.path escapes the input directory") from exc
    return path


def immutable_copy(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if not path.is_file() or sha256_bytes(path.read_bytes()) != sha256_bytes(raw):
            raise DataError(f"immutable original copy differs and will not be overwritten: {path}")
        return
    with path.open("xb") as handle:
        handle.write(raw)
    # Read-only bits are best effort.  Hash verification, not platform mode bits,
    # is the immutability contract.
    try:
        path.chmod(0o444)
    except OSError:
        pass


def make_row_ids(records, row_id_field=None):
    ids = []
    seen = {}
    for index, record in enumerate(records, 1):
        value = record.get(row_id_field) if row_id_field else index
        row_id = text_value(value)
        if not row_id:
            row_id = str(index)
        # Source identifiers can repeat; an unambiguous audit reference adds a
        # stable occurrence suffix rather than pretending the IDs were unique.
        count = seen.get(row_id, 0) + 1
        seen[row_id] = count
        audit_id = row_id if count == 1 else f"{row_id}#occurrence-{count}"
        ids.append(audit_id)
    return ids


def snapshot_payload(table_name, source, headers, records, row_ids, metadata, raw_copy_rel):
    # Canonical read settings keep prepare/process snapshots byte-identical even
    # when the second-pass annotation omits optional null-valued source keys.
    canonical_source = {
        "path": source.get("path"),
        "format": metadata.get("format"),
        "encoding": metadata.get("encoding"),
        "delimiter": metadata.get("delimiter"),
        "sheet": metadata.get("sheet"),
        "records_key": metadata.get("records_key"),
    }
    return {
        "snapshot_format_version": SCHEMA_VERSION,
        "table": table_name,
        "source": canonical_source,
        "raw_file_sha256": metadata["raw_file_sha256"],
        "raw_bytes": metadata["bytes"],
        "immutable_raw_copy": raw_copy_rel,
        "read_provenance": metadata,
        "headers": headers,
        "rows": [
            {"row_id": row_id, "source_row_number": index, "values": json_safe(record)}
            for index, (row_id, record) in enumerate(zip(row_ids, records), 1)
        ],
    }


def balanced_object(text: str, start: int):
    """Return the balanced JSON object beginning at start, respecting strings."""
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
            if depth < 0:
                return None
    return None


def parsed_json_objects(text: str):
    for index, char in enumerate(text):
        if char != "{":
            continue
        candidate = balanced_object(text, index)
        if candidate is None:
            continue
        try:
            yield json.loads(candidate)
        except json.JSONDecodeError:
            continue


def find_contract(value):
    if isinstance(value, dict):
        if "output_contract" in value:
            contract = value["output_contract"]
            if isinstance(contract, str):
                for parsed in parsed_json_objects(contract):
                    if isinstance(parsed, dict):
                        found = find_contract(parsed)
                        return found if found is not None else parsed
            elif isinstance(contract, dict):
                return contract
        for child in value.values():
            if isinstance(child, str) and "output_contract" in child:
                for parsed in parsed_json_objects(child):
                    found = find_contract(parsed)
                    if found is not None:
                        return found
            found = find_contract(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_contract(child)
            if found is not None:
                return found
    return None


def extract_contract(case_value, task_text: str):
    found = find_contract(case_value)
    if found is not None:
        return found, "case.json"
    for parsed in parsed_json_objects(task_text):
        found = find_contract(parsed)
        if found is not None:
            return found, "task.md balanced JSON"
    match = re.search(r"output_contract\s*[\"']?\s*[:=]", task_text)
    if match:
        start = task_text.find("{", match.end())
        candidate = balanced_object(task_text, start) if start >= 0 else None
        if candidate:
            try:
                value = json.loads(candidate)
                if isinstance(value, dict):
                    nested = find_contract(value)
                    return (nested if nested is not None else value), "task.md output_contract declaration"
            except json.JSONDecodeError:
                pass
    return None, None


def contract_field_specs(contract):
    if not isinstance(contract, dict):
        return {}
    properties = contract.get("properties")
    if isinstance(properties, dict):
        return properties
    return {key: value for key, value in contract.items()
            if key not in ("required", "required_fields", "requiredFields")}


def initial_contract_result(contract):
    specs = contract_field_specs(contract)
    if not (isinstance(contract, dict) and isinstance(contract.get("properties"), dict)):
        return dict(specs)
    result = {}
    for key, spec in specs.items():
        if isinstance(spec, dict) and "default" in spec:
            result[key] = spec["default"]
            continue
        kind = spec.get("type") if isinstance(spec, dict) else None
        result[key] = [] if kind == "array" else ({} if kind == "object" else None)
    required = contract.get("required", []) if isinstance(contract, dict) else []
    if isinstance(required, list):
        for key in required:
            result.setdefault(str(key), None)
    return result


def deep_case_id(value):
    if isinstance(value, dict):
        if "case_id" in value and isinstance(value["case_id"], (str, int)):
            return str(value["case_id"])
        for child in value.values():
            found = deep_case_id(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = deep_case_id(child)
            if found is not None:
                return found
    return None


def field_rules(annotation):
    configured = annotation.get("fields", [])
    result = []
    if isinstance(configured, dict):
        for name, rule in configured.items():
            if not isinstance(rule, dict):
                raise DataError(f"field rule for {name!r} must be an object")
            item = dict(rule)
            item["field"] = name
            result.append(item)
    elif isinstance(configured, list):
        for index, rule in enumerate(configured):
            if not isinstance(rule, dict) or not isinstance(rule.get("field"), str) or not rule["field"]:
                raise DataError(f"fields[{index}] must be an object with a nonempty field")
            result.append(dict(rule))
    else:
        raise DataError("fields must be an object or a list")
    for index, rule in enumerate(result):
        rule["_rule_index"] = index
        kind = rule.get("kind", rule.get("type", "text"))
        if kind not in ("text", "number", "date"):
            raise DataError(f"unsupported field kind {kind!r}")
        rule["kind"] = kind
        if kind == "number" and "decimal_separator" not in rule:
            raise DataError(f"numeric field {rule['field']!r} requires explicit decimal_separator")
        if rule.get("when") is not None and not isinstance(rule["when"], dict):
            raise DataError("when must be an object of equality conditions")
    return result


def when_matches(record, conditions):
    if not conditions:
        return True
    for field, expected in conditions.items():
        actual = record.get(field)
        if isinstance(expected, list):
            options = expected
        else:
            options = [expected]
        if not any(actual == option or normalize_text(actual, {"nfkc": True, "trim": True, "casefold": False}) == normalize_text(option, {"nfkc": True, "trim": True, "casefold": False}) for option in options):
            return False
    return True


def unit_conversion(rule, record, raw_value):
    spec = rule.get("unit")
    if spec is None:
        return raw_value, None, None, None
    if not isinstance(spec, dict):
        raise DataError("unit must be an object")
    fixed = spec.get("source_unit")
    unit_field = spec.get("unit_field")
    if bool(fixed) == bool(unit_field):
        raise DataError("unit requires exactly one of source_unit or unit_field")
    original_unit = fixed if fixed else record.get(unit_field)
    aliases = spec.get("aliases")
    conversions = spec.get("conversions")
    target = spec.get("target_unit")
    if not isinstance(aliases, dict) or not isinstance(conversions, dict) or not target:
        raise DataError("unit requires aliases, conversions, and target_unit")
    normalized_unit = normalize_text(original_unit, {"nfkc": True, "trim": True, "casefold": False})
    alias_match = None
    for alias, canonical in aliases.items():
        if normalize_text(alias, {"nfkc": True, "trim": True, "casefold": False}) == normalized_unit:
            alias_match = canonical
            break
    if alias_match is None:
        raise KeyError(f"unknown unit {original_unit!r}")
    if alias_match not in conversions:
        raise KeyError(f"no explicit conversion for canonical unit {alias_match!r}")
    mapping = conversions[alias_match]
    if not isinstance(mapping, dict) or "factor" not in mapping or "add" not in mapping:
        raise DataError(f"conversion for {alias_match!r} needs explicit Decimal factor and add")
    try:
        factor = Decimal(str(mapping["factor"]))
        add = Decimal(str(mapping["add"]))
    except (InvalidOperation, ValueError) as exc:
        raise DataError(f"invalid Decimal unit mapping for {alias_match!r}") from exc
    if not factor.is_finite() or not add.is_finite() or factor == 0:
        raise DataError("unit factor and add must be finite and factor nonzero")
    with localcontext() as ctx:
        ctx.prec = max(40, len(raw_value.as_tuple().digits) + len(factor.as_tuple().digits) + len(add.as_tuple().digits) + 8)
        converted = (raw_value + add) * factor
    detail = {
        "input_unit": text_value(original_unit),
        "canonical_source_unit": alias_match,
        "target_unit": target,
        "add": decimal_text(add),
        "factor": decimal_text(factor),
        "order": "output=(raw+add)*factor",
    }
    return converted, text_value(original_unit), text_value(target), detail


NUMBER_BODY = r"(?:\d+(?:\{decimal}\d*)?|\{decimal}\d+)"


def parse_number(value, rule):
    """Return Decimal or raise ValueError with an auditable reason."""
    text = unicodedata.normalize("NFKC", text_value(value)).strip()
    text = text.translate({0x2212: "-", 0x2012: "-", 0x2013: "-", 0x2014: "-", 0x2212: "-"})
    decimal_separator = rule.get("decimal_separator", ".")
    if decimal_separator not in (".", ","):
        raise DataError("decimal_separator must explicitly be '.' or ','")
    thousands = rule.get("thousands_separators", rule.get("thousands_separator", []))
    if thousands is None:
        thousands = []
    if isinstance(thousands, str):
        thousands = [thousands]
    if not isinstance(thousands, list) or any(not isinstance(item, str) or len(item) != 1 for item in thousands):
        raise DataError("thousands_separators must be a one-character string or a list of them")
    # Match the NFKC applied to input (NBSP becomes a regular space) without
    # ever enabling a separator that was not explicitly configured.
    thousands = [unicodedata.normalize("NFKC", item) for item in thousands]
    if decimal_separator in thousands:
        raise DataError("decimal and thousands separators must differ")
    exponent_split = re.split(r"([eE])", text, maxsplit=1)
    significand = exponent_split[0]
    exponent = "".join(exponent_split[1:])
    pieces = significand.split(decimal_separator)
    if len(pieces) > 2:
        raise ValueError("ambiguous or repeated decimal separator")
    integer_part = pieces[0]
    sign = ""
    if integer_part.startswith(("+", "-")):
        sign, integer_part = integer_part[0], integer_part[1:]
    if thousands and any(separator in integer_part for separator in thousands):
        character_class = "".join(re.escape(separator) for separator in thousands)
        if not re.fullmatch(rf"(?:\d+|\d{{1,3}}(?:[{character_class}]\d{{3}})+)", integer_part):
            raise ValueError("invalid configured thousands grouping")
        for separator in thousands:
            integer_part = integer_part.replace(separator, "")
    normalized = sign + integer_part + ("." + pieces[1] if len(pieces) == 2 else "") + exponent
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", normalized):
        if ("," in text or (" " in text.strip()) or "\u00a0" in text) and not thousands:
            raise ValueError("ambiguous decimal comma or unconfigured thousands separator")
        raise ValueError("invalid decimal/scientific notation")
    try:
        number = Decimal(normalized)
    except InvalidOperation as exc:
        raise ValueError(f"invalid Decimal value: {exc}") from exc
    if not number.is_finite() or abs(number.adjusted()) > 100000:
        raise ValueError("non-finite or impractically large numeric exponent")
    return number


def compare_bound(number, expression, label):
    try:
        bound = Decimal(str(expression))
    except (InvalidOperation, ValueError) as exc:
        raise DataError(f"{label} must be Decimal-compatible") from exc
    if not bound.is_finite():
        raise DataError(f"{label} must be finite")
    return number < bound if label.endswith("min") else number > bound


def make_change(table, row_id, field, original, cleaned, action, reason, rule, source, **extra):
    change = {
        "table": table,
        "row_id": row_id,
        "field": field,
        "original": json_safe(original),
        "cleaned": json_safe(cleaned),
        "action": action,
        "reason": reason,
        "rule": json_safe(rule),
        "source": source,
    }
    change.update(extra)
    return change


def process_measurement(record, output_record, rule, row_id, table_name, source_label, changes, issues):
    field = rule["field"]
    original = record.get(field)
    output_record[field + "__raw"] = text_value(original)
    output_record[field + "__source_unit"] = ""
    output_record[field + "__target_unit"] = ""
    kind = rule["kind"]
    sentinel_fold = bool(rule.get("sentinel_casefold", False))
    normalized = normalized_sentinel(original, sentinel_fold)
    configured = {
        MISSING_STATUS: rule.get("missing_sentinels", []),
        ND_STATUS: rule.get("nd_sentinels", ["ND"]),
        LOD_STATUS: rule.get("lod_sentinels", ["<LOD"]),
    }
    for status, sentinels in configured.items():
        if not isinstance(sentinels, list):
            raise DataError(f"{status} sentinels must be a list")
        if normalized == "" and status == MISSING_STATUS or any(normalized == normalized_sentinel(item, sentinel_fold) for item in sentinels):
            output_record[field] = None
            output_record[field + "__status"] = status
            output_record[field + "__qc_status"] = "not_evaluated"
            action = {MISSING_STATUS: "classify_missing", ND_STATUS: "classify_not_detected", LOD_STATUS: "classify_below_lod"}[status]
            changes.append(make_change(table_name, row_id, field, original, None, action, status.replace("_", " "), {"index": rule["_rule_index"], "sentinels": sentinels}, source_label))
            return
    if kind == "date":
        formats = rule.get("input_formats")
        if not isinstance(formats, list) or not formats or any(not isinstance(item, str) for item in formats):
            raise DataError(f"date field {field!r} requires explicit input_formats")
        parsed_values = []
        for format_string in formats:
            try:
                parsed = dt.datetime.strptime(text_value(original).strip(), format_string)
                parsed_values.append(parsed)
            except ValueError:
                continue
        has_time = any(re.search(r"%(?:[HIMSf]|[cXx])", item) or "%z" in item or "%Z" in item for item in formats)
        iso_values = {(value.isoformat() if has_time else value.date().isoformat()) for value in parsed_values}
        if len(iso_values) == 1:
            cleaned = next(iter(iso_values))
            output_record[field] = cleaned
            output_record[field + "__status"] = "valid"
            output_record[field + "__qc_status"] = "not_evaluated"
            if text_value(original) != cleaned:
                changes.append(make_change(table_name, row_id, field, original, cleaned, "normalize_date", "explicit date format parsed unambiguously", {"index": rule["_rule_index"], "input_formats": formats}, source_label))
        else:
            status = "invalid" if not iso_values else "ambiguous_date"
            output_record[field] = None
            output_record[field + "__status"] = status
            output_record[field + "__qc_status"] = "not_evaluated"
            changes.append(make_change(table_name, row_id, field, original, None, "flag_invalid_date", status, {"index": rule["_rule_index"], "input_formats": formats}, source_label))
            issues.append({"severity": "error", "table": table_name, "row_id": row_id, "field": field, "message": f"{status}: {original!r}"})
        return
    if kind != "number":
        output_record[field + "__status"] = "valid"
        output_record[field + "__qc_status"] = "not_evaluated"
        return
    lod_match = re.match(r"^<\s*(.+)$", normalized)
    if lod_match:
        # A numeric '<threshold' is a censoring statement, never a measurement.
        # Validate its threshold with the same explicit numeric settings, but do
        # not convert the threshold into the cleaned measurement or into zero.
        try:
            parse_number(lod_match.group(1), rule)
        except ValueError:
            pass
        else:
            output_record[field] = None
            output_record[field + "__status"] = LOD_STATUS
            output_record[field + "__qc_status"] = "not_evaluated"
            changes.append(make_change(table_name, row_id, field, original, None, "classify_below_lod", "numeric less-than threshold retained only as raw censoring evidence", {"index": rule["_rule_index"]}, source_label))
            return
    try:
        number = parse_number(original, rule)
    except ValueError as exc:
        output_record[field] = None
        output_record[field + "__status"] = "invalid"
        output_record[field + "__qc_status"] = "not_evaluated"
        changes.append(make_change(table_name, row_id, field, original, None, "flag_invalid", str(exc), {"index": rule["_rule_index"], "decimal_separator": rule.get("decimal_separator", ".")}, source_label))
        issues.append({"severity": "error", "table": table_name, "row_id": row_id, "field": field, "message": f"invalid numeric value retained in raw audit: {original!r}; {exc}"})
        return
    conversion_detail = None
    try:
        number, source_unit, target_unit, conversion_detail = unit_conversion(rule, record, number)
    except KeyError as exc:
        output_record[field] = None
        output_record[field + "__status"] = "unit_unknown"
        output_record[field + "__qc_status"] = "not_evaluated"
        changes.append(make_change(table_name, row_id, field, original, None, "flag_unknown_unit", str(exc), {"index": rule["_rule_index"], "unit": rule.get("unit")}, source_label))
        issues.append({"severity": "error", "table": table_name, "row_id": row_id, "field": field, "message": f"unknown unit blocks conversion/completion: {exc}"})
        return
    if source_unit is not None:
        output_record[field + "__source_unit"] = source_unit
        output_record[field + "__target_unit"] = target_unit
        unit_field_name = rule.get("unit", {}).get("unit_field")
        if unit_field_name:
            existing_unit = text_value(output_record.get(unit_field_name))
            if existing_unit not in (source_unit, target_unit):
                raise DataError(
                    f"multiple target units would overwrite {unit_field_name!r} in one row")
            output_record[unit_field_name] = target_unit
            if source_unit != target_unit:
                changes.append(make_change(
                    table_name, row_id, unit_field_name, source_unit, target_unit,
                    "normalize_unit_field",
                    "keep the unit column consistent with the converted measurement",
                    {"index": rule["_rule_index"], "measurement_field": field},
                    source_label))
    physical_invalid = False
    if "valid_min" in rule and compare_bound(number, rule["valid_min"], "valid_min"):
        physical_invalid = True
    if "valid_max" in rule and compare_bound(number, rule["valid_max"], "valid_max"):
        physical_invalid = True
    qc_flag = False
    if not physical_invalid:
        if "qc_min" in rule and compare_bound(number, rule["qc_min"], "qc_min"):
            qc_flag = True
        if "qc_max" in rule and compare_bound(number, rule["qc_max"], "qc_max"):
            qc_flag = True
    cleaned = decimal_text(number, rule.get("significant_digits"))
    output_record[field] = cleaned
    if physical_invalid:
        status = "out_of_range"
        action = "flag_out_of_range"
        reason = "outside annotated physical valid_min/valid_max; retained without capping or deletion"
        issues.append({"severity": "error", "table": table_name, "row_id": row_id, "field": field, "message": reason})
    elif qc_flag:
        status = "zero" if number == 0 else "qc_flag"
        action = "flag_qc"
        reason = "outside annotated QC bounds; retained without capping or deletion"
    elif number == 0:
        status = "zero"
        action = "classify_zero"
        reason = "true Decimal zero, distinct from missing/not-detected/below-LOD"
    else:
        status = "valid"
        action = "convert_unit" if conversion_detail else ("format_precision" if rule.get("significant_digits") else "normalize_number")
        reason = conversion_detail["order"] if conversion_detail else "Decimal normalization without imputation"
    output_record[field + "__status"] = status
    output_record[field + "__qc_status"] = "qc_flag" if qc_flag else ("not_evaluated" if physical_invalid else "pass")
    if conversion_detail or physical_invalid or qc_flag or number == 0 or text_value(original) != cleaned:
        rule_evidence = {"index": rule["_rule_index"], "field": field, "when": rule.get("when"), "bounds_target_unit": "converted output unit"}
        if conversion_detail:
            rule_evidence["conversion"] = conversion_detail
        changes.append(make_change(table_name, row_id, field, original, cleaned, action, reason, rule_evidence, source_label))


def duplicate_payload(record, headers, normalization):
    return tuple((header, normalize_text(record.get(header), normalization)) for header in headers)


def apply_duplicates(table_name, source_label, records, output_records, row_ids, headers, config, changes, issues):
    if not isinstance(config, dict):
        raise DataError("duplicates must be an object")
    keys = config.get("keys", [])
    if not isinstance(keys, list) or any(not isinstance(key, str) or key not in headers for key in keys):
        raise DataError("duplicates.keys must be a list of source column names")
    normalization = config.get("normalize", {"nfkc": True, "trim": True, "casefold": True})
    if not isinstance(normalization, dict):
        raise DataError("duplicates.normalize must be an object")
    action_mode = config.get("action", "flag")
    if action_mode not in ("flag", "drop_exact"):
        raise DataError("duplicates.action must be 'flag' or explicit 'drop_exact'")
    drop_exact = action_mode == "drop_exact" and config.get("drop_exact_duplicates") is True
    if action_mode == "drop_exact" and not drop_exact:
        raise DataError("drop_exact requires explicit duplicates.drop_exact_duplicates=true confirmation")
    groups = defaultdict(list)
    if keys:
        for index, record in enumerate(records):
            normalized_key = tuple(normalize_text(record.get(key), normalization) for key in keys)
            if any(value == "" for value in normalized_key):
                output_records[index]["__duplicate_status"] = "missing_key"
                output_records[index]["__duplicate_group"] = ""
                output_records[index]["__duplicate_reason"] = "not grouped because an annotated key is empty"
                issues.append({"severity": "error", "table": table_name, "row_id": row_ids[index], "message": "annotated duplicate key is empty"})
                continue
            groups[normalized_key].append(index)
    representatives = {}
    dropped = set()
    for normalized_key, indices in groups.items():
        if len(indices) == 1:
            continue
        digest = hashlib.sha256(json.dumps(normalized_key, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        group_id = f"dup-{digest}"
        representative = indices[0]
        representatives[normalized_key] = representative
        representative_payload = duplicate_payload(records[representative], headers, normalization)
        representative_cleaned_payload = duplicate_payload(output_records[representative], headers, normalization)
        output_records[representative]["__duplicate_status"] = "kept_first"
        output_records[representative]["__duplicate_group"] = group_id
        output_records[representative]["__duplicate_reason"] = "first source row in same-real-key group"
        changes.append(make_change(table_name, row_ids[representative], "__duplicate__", None, group_id, "flag_duplicate_group", "kept first row; no conflict resolution inferred", {"keys": keys, "normalized_key": normalized_key}, source_label, duplicate_group=group_id, duplicate_status="kept_first"))
        for index in indices[1:]:
            payload = duplicate_payload(records[index], headers, normalization)
            cleaned_payload = duplicate_payload(output_records[index], headers, normalization)
            exact = payload == representative_payload
            equivalent = (not exact) and cleaned_payload == representative_cleaned_payload
            status = ("exact_duplicate" if exact else
                      "equivalent_after_cleaning" if equivalent else "same_key_conflict")
            # Only source-exact duplicates may be dropped.  Unit/format-equivalent
            # records have distinct raw provenance and stay flagged for review.
            should_drop = exact and drop_exact
            reason = ("identical normalized raw full payload" if exact else
                      "different raw representation but identical cleaned scientific payload; flagged only"
                      if equivalent else
                      "same annotated real key but conflicting cleaned payload; kept by default")
            output_records[index]["__duplicate_status"] = status
            output_records[index]["__duplicate_group"] = group_id
            output_records[index]["__duplicate_reason"] = reason
            if should_drop:
                dropped.add(index)
            action = ("drop_exact_duplicate" if should_drop else
                      "flag_exact_duplicate" if exact else
                      "flag_equivalent_duplicate" if equivalent else "flag_duplicate_conflict")
            changes.append(make_change(
                table_name, row_ids[index], "__duplicate__", json_safe(records[index]), None if should_drop else group_id,
                action, reason + ("; explicit drop_exact workorder" if should_drop else "; flagged only"),
                {"keys": keys, "normalized_key": normalized_key,
                 "drop_exact_duplicates": drop_exact,
                 "comparison": "raw NFKC/trim/casefold plus cleaned scientific payload"}, source_label,
                duplicate_group=group_id, duplicate_status=status, kept_row_id=row_ids[representative], dropped=should_drop,
            ))
            if equivalent:
                issues.append({"severity": "warning", "table": table_name, "row_id": row_ids[index],
                               "message": "same-key records are equivalent after cleaning but have different raw representations; retained for review"})
            elif not exact:
                issues.append({"severity": "error", "table": table_name, "row_id": row_ids[index], "message": "same-key conflicting payload remains unresolved and was not dropped"})
    kept = []
    for index, output in enumerate(output_records):
        if index not in dropped:
            kept.append(output)
    return kept, dropped


def write_cleaned_csv(path: Path, headers, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for record in records:
            writer.writerow({key: "" if record.get(key) is None else text_value(record.get(key)) for key in headers})


class Cleaner:
    def __init__(self, input_dir: Path, work_dir: Path, output_dir: Path, prepare=False):
        self.input = input_dir
        self.work = work_dir
        self.output = output_dir
        self.prepare = prepare
        self.output.mkdir(parents=True, exist_ok=True)
        self.work.mkdir(parents=True, exist_ok=True)
        self.started = dt.datetime.now(dt.timezone.utc)
        self.events = []
        self.issues = []
        self.case = {}
        self.contract = None
        self.contract_source = None
        self.case_id = None
        self.inventory = {"schema_version": SCHEMA_VERSION, "input_root": str(input_dir), "files": [], "tables": []}
        self.tables = []
        self.changes = []
        self.used_table_slugs = set()
        self._load_case_context()
        # This is deliberately emitted before source enumeration or parsing.
        self._write_result("partial", ["run initialized; scientific processing has not completed"], {})

    def log_event(self, event, **details):
        self.events.append({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), "event": event, **json_safe(details)})

    def _load_case_context(self):
        case_path = self.input / "case.json"
        task_path = self.input / "task.md"
        task_text = ""
        if case_path.is_file():
            try:
                self.case = json.loads(decode_bytes(case_path.read_bytes())[0])
                self.case_id = deep_case_id(self.case)
            except (OSError, DataError, json.JSONDecodeError) as exc:
                self.issues.append({"severity": "error", "message": f"case.json could not be parsed: {exc}"})
        else:
            self.issues.append({"severity": "warning", "message": "case.json is absent"})
        if task_path.is_file():
            try:
                task_text = decode_bytes(task_path.read_bytes())[0]
            except (OSError, DataError) as exc:
                self.issues.append({"severity": "error", "message": f"task.md could not be decoded: {exc}"})
        else:
            self.issues.append({"severity": "warning", "message": "task.md is absent"})
        self.contract, self.contract_source = extract_contract(self.case, task_text)
        if self.contract is None:
            self.issues.append({"severity": "error", "message": "output_contract was not found in nested/balanced case.json or task.md JSON"})
        if self.case_id is None and self.contract:
            self.case_id = deep_case_id(self.contract)
        if self.case_id is None:
            self.issues.append({"severity": "error", "message": "case_id is unavailable"})

    def _base_result(self, status, uncertainties, table_outputs):
        result = initial_contract_result(self.contract)
        result.update({
            "case_id": self.case_id,
            "status": status,
            "sources": self.inventory.get("files", []),
            "uncertainty": uncertainties,
            "tables": table_outputs,
            "changes": self.changes,
            "change_records": self.changes,
            "unresolved_required_fields": self._unresolved_contract_fields(),
            "output_contract": self.contract,
        })
        artifacts = {
            "cleaned_data": {name: value for name, value in table_outputs.items()},
            "quality_report": "quality-report.json",
            "quality_report_md": "quality-report.md",
            "changes": "changes.jsonl",
            "run_log": "run-log.json",
            "source_inventory": "source-inventory.json",
            "resolved_result": "result.json",
        }
        result["artifacts"] = artifacts
        if isinstance(self.contract, dict):
            contract_keys = list(contract_field_specs(self.contract))
            required = self.contract.get("required", self.contract.get("required_fields", []))
            if isinstance(required, list):
                contract_keys.extend(str(key) for key in required if str(key) not in contract_keys)
            for original_key in contract_keys:
                key = re.sub(r"[^a-z0-9]", "", original_key.lower())
                if key in ("cleaneddata", "cleandata", "cleanedtables", "cleanedtable", "analysisresults", "mainresults", "results"):
                    result[original_key] = table_outputs
                elif key in ("cleanedcsv", "cleancsv"):
                    result[original_key] = {name: value["csv"] for name, value in table_outputs.items()}
                elif key in ("cleanedjsonl", "cleanjsonl"):
                    result[original_key] = {name: value["jsonl"] for name, value in table_outputs.items()}
                elif key in ("qualityreport", "qualityreportjson", "qualityreportpath", "report"):
                    result[original_key] = "quality-report.json"
                elif key in ("qualityreportmd", "qualityreportmarkdown"):
                    result[original_key] = "quality-report.md"
                elif key in ("changes", "changerecords", "auditrecords"):
                    result[original_key] = self.changes
                elif key in ("changelog", "changeslog", "changesfile", "changelogpath", "changespath"):
                    result[original_key] = "changes.jsonl"
                elif key in ("runlog", "log", "logfile", "logpath", "runlogpath"):
                    result[original_key] = "run-log.json"
                elif key == "sources":
                    result[original_key] = self.inventory.get("files", [])
                elif key == "uncertainty":
                    result[original_key] = uncertainties
                elif key == "status":
                    result[original_key] = status
                elif key == "caseid":
                    result[original_key] = self.case_id
        return result

    def _unresolved_contract_fields(self):
        if not isinstance(self.contract, dict):
            return ["output_contract"] if self.contract is None else []
        known = {
            "caseid", "status", "sources", "uncertainty", "cleaneddata", "cleandata", "cleanedtables", "cleanedtable",
            "cleanedcsv", "cleancsv", "cleanedjsonl", "cleanjsonl", "analysisresults", "mainresults", "results",
            "qualityreport", "qualityreportjson", "qualityreportpath", "qualityreportmd", "qualityreportmarkdown", "report",
            "changes", "changerecords", "auditrecords", "changelog", "changeslog", "changesfile", "changelogpath", "changespath",
            "runlog", "log", "logfile", "logpath", "runlogpath", "description", "notes", "version", "schemaversion", "schema",
        }
        unknown = []
        contract_keys = list(contract_field_specs(self.contract))
        required = self.contract.get("required", self.contract.get("required_fields",
                                     self.contract.get("requiredFields", [])))
        if isinstance(required, list):
            contract_keys.extend(str(key) for key in required if str(key) not in contract_keys)
        for key in contract_keys:
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            if normalized not in known:
                unknown.append(key)
        return sorted(set(unknown))

    def _write_result(self, status, uncertainties, table_outputs):
        unresolved = self._unresolved_contract_fields()
        if unresolved:
            uncertainties = list(uncertainties)
            for field in unresolved:
                message = f"unresolved required output_contract field: {field}"
                if message not in uncertainties:
                    uncertainties.append(message)
            status = "partial"
        write_json(self.output / "result.json", self._base_result(status, uncertainties, table_outputs))

    def inventory_sources(self):
        files = []
        table_specs = []
        if not self.input.is_dir():
            raise DataError(f"input directory does not exist: {self.input}")
        for root, dirnames, filenames in os.walk(self.input, followlinks=False):
            dirnames[:] = sorted(name for name in dirnames if not (Path(root) / name).is_symlink())
            for filename in sorted(filenames):
                path = Path(root) / filename
                if path.is_symlink() or not path.is_file():
                    continue
                relative = path.relative_to(self.input).as_posix()
                entry = {"path": relative, "bytes": path.stat().st_size, "sha256": sha256_bytes(path.read_bytes())}
                is_root_metadata = relative in ("case.json", "task.md")
                suffix = path.suffix.lower()
                if is_root_metadata or suffix not in TABLE_SUFFIXES:
                    entry["role"] = "case_metadata" if is_root_metadata else "non_table_material"
                    files.append(entry)
                    continue
                entry["role"] = "candidate_table"
                # Preserve bytes even when decoding/parsing subsequently fails.
                immutable_copy(self.output / "original" / path.relative_to(self.input), path.read_bytes())
                source = {"path": relative, "format": suffix.lstrip("."), "encoding": None, "delimiter": None, "sheet": None, "records_key": None}
                if suffix == ".tsv":
                    source["delimiter"] = "\t"
                try:
                    if suffix in (".xlsx", ".xlsm"):
                        try:
                            import openpyxl  # type: ignore
                        except ImportError as exc:
                            raise DataError("XLSX inventory requires openpyxl already installed; core has no XLSX dependency") from exc
                        try:
                            workbook = openpyxl.load_workbook(path, read_only=True, data_only=False)
                            sheet_names = list(workbook.sheetnames)
                            workbook.close()
                        except Exception as exc:
                            raise DataError(f"XLSX workbook inventory failed: {exc}") from exc
                        sheet_inventory = []
                        for sheet_name in sheet_names:
                            sheet_source = dict(source)
                            sheet_source["sheet"] = sheet_name
                            sheet_source["encoding"] = "xlsx-cell-values"
                            raw, headers, records, metadata = read_source(path, sheet_source)
                            sheet_inventory.append({"sheet": sheet_name, "columns": headers, "record_count": len(records), "read_provenance": metadata})
                            table_specs.append({"name": f"{path.stem}:{sheet_name}", "source": sheet_source, "columns": headers, "record_count": len(records)})
                        entry.update({"sheets": sheet_inventory, "read_provenance": {"format": suffix.lstrip("."), "raw_file_sha256": sha256_bytes(path.read_bytes())}})
                    else:
                        raw, headers, records, metadata = read_source(path, {key: value for key, value in source.items() if value is not None})
                        source["encoding"] = metadata.get("encoding")
                        source["delimiter"] = metadata.get("delimiter")
                        entry.update({"columns": headers, "record_count": len(records), "read_provenance": metadata})
                        table_specs.append({"name": path.stem if suffix != ".jsonl" else path.name, "source": source, "columns": headers, "record_count": len(records)})
                except (OSError, DataError, ImportError) as exc:
                    entry["error"] = str(exc)
                    table_specs.append({"name": path.stem, "source": source, "columns": [], "record_count": None, "error": str(exc)})
                files.append(entry)
        self.inventory = {
            "schema_version": SCHEMA_VERSION,
            "input_root": str(self.input),
            "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "files": files,
            "tables": [{"name": spec["name"], "source": spec["source"], "columns": spec.get("columns", []), "record_count": spec.get("record_count"), **({"error": spec["error"]} if spec.get("error") else {})} for spec in table_specs],
            "caveats": ["Encoding and delimiter fallback detection are structural hints, not scientific field semantics.", "Inspect the actual dictionary/workorder before enabling any table or numeric rule."],
        }
        write_json(self.work / "source-inventory.json", self.inventory)
        write_json(self.output / "source-inventory.json", self.inventory)
        template = {
            "schema_version": SCHEMA_VERSION,
            "_instructions": [
                "Copy this file to annotations.json in the work directory and edit it using the dictionary and explicit workorder.",
                "Default fields are text only: no scientific meaning, units, missing semantics, keys, or bounds are guessed from names.",
                "A field rule is {field,kind:'number'|'date'|'text',when:{column: expected},required:bool}. Multiple rules may target one long-table value column with disjoint equality conditions.",
                "Number requires decimal_separator ('.' or ',') and supports configured thousands_separators, missing_sentinels, nd_sentinels, lod_sentinels, significant_digits, valid_min/max and qc_min/max.",
                "Unit syntax: unit:{source_unit OR unit_field,target_unit,aliases:{raw:canonical},conversions:{canonical:{factor:'1000',add:'0'}}}; output=(raw+add)*factor and bounds apply to converted values.",
                "Date syntax requires input_formats using datetime.strptime. Duplicate key matching is explicit; default action flag never drops. Drop exact duplicates requires action=drop_exact AND drop_exact_duplicates=true.",
            ],
            "tables": [],
        }
        for spec in table_specs:
            template["tables"].append({
                "name": spec["name"],
                "enabled": False,
                "source": spec["source"],
                "row_id_field": None,
                "fields": [{"field": column, "kind": "text", "required": False} for column in spec.get("columns", [])],
                "duplicates": {"keys": [], "normalize": {"nfkc": True, "trim": True, "casefold": True}, "action": "flag", "drop_exact_duplicates": False},
            })
        write_json(self.work / "annotations.template.json", template)
        write_json(self.output / "annotations.template.json", template)
        self.log_event("inventory_complete", candidate_tables=len(table_specs))
        return table_specs

    def snapshot(self, table_name, source, raw, headers, records, metadata, row_id_field):
        slug = safe_table_name(table_name, self.used_table_slugs)
        directory = self.output / "tables" / slug
        path = source_path(self.input, source["path"])
        relative = path.relative_to(self.input)
        raw_copy = self.output / "original" / relative
        immutable_copy(raw_copy, raw)
        row_ids = make_row_ids(records, row_id_field)
        raw_copy_rel = relative_output(raw_copy, self.output)
        payload = snapshot_payload(table_name, source, headers, records, row_ids, metadata, raw_copy_rel)
        snapshot_path = directory / "original.snapshot.json"
        expected = (json.dumps(json_safe(payload), ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        immutable_copy(snapshot_path, expected)
        return {"slug": slug, "directory": directory, "snapshot": snapshot_path, "row_ids": row_ids, "raw_copy": raw_copy}

    def run_prepare(self):
        specs = self.inventory_sources()
        for spec in specs:
            if spec.get("error"):
                self.issues.append({"severity": "error", "table": spec["name"], "message": spec["error"]})
                continue
            source = spec["source"]
            try:
                path = source_path(self.input, source["path"])
                raw, headers, records, metadata = read_source(path, source)
                self.snapshot(spec["name"], source, raw, headers, records, metadata, None)
            except (OSError, DataError) as exc:
                self.issues.append({"severity": "error", "table": spec["name"], "message": f"source snapshot failed: {exc}"})
        self.issues.append({"severity": "warning", "message": "prepare pass only: annotations.json must be reviewed and supplied before cleaned results can be complete"})
        # Even pass 1 emits the global audit artifacts.  They honestly describe
        # zero cleaned tables and partial status rather than implying completion.
        self.log_event("prepare_finished", status="partial")
        self.finalize()

    def process_table(self, annotation):
        if not isinstance(annotation, dict):
            raise DataError("each tables entry must be an object")
        table_name = annotation.get("name")
        if not isinstance(table_name, str) or not table_name:
            raise DataError("table name must be a nonempty string")
        if any(info["name"] == table_name for info in self.tables):
            raise DataError(f"duplicate table name {table_name!r}")
        source = annotation.get("source")
        if not isinstance(source, dict):
            raise DataError("source must be an object")
        path = source_path(self.input, source.get("path"))
        raw, headers, records, metadata = read_source(path, source)
        source_label = source["path"]
        snapshot_info = self.snapshot(table_name, source, raw, headers, records, metadata, annotation.get("row_id_field"))
        directory = snapshot_info["directory"]
        resolved = {
            "schema_version": SCHEMA_VERSION,
            "table": table_name,
            "annotation": annotation,
            "raw_file_sha256": metadata["raw_file_sha256"],
            "read_provenance": metadata,
            "numeric_order": "NFKC/Unicode-minus -> configured separators -> Decimal -> output=(raw+add)*factor -> bounds on full Decimal -> optional significant formatting",
            "missing_policy": "no imputation; missing/ND/LOD/invalid emitted as null with raw/status audit; no rows dropped except explicitly configured exact duplicates",
        }
        write_json(directory / "resolved-rules.json", resolved)
        rules = field_rules(annotation)
        output_records = []
        measurement_fields = []
        for rule in rules:
            if rule["kind"] in ("number", "date") and rule["field"] not in measurement_fields:
                measurement_fields.append(rule["field"])
            if rule["field"] not in headers and (headers or records):
                raise DataError(f"annotated field {rule['field']!r} is absent from source headers")
        reserved = [name for name in headers if name in ("__row_id", "__duplicate_status", "__duplicate_group", "__duplicate_reason")]
        if reserved:
            raise DataError(f"source uses reserved output columns: {reserved}")
        if metadata.get("uncertain") and source.get("encoding") is None:
            self.issues.append({"severity": "warning", "table": table_name, "message": f"encoding auto-decoded as {metadata.get('encoding')}; verify annotation evidence"})
        if metadata.get("delimiter_source") != "annotation":
            self.issues.append({"severity": "warning", "table": table_name, "message": f"delimiter recorded from {metadata.get('delimiter_source')}: {metadata.get('delimiter')!r}"})
        for index, record in enumerate(records):
            row_id = snapshot_info["row_ids"][index]
            output = {header: record.get(header) for header in headers}
            output["__row_id"] = row_id
            output["__duplicate_status"] = "unique"
            output["__duplicate_group"] = ""
            output["__duplicate_reason"] = ""
            for field in measurement_fields:
                field_matches = [rule for rule in rules if rule["field"] == field and rule["kind"] in ("number", "date")]
                matches = [rule for rule in field_matches if when_matches(record, rule.get("when"))]
                if len(matches) > 1:
                    raise DataError(f"multiple field rules match {table_name}/{row_id}/{field}; refusing to choose scientific semantics")
                if len(matches) == 1:
                    process_measurement(record, output, matches[0], row_id, table_name, source_label, self.changes, self.issues)
                elif any(rule.get("required", False) for rule in field_matches):
                    output[field + "__raw"] = text_value(record.get(field))
                    output[field + "__status"] = "unclassified"
                    output[field + "__qc_status"] = "not_evaluated"
                    output[field + "__source_unit"] = ""
                    output[field + "__target_unit"] = ""
                    output[field] = None
                    self.changes.append(make_change(table_name, row_id, field, record.get(field), None, "flag_unclassified", "no annotated equality rule matched", [rule["_rule_index"] for rule in field_matches], source_label))
                    self.issues.append({"severity": "error", "table": table_name, "row_id": row_id, "field": field, "message": "required field had no matching annotation rule"})
            # Text rules never modify values; optional NFKC/trim/casefold applies
            # only to duplicate matching, not to silently rewrite source fields.
            output_records.append(output)
        duplicate_config = annotation.get("duplicates", {"keys": [], "action": "flag"})
        kept_records, dropped = apply_duplicates(table_name, source_label, records, output_records, snapshot_info["row_ids"], headers, duplicate_config, self.changes, self.issues)
        output_headers = list(headers) + ["__row_id", "__duplicate_status", "__duplicate_group", "__duplicate_reason"]
        for field in measurement_fields:
            for suffix in ("__raw", "__status", "__qc_status", "__source_unit", "__target_unit"):
                output_headers.append(field + suffix)
        csv_path = directory / "cleaned.csv"
        jsonl_path = directory / "cleaned.jsonl"
        write_cleaned_csv(csv_path, output_headers, kept_records)
        write_jsonl(jsonl_path, kept_records)
        if not records:
            self.issues.append({"severity": "error", "table": table_name, "message": "empty table has no scientific records; partial by contract"})
        info = {
            "name": table_name,
            "slug": snapshot_info["slug"],
            "csv": csv_path,
            "jsonl": jsonl_path,
            "snapshot": snapshot_info["snapshot"],
            "resolved_rules": directory / "resolved-rules.json",
            "raw_copy": snapshot_info["raw_copy"],
            "source_path": path,
            "source_sha256": metadata["raw_file_sha256"],
            "measurement_fields": measurement_fields,
            "emitted_records": kept_records,
            "source_records": records,
            "row_ids": snapshot_info["row_ids"],
        }
        self.tables.append(info)
        self.log_event("table_processed", table=table_name, source_rows=len(records), emitted_rows=len(kept_records), dropped_rows=len(dropped))

    def run_process(self):
        self.inventory_sources()
        annotations_path = self.work / "annotations.json"
        if not annotations_path.is_file():
            self.issues.append({"severity": "error", "message": f"second pass requires {annotations_path}; run --prepare and review annotations.template.json first"})
            self.finalize()
            return
        try:
            annotations = json.loads(decode_bytes(annotations_path.read_bytes())[0], parse_float=Decimal)
        except (OSError, DataError, json.JSONDecodeError) as exc:
            self.issues.append({"severity": "error", "message": f"annotations.json could not be parsed: {exc}"})
            self.finalize()
            return
        if not isinstance(annotations, dict) or not isinstance(annotations.get("tables"), list):
            self.issues.append({"severity": "error", "message": "annotations.json must be an object containing a tables list"})
            self.finalize()
            return
        for annotation in annotations["tables"]:
            if not isinstance(annotation, dict) or not annotation.get("name"):
                self.issues.append({"severity": "error", "message": "invalid table annotation without a name"})
                continue
            if annotation.get("enabled") is not True:
                self.issues.append({"severity": "error", "table": annotation.get("name"), "message": "table is not explicitly enabled; source remains inventoried but not cleaned"})
                continue
            try:
                self.process_table(annotation)
            except (OSError, DataError, UnicodeError, csv.Error, json.JSONDecodeError, InvalidOperation) as exc:
                self.issues.append({"severity": "error", "table": annotation.get("name"), "message": f"table processing stopped with auditable partial status: {exc}"})
                self.log_event("table_failed", table=annotation.get("name"), error=str(exc))
        if not self.tables:
            self.issues.append({"severity": "error", "message": "no table was successfully processed"})
        unresolved = self._unresolved_contract_fields()
        for field in unresolved:
            self.issues.append({"severity": "error", "message": f"unresolved required output_contract field: {field}"})
        self.finalize()

    def build_report(self):
        changes_path = self.output / "changes.jsonl"
        write_jsonl(changes_path, self.changes)
        emitted_changes = []
        with changes_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    emitted_changes.append(json.loads(line))
        report_tables = {}
        total_status = Counter()
        total_qc = Counter()
        checks = []
        total_source = total_emitted = total_dropped = 0
        for info in self.tables:
            snapshot = json.loads(info["snapshot"].read_text(encoding="utf-8"))
            source_rows = len(snapshot["rows"])
            snapshot_row_ids = {row["row_id"] for row in snapshot["rows"]}
            emitted = []
            with info["jsonl"].open("r", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        emitted.append(json.loads(line))
            with info["csv"].open("r", encoding="utf-8-sig", newline="") as handle:
                csv_rows = list(csv.DictReader(handle))
            table_changes = [change for change in emitted_changes if change.get("table") == info["name"]]
            dropped_changes = [change for change in table_changes if change.get("action") == "drop_exact_duplicate"]
            statuses = {field: Counter() for field in info["measurement_fields"]}
            qc_statuses = {field: Counter() for field in info["measurement_fields"]}
            for row in emitted:
                for field in info["measurement_fields"]:
                    statuses[field][row.get(field + "__status", "")] += 1
                    qc_statuses[field][row.get(field + "__qc_status", "")] += 1
                    total_status[row.get(field + "__status", "")] += 1
                    total_qc[row.get(field + "__qc_status", "")] += 1
            groups = {}
            for row in emitted:
                group = row.get("__duplicate_group")
                if group:
                    groups.setdefault(group, []).append({"row_id": row["__row_id"], "status": row.get("__duplicate_status"), "reason": row.get("__duplicate_reason"), "disposition": "kept"})
            for change in dropped_changes:
                group = change.get("duplicate_group")
                if group:
                    groups.setdefault(group, []).append({"row_id": change["row_id"], "status": change.get("duplicate_status"), "reason": change["reason"], "disposition": "dropped"})
            table_status_json = {field: dict(sorted(counter.items())) for field, counter in statuses.items()}
            table_qc_json = {field: dict(sorted(counter.items())) for field, counter in qc_statuses.items()}
            report_tables[info["name"]] = {
                "source": info["source_path"].relative_to(self.input).as_posix(),
                "raw_file_sha256": info["source_sha256"],
                "source_rows": source_rows,
                "emitted_rows": len(emitted),
                "dropped_exact_duplicate_rows": len(dropped_changes),
                "changes": len(table_changes),
                "measurement_value_status_counts": table_status_json,
                "measurement_qc_status_counts": table_qc_json,
                "duplicate_groups": groups,
                "exact_duplicate_nonreference_rows": sum(1 for row in emitted if row.get("__duplicate_status") == "exact_duplicate") + len(dropped_changes),
                "equivalent_duplicate_nonreference_rows": sum(1 for row in emitted if row.get("__duplicate_status") == "equivalent_after_cleaning"),
                "same_key_conflict_nonreference_rows": sum(1 for row in emitted if row.get("__duplicate_status") == "same_key_conflict"),
                "artifacts": {key: relative_output(info[key], self.output) for key in ("csv", "jsonl", "snapshot", "resolved_rules", "raw_copy")},
            }
            checks.extend([
                {"name": f"{info['name']}.source_rows_reconcile", "expected": source_rows, "actual": len(emitted) + len(dropped_changes), "passed": source_rows == len(emitted) + len(dropped_changes)},
                {"name": f"{info['name']}.csv_jsonl_row_count", "expected": len(emitted), "actual": len(csv_rows), "passed": len(emitted) == len(csv_rows)},
                {"name": f"{info['name']}.csv_jsonl_row_ids", "expected": [row.get("__row_id") for row in emitted], "actual": [row.get("__row_id") for row in csv_rows], "passed": [row.get("__row_id") for row in emitted] == [row.get("__row_id") for row in csv_rows]},
                {"name": f"{info['name']}.snapshot_sha_matches_immutable_raw_copy", "expected": info["source_sha256"], "actual": sha256_bytes(info["raw_copy"].read_bytes()), "passed": info["source_sha256"] == sha256_bytes(info["raw_copy"].read_bytes())},
                {"name": f"{info['name']}.change_row_ids_exist_in_snapshot", "expected": True, "actual": all(change.get("row_id") in snapshot_row_ids for change in table_changes), "passed": all(change.get("row_id") in snapshot_row_ids for change in table_changes)},
            ])
            # Independently recount every measurement status cell, including blank
            # statuses, to ensure no emitted field was omitted from report counts.
            independent = Counter()
            for row in emitted:
                for field in info["measurement_fields"]:
                    independent[row.get(field + "__status", "")] += 1
            reported_sum = sum(counter.get(key, 0) for counter in statuses.values() for key in independent)
            checks.append({"name": f"{info['name']}.status_cells_all_counted", "expected": sum(independent.values()), "actual": reported_sum, "passed": sum(independent.values()) == reported_sum})
            total_source += source_rows
            total_emitted += len(emitted)
            total_dropped += len(dropped_changes)
        checks.extend([
            {"name": "global.change_jsonl_count", "expected": len(self.changes), "actual": len(emitted_changes), "passed": len(self.changes) == len(emitted_changes)},
            {"name": "global.change_required_fields", "expected": True, "actual": all(all(key in change for key in CHANGE_FIELDS) for change in emitted_changes), "passed": all(all(key in change for key in CHANGE_FIELDS) for change in emitted_changes)},
            {"name": "global.source_rows_reconcile", "expected": total_source, "actual": total_emitted + total_dropped, "passed": total_source == total_emitted + total_dropped},
            {"name": "global.no_imputation_actions", "expected": [], "actual": sorted({change.get("action") for change in emitted_changes if "imput" in str(change.get("action"))}), "passed": not any("imput" in str(change.get("action")) for change in emitted_changes)},
        ])
        reconciliation_passed = all(check["passed"] for check in checks)
        if not reconciliation_passed:
            self.issues.append({"severity": "error", "message": "one or more report reconciliation checks failed"})
        errors = [issue for issue in self.issues if issue.get("severity") == "error"]
        status = "partial" if errors or not reconciliation_passed or not self.tables else "complete"
        action_counts = Counter(change.get("action") for change in emitted_changes)
        uncertainties = [issue["message"] for issue in self.issues if issue.get("severity") in ("error", "warning")]
        return status, {
            "schema_version": SCHEMA_VERSION,
            "case_id": self.case_id,
            "status": status,
            "counts_derived_from": ["emitted cleaned JSONL rows", "emitted cleaned CSV rows", "changes.jsonl", "original.snapshot.json"],
            "totals": {
                "source_rows": total_source,
                "emitted_rows": total_emitted,
                "dropped_exact_duplicate_rows": total_dropped,
                "changes": len(emitted_changes),
                "measurement_value_status_counts": dict(sorted(total_status.items())),
                "measurement_qc_status_counts": dict(sorted(total_qc.items())),
                "missing": total_status.get(MISSING_STATUS, 0),
                "not_detected": total_status.get(ND_STATUS, 0),
                "below_lod": total_status.get(LOD_STATUS, 0),
                "zero": total_status.get("zero", 0),
                "invalid": total_status.get("invalid", 0) + total_status.get("ambiguous_date", 0),
                "out_of_range": total_status.get("out_of_range", 0),
                "uncertainty_count": len(uncertainties),
            },
            "changes_by_action": dict(sorted(action_counts.items())),
            "tables": report_tables,
            "issues": self.issues,
            "uncertainty": uncertainties,
            "reconciliation": {"all_passed": reconciliation_passed, "checks": checks},
            "limitations": [
                "No population statistics, imputation, outlier deletion, capping, or unit-equivalence inference are performed.",
                "Automatic encoding/delimiter detection is structural and uncertain; explicit annotations remain authoritative.",
                " QC flags are retained and do not alone force partial; unresolved invalid/unit/range/conflict/contract issues do force partial.",
            ],
        }

    def write_quality_markdown(self, report):
        totals = report["totals"]
        lines = [
            "# Data quality report",
            "",
            f"- Case ID: `{report['case_id']}`",
            f"- Status: **{report['status']}**",
            f"- Source rows: {totals['source_rows']}; emitted rows: {totals['emitted_rows']}; explicitly dropped exact duplicates: {totals['dropped_exact_duplicate_rows']}",
            f"- Change records: {totals['changes']}",
            f"- Missing: {totals['missing']}; not detected: {totals['not_detected']}; below LOD: {totals['below_lod']}; true zero: {totals['zero']}",
            f"- Invalid: {totals['invalid']}; physical out-of-range: {totals['out_of_range']}",
            f"- Reconciliation all passed: **{report['reconciliation']['all_passed']}**",
            "",
            "Counts are derived from emitted cleaned rows and `changes.jsonl`; snapshots account for source rows. No imputation or inferred population statistics were used.",
            "",
            "## Tables",
            "",
            "| Table | Source rows | Emitted | Dropped exact | Changes | SHA-256 |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for name, table in report["tables"].items():
            lines.append(f"| {name} | {table['source_rows']} | {table['emitted_rows']} | {table['dropped_exact_duplicate_rows']} | {table['changes']} | `{table['raw_file_sha256']}` |")
        lines.extend(["", "## Reconciliation checks", ""])
        for check in report["reconciliation"]["checks"]:
            lines.append(f"- {'PASS' if check['passed'] else 'FAIL'} — `{check['name']}`: expected `{check['expected']}`, actual `{check['actual']}`")
        lines.extend(["", "## Uncertainty and limitations", ""])
        if report["uncertainty"]:
            lines.extend(f"- {message}" for message in report["uncertainty"])
        else:
            lines.append("- No unresolved scientific/material uncertainties were recorded; see emitted QC statuses for retained QC flags.")
        lines.extend(f"- {item.strip()}" for item in report["limitations"])
        (self.output / "quality-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    def finalize(self):
        status, report = self.build_report()
        write_json(self.output / "quality-report.json", report)
        self.write_quality_markdown(report)
        table_outputs = {
            info["name"]: {
                "csv": relative_output(info["csv"], self.output),
                "jsonl": relative_output(info["jsonl"], self.output),
                "original_snapshot": relative_output(info["snapshot"], self.output),
                "resolved_rules": relative_output(info["resolved_rules"], self.output),
                "raw_copy": relative_output(info["raw_copy"], self.output),
            }
            for info in self.tables
        }
        self._write_result(status, report["uncertainty"], table_outputs)
        self.write_run_log(status)
        self.log_event("run_finished", status=status)
        # Rewrite once so run-log contains run_finished; timing remains honest.
        self.write_run_log(status)

    def write_run_log(self, status):
        finished = dt.datetime.now(dt.timezone.utc)
        write_json(self.output / "run-log.json", {
            "schema_version": SCHEMA_VERSION,
            "skill_version": VERSION,
            "python": sys.version,
            "dependencies": {"core": "Python standard library only", "openpyxl": "optional, used only if already available for XLSX"},
            "arguments": {"input": str(self.input), "work": str(self.work), "output": str(self.output), "prepare": self.prepare},
            "started_utc": self.started.isoformat(),
            "finished_utc": finished.isoformat(),
            "elapsed_seconds": (finished - self.started).total_seconds(),
            "status": status,
            "case_id": self.case_id,
            "contract_source": self.contract_source,
            "events": self.events,
        })

    def run(self):
        if self.prepare:
            self.run_prepare()
        else:
            self.run_process()
        return 0

    def abort_material(self, message):
        self.issues.append({"severity": "error", "message": message})
        try:
            self.finalize()
        except OSError:
            self._write_result("partial", [message], {})


def main(argv=None):
    parser = argparse.ArgumentParser(description="Two-pass, annotation-driven scientific data cleaning")
    parser.add_argument("--input", default="/input", help="case/material directory (Harbor: /input)")
    parser.add_argument("--work", default="/app/work", help="writable work directory (Harbor: /app/work)")
    parser.add_argument("--output", default="/app/output", help="final artifact directory (Harbor: /app/output)")
    parser.add_argument("--prepare", action="store_true", help="pass 1: inventory sources and emit annotation template")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    try:
        cleaner = Cleaner(Path(args.input), Path(args.work), Path(args.output), prepare=args.prepare)
    except (OSError, DataError, UnicodeError, csv.Error, json.JSONDecodeError, InvalidOperation) as exc:
        # If even the early result cannot be written there is no safe artifact
        # location; report the material failure without misclassifying it as a
        # command-line or programming error.
        print(f"partial: initialization material failure prevented output: {exc}", file=sys.stderr)
        return 0
    try:
        return cleaner.run()
    except (OSError, DataError, UnicodeError, csv.Error, json.JSONDecodeError, InvalidOperation) as exc:
        # Input/material/scientific failures are honest partial results, not CLI
        # exit failures.  Unexpected exceptions remain visible and return nonzero.
        cleaner.abort_material(f"material failure produced partial output: {exc}")
        return 0
    except Exception:
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
