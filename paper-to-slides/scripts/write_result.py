#!/usr/bin/env python3
"""Assemble result.json with every declared output_contract field and case_id.

Required fields are never silently omitted.  Missing values become null, force a
partial status, and are listed as issues.  Rendering/build reports are read from
disk so their failed/skipped states cannot be replaced by an optimistic status.
"""

import argparse
import json
import os
import re
import sys


class ResultError(Exception):
    def __init__(self, message, code="result_error"):
        super().__init__(message)
        self.code = code


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception as exc:
        raise ResultError("cannot read JSON %s: %s" % (path, exc), "json_unreadable")


def _json_argument(value):
    if value.startswith("@"):
        parsed = _read_json(value[1:])
    else:
        try:
            parsed = json.loads(value)
        except Exception as exc:
            raise ResultError("--output-contract must be a JSON object or @file: %s" % exc,
                              "output_contract_parse_error")
    if not isinstance(parsed, dict):
        raise ResultError("output contract values must be a JSON object", "output_contract_invalid")
    if set(parsed) == {"output_contract"} and isinstance(parsed["output_contract"], dict):
        parsed = parsed["output_contract"]
    return parsed


def _contract_names(contract):
    if isinstance(contract, dict):
        if set(contract) == {"fields"}:
            return _contract_names(contract["fields"])
        if isinstance(contract.get("properties"), dict) and contract.get("type") == "object":
            return [str(key) for key in contract["properties"]]
        return [str(key) for key in contract]
    if isinstance(contract, list):
        names = []
        for item in contract:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and (item.get("name") or item.get("field")):
                names.append(str(item.get("name") or item.get("field")))
        return names
    return []


def _nested_output_contract(value):
    if isinstance(value, dict):
        if "output_contract" in value:
            return value["output_contract"]
        for child in value.values():
            found = _nested_output_contract(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _nested_output_contract(child)
            if found is not None:
                return found
    return None


def extract_task_contract(text):
    """Return (contract object, field names), supporting JSON and simple Markdown/YAML."""
    candidates = []
    for match in re.finditer(r"```(?:json|JSON)?\s*\n(.*?)```", text, flags=re.DOTALL):
        try:
            candidates.append(json.loads(match.group(1)))
        except Exception:
            pass
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            candidates.append(json.loads(stripped))
        except Exception:
            pass
    for candidate in candidates:
        contract = _nested_output_contract(candidate)
        if contract is not None and _contract_names(contract):
            return contract, _contract_names(contract)

    # JSON may be inline after output_contract without a fenced block.
    for match in re.finditer(r"output_contract", text):
        brace = text.find("{", match.end())
        if brace >= 0 and brace - match.end() < 30:
            try:
                value, _ = json.JSONDecoder().raw_decode(text[brace:])
                contract = _nested_output_contract(value) if "output_contract" not in value else value["output_contract"]
                names = _contract_names(contract)
                if names:
                    return contract, names
            except Exception:
                pass

    # Minimal YAML form: output_contract:\n  field: ...  OR  - field
    match = re.search(r"(?m)^\s*output_contract\s*:\s*$", text)
    if match:
        lines = []
        for line in text[match.end():].splitlines():
            if line.strip() and not line.startswith((" ", "\t")):
                break
            lines.append(line)
        names = []
        for line in lines:
            item = re.match(r"^\s+(?:-\s+)?[\"'`]?([A-Za-z_][\w.-]*)[\"'`]?\s*:", line)
            if item:
                names.append(item.group(1))
        if names:
            return {name: None for name in names}, names

    # Markdown section form: ## output_contract, followed by `field` bullets/table rows.
    match = re.search(r"(?im)^#{1,6}\s*output_contract\s*$", text)
    if match:
        section = re.split(r"(?m)^#{1,6}\s+", text[match.end():], maxsplit=1)[0]
        names = []
        for line in section.splitlines():
            item = re.match(r"^\s*(?:[-*]|\|)\s*`([A-Za-z_][\w.-]*)`", line)
            if item:
                names.append(item.group(1))
        if names:
            return {name: None for name in names}, names
    return None, []


def _unique_append(items, value):
    if value not in items:
        items.append(value)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--outline", required=True)
    parser.add_argument("--case", default=None)
    parser.add_argument("--task", default=None, help="Original task.md used to verify every output_contract field")
    parser.add_argument("--out", required=True)
    parser.add_argument("--output-contract", default="{}",
                        help="JSON object of actual contract values, or @/app/work/output_values.json")
    parser.add_argument("--status", default="partial")
    parser.add_argument("--uncertainty", action="append", default=[])
    parser.add_argument("--change-log", action="append", default=[])
    parser.add_argument("--missing", action="append", default=[])
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--paper", default=None)
    parser.add_argument("--template", default=None)
    parser.add_argument("--starting-deck", default=None)
    parser.add_argument("--deck", default=None)
    parser.add_argument("--evidence-map", default=None)
    parser.add_argument("--build-report", default=None)
    parser.add_argument("--render-report", default=None)
    args = parser.parse_args(argv)

    try:
        outline = _read_json(args.outline)
        if not isinstance(outline, dict):
            raise ResultError("outline root must be an object", "outline_invalid")
        case = _read_json(args.case) if args.case else {}
        if not isinstance(case, dict):
            raise ResultError("case root must be an object", "case_invalid")
        supplied = _json_argument(args.output_contract)
        required = list(supplied)
        task_contract = None
        if args.task:
            try:
                with open(args.task, "r", encoding="utf-8-sig") as f:
                    task_text = f.read()
            except Exception as exc:
                raise ResultError("cannot read task.md: %s" % exc, "task_unreadable")
            task_contract, task_names = extract_task_contract(task_text)
            if not task_names:
                raise ResultError("could not determine original output_contract fields from task.md; do not guess them",
                                  "output_contract_undecidable")
            required.extend(task_names)
        elif isinstance(case.get("output_contract"), (dict, list)):
            task_contract = case["output_contract"]
            required.extend(_contract_names(task_contract))
        required = list(dict.fromkeys(required))

        supplied_id = supplied.get("case_id")
        outline_id = outline.get("case_id")
        case_id = case.get("case_id")
        identifiers = [x for x in (supplied_id, outline_id, case_id) if x]
        if len(set(identifiers)) > 1:
            raise ResultError("case_id mismatch among output values, outline, and case: %s" % identifiers,
                              "case_id_mismatch")
        final_case_id = case_id or outline_id or supplied_id
        if not final_case_id:
            raise ResultError("case_id is required", "case_id_missing")

        result = dict(supplied)
        result["case_id"] = final_case_id
        uncertainty = list(args.uncertainty)
        change_log = list(args.change_log)
        issues = []
        status = args.status

        def downgrade(message, kind="uncertain", failed=False):
            nonlocal status
            _unique_append(uncertainty, message)
            issues.append({"kind": kind, "detail": message})
            if failed:
                status = "failed"
            elif status != "failed":
                status = "partial"

        for field in required:
            if field not in result:
                result[field] = None
                downgrade("output_contract field has no supplied value: " + field, "missing_output_field")
        for item in args.missing:
            downgrade("missing: " + item, "missing_material")

        sources = {
            "paper_title": outline.get("paper_title"),
            "paper": args.paper or outline.get("paper_path"),
            "template": args.template or outline.get("template_path"),
            "starting_deck": args.starting_deck or outline.get("starting_deck_path"),
            "case_file": args.case,
            "task_file": args.task,
            "outline_file": args.outline,
            "additional": list(args.source),
        }
        result["sources"] = {key: value for key, value in sources.items() if value not in (None, [], "")}
        artifacts = {}
        for key, path in (("deck", args.deck), ("evidence_map", args.evidence_map),
                          ("build_report", args.build_report), ("render_report", args.render_report)):
            if path:
                artifacts[key] = path
                if not os.path.isfile(path):
                    downgrade("declared artifact is missing: %s=%s" % (key, path), "missing_artifact")
        if artifacts:
            result["artifacts"] = artifacts

        if args.build_report and os.path.isfile(args.build_report):
            build = _read_json(args.build_report)
            result["build"] = {"report": args.build_report, "status": build.get("status"),
                               "backend": build.get("backend"), "warnings": build.get("warnings", [])}
            if build.get("status") == "failed":
                downgrade("PPTX build failed: %s" % build.get("error", "see build report"), "build_failed", failed=True)
            for warning in build.get("warnings", []):
                downgrade("build: " + str(warning), "build_warning")

        if args.render_report and os.path.isfile(args.render_report):
            rendering = _read_json(args.render_report)
            result["rendering"] = rendering
            if rendering.get("status") != "complete":
                downgrade("rendering is %s; PDF/PNG preview status is not complete" % rendering.get("status"),
                          "render_unavailable")
        elif args.deck:
            downgrade("render report missing; PDF/PNG previews are unverified", "render_unverified")

        result["status"] = status
        result["uncertainty"] = uncertainty
        result["change_log"] = change_log
        result["issues"] = issues
        parent = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(parent, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(json.dumps({"out": args.out, "case_id": final_case_id, "status": status,
                          "output_contract_fields": required}, ensure_ascii=True))
        return 0
    except ResultError as exc:
        print(json.dumps({"error": str(exc), "error_code": exc.code, "out": args.out}, ensure_ascii=True),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
