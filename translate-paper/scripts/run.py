#!/usr/bin/env python3
"""translate-paper deterministic coverage, alignment, and verification entry point.

The agent supplies translations in annotations.json; this program never invents a
translation.  It creates a stable source ledger, merges annotations without
last-write-wins collisions, enforces locked terminology, verifies preservation in
both directions, and writes editable bilingual deliverables plus result.json.

Canonical installed usage:
  python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output --prepare
  python /skills/weekly-skill/scripts/run.py --input /input --work /app/work --output /app/output
"""

import argparse
import copy
import csv
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections import Counter


SCHEMA = "translate-paper/v3"
RESERVED_JSON = {
    "case.json", "corpus-manifest.json", "annotations.json",
    "translation.json", "result.json", "review_queue.json",
    "glossary.json", "terminology.json", "output_contract.json",
}
RESERVED_TEXT = {"task.md", "readme.md", "license.md"}
TEXT_KEYS = ("text", "content", "body", "paragraph", "para", "value")
ID_KEYS = ("paragraph_id", "para_id", "id", "pid", "paragraphId")
META_KEYS = {
    "page", "page_number", "pageindex", "page_index", "section",
    "kind", "type", "role", "label", "language", "source", "path", "file",
}
STRING_CONTENT_KEYS = {
    "title", "abstract", "caption", "heading", "section_title", "figure_caption",
    "table_caption", "header", "footer", "footnote", "keywords",
}
CONTAINER_KEYS = {
    "paragraphs", "items", "entries", "records", "sections", "captions",
    "figures", "tables", "document", "paper", "article", "material", "content",
    "body", "abstract", "title", "headers", "columns", "rows", "footnotes",
}


def discover(root):
    """Return deterministic file records; never collapse equal basenames."""
    records = []
    if not os.path.isdir(root):
        return records
    for dp, dirs, files in os.walk(root):
        dirs.sort()
        for fn in sorted(files):
            path = os.path.join(dp, fn)
            records.append({
                "name": fn,
                "lower": fn.lower(),
                "path": os.path.abspath(path),
                "relative_path": os.path.relpath(path, root).replace("\\", "/"),
            })
    return records


def _read(path):
    if not path or not os.path.isfile(path):
        return ""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as handle:
                return handle.read()
        except (UnicodeError, OSError):
            continue
    return ""


def _loadj_detailed(path):
    if not path or not os.path.isfile(path):
        return None, "file not found: %s" % path
    raw = _read(path)
    if not raw:
        return None, "empty or unreadable JSON: %s" % path
    try:
        return json.loads(raw), None
    except Exception as exc:
        return None, "invalid JSON %s: %s: %s" % (path, type(exc).__name__, exc)


def _loadj(path):
    return _loadj_detailed(path)[0]


def _write_json(path, value):
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def _deep_merge(base, update):
    out = copy.deepcopy(base)
    for key, value in (update or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def contract_from(files, case):
    """Read output_contract with a JSON parser, including nested objects."""
    contract = copy.deepcopy(case.get("output_contract") or {}) if isinstance(case, dict) else {}
    task = next((f for f in files if f["lower"] == "task.md"), None)
    raw = _read(task["path"]) if task else ""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'"output_contract"\s*:\s*', raw):
        try:
            value, _end = decoder.raw_decode(raw[match.end():])
            if isinstance(value, dict):
                contract = _deep_merge(contract, value)
        except (ValueError, TypeError):
            continue
    return contract if isinstance(contract, dict) else {}


def as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("paragraphs", "items", "entries", "records", "sections"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def text_of(paragraph):
    if isinstance(paragraph, str):
        return paragraph
    if not isinstance(paragraph, dict):
        return ""
    for key in TEXT_KEYS:
        if isinstance(paragraph.get(key), str):
            return paragraph[key]
    return ""


def pid_of(paragraph, index):
    if isinstance(paragraph, dict):
        for key in ID_KEYS:
            if paragraph.get(key) is not None and str(paragraph.get(key)).strip():
                return str(paragraph[key]).strip()
    return "para-%d" % index


def classify_text(text, ordinal=0, hint=""):
    if hint:
        return hint
    stripped = text.strip()
    if re.match(r"^(?:fig(?:ure)?s?\.?|table|scheme)\s*[A-Z]?\d+", stripped, re.I):
        return "caption"
    if re.match(r"^abstract\b\s*[:.]?", stripped, re.I):
        return "abstract"
    if re.match(r"^(?:\d+(?:\.\d+)*\s+)?(?:references|bibliography)\s*$", stripped, re.I):
        return "section_heading"
    if re.match(r"^\d+(?:\.\d+)*\s+\S.{0,120}$", stripped) and "\n" not in stripped:
        return "section_heading"
    if ordinal == 1 and len(stripped) < 300 and not re.search(r"[.!?。！？]\s", stripped):
        return "title"
    return "body"


def _kind_hint(key):
    low = (key or "").lower()
    if "caption" in low or low in ("figures", "tables", "captions"):
        return "caption"
    if low in ("title",):
        return "title"
    if low in ("abstract",):
        return "abstract"
    if low in ("headers", "columns", "header"):
        return "table_header"
    if low == "rows":
        return "table_row"
    if low in ("heading", "section_title"):
        return "section_heading"
    if low in ("footnote", "footnotes"):
        return "footnote"
    return ""


def parse_structured(data, source_path, relative_path):
    """Extract paragraphs, titles, captions, headers and rows without text dedup."""
    raw = []

    def contains_content(node, depth=0):
        if depth > 12:
            return False
        if isinstance(node, str):
            return False
        if isinstance(node, list):
            return any(contains_content(v, depth + 1) for v in node[:20])
        if isinstance(node, dict):
            if any(isinstance(node.get(k), str) and node.get(k).strip() for k in TEXT_KEYS):
                return True
            return any((k in STRING_CONTENT_KEYS or k in CONTAINER_KEYS) and contains_content(v, depth + 1)
                       for k, v in node.items())
        return False

    def add(text, source_id, meta, hint):
        if not isinstance(text, str) or not text.strip():
            return
        clean = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        raw.append({
            "source_paragraph_id": str(source_id).strip() if source_id is not None else "",
            "text": clean,
            "page": meta.get("page"),
            "section": meta.get("section", ""),
            "kind": classify_text(clean, len(raw) + 1, meta.get("kind") or hint),
            "source_path": source_path,
            "relative_path": relative_path,
        })

    def walk(node, meta, hint="", inherited_id="", depth=0):
        if depth > 40:
            return
        if isinstance(node, list):
            for item in node:
                if isinstance(item, str):
                    if hint in ("title", "abstract", "caption", "header", "footer", "footnote",
                                "keywords", "table_header", "table_row"):
                        add(item, "", meta, hint)
                elif isinstance(item, list) and hint == "table_row":
                    add("\t".join(str(v) for v in item), "", meta, "table_row")
                else:
                    walk(item, meta, hint, "", depth + 1)
            return
        if isinstance(node, str):
            if hint:
                add(node, "", meta, hint)
            return
        if not isinstance(node, dict):
            return

        local = dict(meta)
        for key in ("page", "page_number", "pageindex", "page_index"):
            if key in node and isinstance(node[key], (int, float, str)):
                try:
                    local["page"] = int(node[key])
                except (ValueError, TypeError):
                    local["page"] = node[key]
                break
        for key in ("kind", "type", "role"):
            if node.get(key) and str(node[key]).lower() not in ("paragraph", "text", "section"):
                local["kind"] = str(node[key])
                break
        own_id = pid_of(node, 0) if any(k in node for k in ID_KEYS) else ""
        if node.get("section") or node.get("heading"):
            local["section"] = str(node.get("section") or node.get("heading"))
        elif hint == "section" and isinstance(node.get("title"), str):
            local["section"] = node["title"]

        direct = next((k for k in TEXT_KEYS if isinstance(node.get(k), str) and node.get(k).strip()), None)
        if direct:
            add(node[direct], own_id, local, hint)

        for key, value in node.items():
            low = key.lower()
            if low in TEXT_KEYS or low in META_KEYS or low in ID_KEYS:
                continue
            child_hint = _kind_hint(low)
            if low in ("sections", "section"):
                child_hint = "section"
            if isinstance(value, str):
                if low in STRING_CONTENT_KEYS:
                    child_id = (own_id + ":" + low) if own_id else ""
                    add(value, child_id, local, child_hint)
                continue
            if isinstance(value, list) and low in ("headers", "columns"):
                for cell in value:
                    if isinstance(cell, (str, int, float)):
                        add(str(cell), "", local, "table_header")
                    else:
                        walk(cell, local, "table_header", "", depth + 1)
                continue
            if isinstance(value, list) and low == "rows":
                for row in value:
                    if isinstance(row, list):
                        add("\t".join(str(v) for v in row), "", local, "table_row")
                    elif isinstance(row, dict):
                        walk(row, local, "table_row", "", depth + 1)
                    else:
                        add(str(row), "", local, "table_row")
                continue
            if isinstance(value, (dict, list)) and (low in CONTAINER_KEYS or contains_content(value)):
                walk(value, local, child_hint, own_id, depth + 1)

    hint = ""
    if isinstance(data, dict):
        for key in ("paper", "document", "article", "material"):
            if key in data:
                data = data[key]
                hint = _kind_hint(key)
                break
    walk(data, {"page": None, "section": "", "kind": ""}, hint)
    return raw


def paragraphs_from_plain(raw, source_path, relative_path, paged=False):
    records = []
    pages = raw.replace("\r\n", "\n").replace("\r", "\n").split("\f") if paged else [raw]
    for page_no, page in enumerate(pages, 1):
        for block in re.split(r"\n\s*\n", page):
            text = block.strip()
            if not text:
                continue
            records.append({
                "source_paragraph_id": "",
                "text": text,
                "page": page_no if paged else None,
                "section": "",
                "kind": classify_text(text, len(records) + 1),
                "source_path": source_path,
                "relative_path": relative_path,
            })
    return records


def _finalize_paragraphs(raw):
    seen = Counter()
    duplicate_ids = []
    paragraphs = []
    for index, record in enumerate(raw, 1):
        original = record.get("source_paragraph_id") or ("p%06d" % index)
        seen[original] += 1
        paragraph_id = original if seen[original] == 1 else "%s~%d" % (original, seen[original])
        if seen[original] > 1:
            duplicate_ids.append({"source_paragraph_id": original, "occurrence": seen[original],
                                  "assigned_paragraph_id": paragraph_id})
        text = record["text"]
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        paragraph = dict(record)
        paragraph.update({
            "paragraph_id": paragraph_id,
            "source_paragraph_id": original,
            "ordinal": index,
            "source_sha256": digest,
            "source_anchor": {
                "paragraph_id": paragraph_id,
                "source_paragraph_id": original,
                "ordinal": index,
                "source_path": record["relative_path"],
                "page": record.get("page"),
                "section": record.get("section") or "",
                "kind": record.get("kind") or "body",
                "char_start": 0,
                "char_end": len(text),
                "sha256": digest,
            },
        })
        paragraph["sentences"] = split_sentences(text, paragraph_id)
        paragraphs.append(paragraph)
    return paragraphs, duplicate_ids


def _source_priority(record):
    name = record["lower"]
    stem = os.path.splitext(name)[0]
    priority = 0
    if any(word in stem for word in ("paper", "article", "source", "document", "manuscript", "main")):
        priority += 20
    if any(word in stem for word in ("parsed", "extracted", "ocr")):
        priority += 5
    if name.endswith(".json"):
        priority += 10
    elif name.endswith(".pdf"):
        priority += 8
    return priority


def load_source(files, work_dir, case=None, source_text=None):
    """Select one actual source, explicitly excluding task.md and case metadata."""
    case = case or {}
    errors = []
    warnings = []
    info = {"selected": None, "extraction_method": None, "candidates_not_selected": [],
            "excluded_as_source": ["task.md", "case.json", "corpus-manifest.json"]}
    if source_text:
        if os.path.basename(source_text).lower() == "task.md":
            return [], info, ["task.md is never a valid translation source"], warnings
        raw = _read(source_text)
        if not raw.strip():
            return [], info, ["source-text override is empty or unreadable: %s" % source_text], warnings
        rel = os.path.basename(source_text)
        paras, duplicates = _finalize_paragraphs(paragraphs_from_plain(raw, source_text, rel, "\f" in raw))
        info.update({"selected": source_text, "extraction_method": "explicit_text_override"})
        return paras, info, errors, warnings

    explicit = ""
    if isinstance(case, dict):
        for key in ("source_file", "paper_path", "document_path", "material_path"):
            if isinstance(case.get(key), str):
                explicit = case[key].replace("\\", "/")
                if explicit.startswith("/input/"):
                    explicit = explicit[len("/input/"):]
                explicit = explicit.lstrip("./")
                break
    candidates = []
    if explicit:
        candidates = [f for f in files if f["relative_path"] == explicit or f["name"] == explicit]
        if not candidates:
            errors.append("case-specified source was not found: %s" % explicit)
    if not candidates:
        candidates = [f for f in files if f["lower"].endswith(".json") and f["lower"] not in RESERVED_JSON]

    structured_options = []
    structured_candidates = [f for f in candidates if f["lower"].endswith(".json")]
    for record in structured_candidates:
        data, error = _loadj_detailed(record["path"])
        if error:
            (errors if explicit else warnings).append(error if explicit else "unselected JSON candidate: " + error)
            continue
        raw = parse_structured(data, record["path"], record["relative_path"])
        if raw:
            structured_options.append((_source_priority(record), len(raw), record, raw))
    if structured_options:
        structured_options.sort(key=lambda item: (-item[0], -item[1], item[2]["relative_path"]))
        _priority, _count, selected, raw = structured_options[0]
        for option in structured_options[1:]:
            info["candidates_not_selected"].append(option[2]["relative_path"])
        paras, duplicates = _finalize_paragraphs(raw)
        info.update({"selected": selected["path"], "selected_relative": selected["relative_path"],
                     "extraction_method": "structured_json", "duplicate_source_ids": duplicates})
        if duplicates:
            warnings.append("duplicate source IDs were disambiguated with ~N suffixes; no paragraphs were removed")
        return paras, info, errors, warnings

    pdf_candidates = [f for f in files if f["lower"].endswith(".pdf")]
    if explicit:
        pdf_candidates = [f for f in pdf_candidates if f["relative_path"] == explicit or f["name"] == explicit]
    pdf_candidates.sort(key=lambda f: (-_source_priority(f), f["relative_path"]))
    if pdf_candidates:
        selected = pdf_candidates[0]
        info["candidates_not_selected"].extend(f["relative_path"] for f in pdf_candidates[1:])
        txt = os.path.join(work_dir, "extracted.txt")
        tool = shutil.which("pdftotext")
        raw = ""
        if not tool:
            errors.append("pdftotext was not found on PATH")
        else:
            try:
                completed = subprocess.run([tool, "-layout", selected["path"], txt],
                                           check=True, capture_output=True, timeout=120)
                raw = _read(txt)
                info["extraction_method"] = "pdftotext -layout"
                if completed.stderr:
                    warnings.append(completed.stderr.decode("utf-8", "replace").strip())
            except Exception as exc:
                errors.append("PDF text extraction failed: %s: %s" % (type(exc).__name__, exc))
        if not raw.strip():
            ocr_path = os.path.join(work_dir, "ocr.txt")
            raw = _read(ocr_path)
            if raw.strip():
                info["extraction_method"] = "agent-supplied /app/work/ocr.txt"
                warnings.append("OCR text was supplied; OCR fidelity requires human verification")
        if raw.strip():
            paras, duplicates = _finalize_paragraphs(paragraphs_from_plain(
                raw, selected["path"], selected["relative_path"], paged=True))
            info.update({"selected": selected["path"], "selected_relative": selected["relative_path"],
                         "duplicate_source_ids": duplicates})
            return paras, info, errors, warnings
        info.update({"selected": selected["path"], "selected_relative": selected["relative_path"]})
        return [], info, errors or ["PDF produced no text layer"], warnings

    text_candidates = [f for f in files if f["lower"].endswith((".txt", ".md"))
                       and f["lower"] not in RESERVED_TEXT]
    if explicit:
        text_candidates = [f for f in text_candidates if f["relative_path"] == explicit or f["name"] == explicit]
    text_candidates.sort(key=lambda f: (-_source_priority(f), f["relative_path"]))
    if text_candidates:
        selected = text_candidates[0]
        raw = _read(selected["path"])
        if raw.strip():
            paras, duplicates = _finalize_paragraphs(paragraphs_from_plain(
                raw, selected["path"], selected["relative_path"], paged="\f" in raw))
            info.update({"selected": selected["path"], "selected_relative": selected["relative_path"],
                         "extraction_method": "plain_text", "duplicate_source_ids": duplicates,
                         "candidates_not_selected": [f["relative_path"] for f in text_candidates[1:]]})
            return paras, info, errors, warnings
        errors.append("selected text source is empty: %s" % selected["relative_path"])

    if isinstance(case, dict):
        for key in ("paper", "document", "material"):
            value = case.get(key)
            if isinstance(value, (dict, list)):
                raw = parse_structured(value, "case.json#%s" % key, "case.json#%s" % key)
                if raw:
                    paras, duplicates = _finalize_paragraphs(raw)
                    info.update({"selected": "case.json#%s" % key, "extraction_method": "inline_case_material",
                                 "duplicate_source_ids": duplicates})
                    warnings.append("source was embedded in case.json; task instructions were not treated as paper text")
                    return paras, info, errors, warnings
            elif isinstance(value, str) and "\n" in value:
                paras, duplicates = _finalize_paragraphs(paragraphs_from_plain(
                    value, "case.json#%s" % key, "case.json#%s" % key))
                info.update({"selected": "case.json#%s" % key, "extraction_method": "inline_case_material",
                             "duplicate_source_ids": duplicates})
                return paras, info, errors, warnings

    errors.append("no source material detected (task.md and case metadata are excluded)")
    return [], info, errors, warnings


def load_paras(files, work_dir):
    """Backward-compatible helper returning only paragraphs."""
    if isinstance(files, dict):
        converted = []
        for name, path in files.items():
            converted.append({"name": os.path.basename(path), "lower": name.lower(),
                              "path": path, "relative_path": os.path.basename(path)})
        files = converted
    return load_source(files, work_dir)[0]


FORMULA_PATTERNS = [
    re.compile(r"\\begin\{(equation|align|gather|multline|eqnarray)(\*?)\}.*?\\end\{\1\2\}", re.S),
    re.compile(r"\$\$.*?\$\$", re.S),
    re.compile(r"\$[^$\n]+\$"),
    re.compile(r"\\\(.*?\\\)", re.S),
    re.compile(r"\\\[.*?\\\]", re.S),
    re.compile(r"(?<![\w$])(?:[A-Za-zΑ-Ωα-ω](?:_[A-Za-z0-9{][\w{}-]*)?|\\[A-Za-z]+)\s*=\s*(?:[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?|[A-Za-z\\][\w{}^_+*/-]*)")
]


def split_sentences(text, paragraph_id="p"):
    """Stable source sentence IDs with exact character offsets and hashes."""
    if not text:
        return []
    protected = [False] * len(text)
    for pattern in FORMULA_PATTERNS:
        for match in pattern.finditer(text):
            for pos in range(match.start(), match.end()):
                protected[pos] = True
    spans = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        boundary = False
        if char in "。！？!?":
            boundary = True
        elif char == "." and not protected[index]:
            previous = text[index - 1] if index else ""
            following = text[index + 1] if index + 1 < length else ""
            prefix = text[max(0, index - 30):index + 1]
            abbreviation = re.search(r"(?:Fig|Figs|Eq|Eqs|Ref|Refs|et al|e\.g|i\.e|cf|vs|Dr|Prof|St|No|Sec|approx)\.$", prefix, re.I)
            initial = re.search(r"\b[A-Z]\.$", prefix)
            ellipsis = previous == "." or following == "."
            if not (previous.isdigit() and following.isdigit()) and not abbreviation and not initial and not ellipsis:
                if not following or following.isspace():
                    boundary = True
        if boundary:
            end = index + 1
            while end < length and text[end] in "'\"”’)]}":
                end += 1
            spans.append((start, end))
            start = end
            index = end
            continue
        index += 1
    if start < length or not spans:
        spans.append((start, length))
    sentences = []
    for start, end in spans:
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start >= end:
            continue
        sentence_text = text[start:end]
        sentence_id = "%s.s%02d" % (paragraph_id, len(sentences) + 1)
        sentences.append({
            "sentence_id": sentence_id,
            "text": sentence_text,
            "char_start": start,
            "char_end": end,
            "source_sha256": hashlib.sha256(sentence_text.encode("utf-8")).hexdigest(),
        })
    return sentences


def find_first_seen(paras, term):
    for paragraph in paras:
        if term_occurrences(paragraph["text"], term):
            return paragraph["paragraph_id"]
    return ""


def term_occurrences(text, term):
    if not term.strip():
        return []
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(term.strip()) + r"(?![A-Za-z0-9_])"
    return list(re.finditer(pattern, text, re.I))


def extract_terms(paras):
    """Deterministic candidates; only non-empty agent/glossary targets are locked."""
    terms = {}

    def add(source, origin="auto"):
        source = re.sub(r"\s+", " ", source or "").strip(" ,;:.()")
        if not source or len(source) > 100:
            return
        key = source.casefold()
        if key not in terms:
            terms[key] = {"source": source, "target": "", "first_seen": find_first_seen(paras, source),
                          "origin": origin, "lock_status": "candidate", "forbidden": []}

    all_text = "\n".join(p["text"] for p in paras)
    acronym = re.compile(r"\b([A-Z][A-Za-z0-9-]*(?:\s+[A-Za-z][A-Za-z0-9-]*){0,5})\s*\(([A-Z][A-Z0-9-]{1,15})\)")
    for match in acronym.finditer(all_text):
        add(match.group(1))
        add(match.group(2))
    capitalized = Counter(m.group(0) for m in re.finditer(
        r"\b[A-Z][a-z0-9-]+(?:[ \-][A-Z][a-z0-9-]+){1,4}\b", all_text))
    for term, count in capitalized.items():
        if count >= 2:
            add(term)
    stop = {"the", "a", "an", "and", "or", "of", "in", "on", "to", "for", "with", "that",
            "this", "these", "those", "are", "is", "was", "were", "be", "been", "from", "by",
            "their", "its", "our", "we", "has", "have", "had", "as", "at", "into", "using"}
    lowercase = Counter()
    for match in re.finditer(r"\b[a-z][a-z-]+(?:\s+[a-z][a-z-]+){1,3}\b", all_text):
        term = match.group(0).lower()
        words = re.split(r"[\s-]+", term)
        if words[0] in stop or words[-1] in stop or all(word in stop for word in words):
            continue
        lowercase[term] += 1
    ranked = sorted(lowercase.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    for term, count in ranked[:80]:
        if count >= 3:
            add(term)
    return list(terms.values())


def load_glossary(files, case):
    entries = []
    errors = []
    if isinstance(case, dict):
        for key in ("terminology", "glossary"):
            if isinstance(case.get(key), list):
                entries.extend(case[key])
    for record in files:
        if record["lower"] in ("glossary.json", "terminology.json"):
            data, error = _loadj_detailed(record["path"])
            if error:
                errors.append(error)
            elif isinstance(data, list):
                entries.extend(data)
            elif isinstance(data, dict) and isinstance(data.get("terminology"), list):
                entries.extend(data["terminology"])
        elif record["lower"] in ("glossary.csv", "terminology.csv"):
            try:
                with open(record["path"], "r", encoding="utf-8-sig", newline="") as handle:
                    entries.extend(list(csv.DictReader(handle)))
            except Exception as exc:
                errors.append("glossary CSV failed: %s" % exc)
    return entries, errors


def merge_terms(candidates, supplied):
    by_key = {t["source"].casefold(): copy.deepcopy(t) for t in candidates}
    errors = []
    seen_supplied = {}
    for item in supplied:
        if not isinstance(item, dict) or not str(item.get("source") or "").strip():
            errors.append("ignored malformed terminology entry without source")
            continue
        source = re.sub(r"\s+", " ", str(item["source"])).strip()
        key = source.casefold()
        target = str(item.get("target") or "").strip()
        if key in seen_supplied and seen_supplied[key] != target:
            errors.append("conflicting locked targets for terminology source: %s" % source)
        seen_supplied[key] = target
        if key not in by_key:
            by_key[key] = {"source": source, "target": target, "first_seen": "",
                           "origin": "supplied", "forbidden": []}
        entry = by_key[key]
        entry.update({k: copy.deepcopy(v) for k, v in item.items() if k not in ("source", "target")})
        entry["source"] = source
        entry["target"] = target
        entry["origin"] = "supplied"
        entry["lock_status"] = "locked" if target else "unresolved"
        forbidden = entry.get("forbidden") or entry.get("avoid") or []
        if isinstance(forbidden, str):
            forbidden = [forbidden]
        entry["forbidden"] = [str(v) for v in forbidden if str(v).strip()]
    for entry in by_key.values():
        entry.setdefault("target", "")
        entry.setdefault("forbidden", [])
        entry.setdefault("lock_status", "candidate")
        if not entry.get("first_seen"):
            entry["first_seen"] = ""
    return list(by_key.values()), errors


NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.])[+-]?(?:\d+(?:[.,]\d+)+|\d+|\d*\.\d+)(?:[eE][+-]?\d+)?(?![A-Za-z0-9_])")
RANGE_NUMBER = r"[+-]?(?:\d+(?:[.,]\d+)+|\d+|\d*\.\d+)"
RANGE_RE = re.compile(r"(?<![A-Za-z0-9_.])(" + RANGE_NUMBER + r")\s*(?:–|—|~|～|至|到|\bto\b|-)\s*(" + RANGE_NUMBER + r")(?![A-Za-z0-9_])", re.I)
UNIT_WORDS = [
    "mol/L", "mmol/L", "µmol/L", "μmol/L", "wt%", "vol%", "at%", "kPa", "MPa", "GPa",
    "kHz", "MHz", "GHz", "kJ", "kW", "mL", "µL", "μL", "mmol", "µmol", "μmol",
    "°C", "°F", "µm", "μm", "nm", "mm", "cm", "km", "mg", "µg", "μg", "ms", "µs", "μs",
    "min", "rpm", "bar", "dB", "Hz", "Pa", "mV", "mA", "kg", "mol", "mM", "µM", "μM",
    "%", "m", "g", "s", "h", "N", "J", "W", "V", "A", "C", "K", "L", "M",
]
UNIT_RE = re.compile(r"(?<![A-Za-z_])(?:" + "|".join(re.escape(u) for u in UNIT_WORDS) + r")(?![A-Za-z0-9_])")
CITATION_PATTERNS = [
    re.compile(r"\[\s*\d+(?:\s*[-–—,;]\s*\d+)*\s*\]"),
    re.compile(r"\([A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+(?:\s+(?:et al\.|and|&|[A-Z][A-Za-z'’\-]+)){0,5},\s*\d{4}[a-z]?(?:;[^)]*)?\)"),
    re.compile(r"\b[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+(?:\s+(?:et al\.|and|&|[A-Z][A-Za-z'’\-]+)){0,5}\s*\(\d{4}[a-z]?\)"),
]
REFERENCE_RE = re.compile(
    r"\b(Supplementary\s+Fig(?:ure)?\.?|Figs?\.?|Figures?|Tables?|Tab\.|Equations?|Eqs?\.?|Schemes?|图|表|式)\s*"
    r"(?:No\.\s*)?\(?\s*([A-Z]?\d+(?:\.\d+)*(?:\([a-z]\)|[a-z])?)\s*\)?", re.I)


def _normalize_token(category, token):
    token = re.sub(r"\s+", " ", token.strip())
    if category == "units":
        return token.replace("μ", "µ")
    return token


def _reference_token(match):
    label = match.group(1).lower()
    number = match.group(2).upper()
    if "fig" in label or label == "图":
        kind = "figure"
    elif "tab" in label or label == "表":
        kind = "table"
    elif "eq" in label or label == "式":
        kind = "equation"
    else:
        kind = "scheme"
    return "%s:%s" % (kind, number)


def cue_events(text, kind):
    """Ordered, non-overlapping cross-language cue inventory (not a proof of scope)."""
    definitions = {
        "negation": [
            ("no_significant_difference", r"\bno\s+significant\s+difference\b|无显著差异|没有显著差异|差异不显著"),
            ("not_all", r"\bnot\s+all\b|并非所有|不全是|不是所有"),
            ("not_necessarily", r"\bnot\s+necessarily\b|不一定|未必"),
            ("neither_nor", r"\bneither\b|\bnor\b|既不|也不"),
            ("negation", r"\b(?:not|no|none|never|without|cannot|can't|won't|don't|doesn't|didn't|isn't|aren't|wasn't|weren't|lack(?:s|ed)?|absence)\b|不|没有|无|未|并非|不能|不可|毫无|缺乏"),
        ],
        "qualifiers": [
            ("at_least", r"\bat\s+least\b|至少|不少于"),
            ("at_most", r"\bat\s+most\b|\bup\s+to\b|至多|最多|不超过"),
            ("approximation", r"\b(?:approximately|approx\.|about|around|roughly|nearly|almost|circa|ca\.)\b|约|大约|近|差不多"),
            ("hedge", r"\b(?:may|might|could|possibly|probably|likely|unlikely|suggests?|appears?|seems?|potentially)\b|可能|或许|大概|似乎|表明|提示"),
            ("only", r"\b(?:only|solely|merely|just|exclusively)\b|仅|只|仅仅|唯一"),
            ("universal", r"\b(?:all|each|every|any)\b|所有|全部|每|任一|任何"),
            ("existential", r"\b(?:some|several|few|many|most|certain)\b|一些|若干|少数|许多|大多数|某些"),
            ("comparison", r"\b(?:more than|less than|greater than|lower than|higher than|significant|significantly|slightly|markedly)\b|高于|低于|大于|小于|显著|略微|明显"),
            ("exception", r"\b(?:except|apart from|other than)\b|除了|除外|除非"),
        ],
        "relations": [
            ("concession", r"\b(?:although|though|even though|despite|in spite of|however|nevertheless|nonetheless|yet|whereas|but)\b|尽管|虽然|然而|但是|但|不过|即使"),
            ("cause", r"\b(?:because|due to|therefore|thus|hence|consequently|since|so that|leading to|results? in|caused by)\b|因为|由于|因此|所以|从而|导致|致使|故"),
            ("condition", r"\b(?:if|unless|provided that|providing that|only if|whenever)\b|如果|若|除非|条件是|仅当|只要"),
        ],
    }
    occupied = []
    events = []
    for canonical, pattern in definitions[kind]:
        for match in re.finditer(pattern, text, re.I):
            if any(match.start() < end and match.end() > start for start, end in occupied):
                continue
            occupied.append((match.start(), match.end()))
            events.append({"canonical": canonical, "text": match.group(0), "start": match.start()})
    if kind == "relations":
        # Chinese commonly marks one concession with a paired 尽管/虽然 … 但/然而.
        # Count that pair once rather than reporting the second half as a new relation.
        leads = [event for event in events if event["canonical"] == "concession" and event["text"] in ("尽管", "虽然")]
        trailing = [event for event in events if event["canonical"] == "concession" and event["text"] in ("但", "但是", "然而", "不过")]
        remove = set()
        for lead in leads:
            partner = next((event for event in trailing if event["start"] > lead["start"] and id(event) not in remove), None)
            if partner is not None:
                remove.add(id(partner))
        events = [event for event in events if id(event) not in remove]
    return events


PRONOUN_RE = re.compile(r"\b(?:it|its|they|them|their|this|these|those|which|who)\b", re.I)


def token_inventory(text):
    formulas = [_normalize_token("formulas", m.group(0)) for pattern in FORMULA_PATTERNS for m in pattern.finditer(text)]
    numbers = []
    for match in NUMBER_RE.finditer(text):
        token = match.group(0)
        if token.startswith(("+", "-")):
            before = text[:match.start()].rstrip()
            if before and (before[-1].isdigit() or before[-1] in ")]}"):
                token = token[1:]
        numbers.append(token)
    numbers.extend("range:%s:%s" % (m.group(1), m.group(2)) for m in RANGE_RE.finditer(text))
    units = [_normalize_token("units", m.group(0)) for m in UNIT_RE.finditer(text)]
    citations = [_normalize_token("citations", m.group(0)) for pattern in CITATION_PATTERNS for m in pattern.finditer(text)]
    references = [_reference_token(m) for m in REFERENCE_RE.finditer(text)]
    return {
        "numbers": numbers,
        "units": units,
        "formulas": formulas,
        "citations": citations,
        "references": references,
    }


def extract_tokens(text):
    """Backward-compatible flattened preservation inventory."""
    inventory = token_inventory(text)
    return [token for category in ("numbers", "units", "formulas", "citations", "references")
            for token in inventory[category]]


def _counter_delta(source, target):
    source_counter = Counter(source)
    target_counter = Counter(target)
    missing = list((source_counter - target_counter).elements())
    extra = list((target_counter - source_counter).elements())
    return missing, extra


def verify_segment(source, translation):
    """Bidirectional checks: omissions and additions are both failures."""
    checks = {}
    source_inventory = token_inventory(source)
    target_inventory = token_inventory(translation or "")
    missing_all = []
    extra_all = []
    for category in ("numbers", "units", "formulas", "citations", "references"):
        missing, extra = _counter_delta(source_inventory[category], target_inventory[category])
        key = "figure_table_refs_ok" if category == "references" else category + "_ok"
        checks[key] = {
            "ok": None if not translation else not missing and not extra,
            "source": source_inventory[category], "translation": target_inventory[category],
            "missing": missing, "extra": extra,
        }
        missing_all.extend(missing)
        extra_all.extend(extra)
    for category in ("negation", "qualifiers", "relations"):
        source_events = cue_events(source, category)
        target_events = cue_events(translation or "", category)
        source_cues = [event["canonical"] for event in source_events]
        target_cues = [event["canonical"] for event in target_events]
        missing, extra = _counter_delta(source_cues, target_cues)
        checks[category + "_ok"] = {
            "ok": None if not translation else not missing and not extra,
            "source": source_events, "translation": target_events,
            "missing": missing, "extra": extra,
            "method": "cross-language cue multiset; scope/direction requires semantic review",
        }
        missing_all.extend(missing)
        extra_all.extend(extra)
    pronouns = [m.group(0) for m in PRONOUN_RE.finditer(source)]
    manual = []
    if checks["negation_ok"]["source"] or checks["negation_ok"]["translation"]:
        manual.append("negation_scope")
    if checks["qualifiers_ok"]["source"] or checks["qualifiers_ok"]["translation"]:
        manual.append("qualifiers")
    if checks["relations_ok"]["source"] or checks["relations_ok"]["translation"]:
        manual.append("relations")
    if pronouns:
        manual.append("pronouns")
    flat = {key: value["ok"] for key, value in checks.items()}
    flat.update({
        "checks": checks,
        "missing_tokens": missing_all,
        "extra_tokens": extra_all,
        "pronoun_cues": pronouns,
        "manual_required": manual,
        "status": "not_run" if not translation else "passed",
    })
    if translation:
        flat["status"] = "passed" if all(value["ok"] is not False for value in checks.values()) else "failed"
    return flat


def _translation_items(annotations):
    value = annotations.get("translations", [])
    if isinstance(value, dict):
        return [dict(v, paragraph_id=k) if isinstance(v, dict) else {"paragraph_id": k, "translation": v}
                for k, v in value.items()]
    return value if isinstance(value, list) else []


def index_annotations(annotations, paragraphs):
    valid_ids = {p["paragraph_id"] for p in paragraphs}
    translations = {}
    duplicate_ids = []
    orphan_ids = []
    errors = []
    for item in _translation_items(annotations):
        if not isinstance(item, dict) or item.get("paragraph_id") is None:
            errors.append("translation annotation without paragraph_id was ignored")
            continue
        pid = str(item["paragraph_id"])
        if pid in translations or pid in duplicate_ids:
            if pid not in duplicate_ids:
                duplicate_ids.append(pid)
            continue
        translations[pid] = item
        if pid not in valid_ids:
            orphan_ids.append(pid)
    for pid in duplicate_ids:
        translations.pop(pid, None)
    return translations, duplicate_ids, sorted(set(orphan_ids)), errors


def _sentence_index(item, paragraph):
    valid = {s["sentence_id"] for s in paragraph["sentences"]}
    result = {}
    duplicates = []
    orphans = []
    raw = item.get("sentences", []) if isinstance(item, dict) else []
    if isinstance(raw, dict):
        raw = [{"sentence_id": key, "translation": value} for key, value in raw.items()]
    if not isinstance(raw, list):
        raw = []
    for sentence in raw:
        if not isinstance(sentence, dict):
            continue
        sid = str(sentence.get("sentence_id") or "")
        if not sid:
            continue
        if not sid.startswith(paragraph["paragraph_id"] + "."):
            candidate = paragraph["paragraph_id"] + "." + sid
            if candidate in valid:
                sid = candidate
        if sid in result and sid not in duplicates:
            duplicates.append(sid)
        result[sid] = str(sentence.get("translation") or "")
        if sid not in valid:
            orphans.append(sid)
    for sid in duplicates:
        result.pop(sid, None)
    return result, duplicates, orphans


def _semantic_value(item, key):
    checks = item.get("semantic_checks") or {} if isinstance(item, dict) else {}
    if not isinstance(checks, dict):
        return None
    value = checks.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("preserved", "ok", "pass", "yes"):
        return True
    if isinstance(value, str) and value.lower() in ("failed", "wrong", "no"):
        return False
    return None


def build_segments(paragraphs, annotations, annotation_index):
    segments = []
    sentence_issues = []
    for paragraph in paragraphs:
        pid = paragraph["paragraph_id"]
        item = annotation_index.get(pid, {})
        translation = str(item.get("translation") or "") if isinstance(item, dict) else ""
        supplied_translation = translation
        sentence_map, duplicate_sentences, orphan_sentences = _sentence_index(item, paragraph)
        for sid in duplicate_sentences:
            sentence_issues.append({"paragraph_id": pid, "sentence_id": sid, "issue": "duplicate_sentence_annotation"})
        for sid in orphan_sentences:
            sentence_issues.append({"paragraph_id": pid, "sentence_id": sid, "issue": "orphan_sentence_annotation"})
        source_sentences = paragraph["sentences"]
        explicit_complete = bool(source_sentences) and all(sid in sentence_map for sid in [s["sentence_id"] for s in source_sentences])
        if not translation and explicit_complete:
            translation = "\n".join(sentence_map[s["sentence_id"]] for s in source_sentences)
        if not translation.strip():
            translation = ""
        paragraph_sentence_mismatch = False
        if supplied_translation.strip() and explicit_complete:
            joined = "\n".join(sentence_map[s["sentence_id"]] for s in source_sentences)
            if all(sentence_map[s["sentence_id"]].strip() for s in source_sentences):
                normalize = lambda value: re.sub(r"\s+", "", value)
                paragraph_sentence_mismatch = normalize(supplied_translation) != normalize(joined)
                if paragraph_sentence_mismatch:
                    sentence_issues.append({"paragraph_id": pid, "sentence_id": "",
                                            "issue": "paragraph_sentence_translation_mismatch"})
        aligned = []
        method = "none"
        alignment_ok = False
        if translation and source_sentences:
            if explicit_complete:
                method = "explicit_sentence_ids"
                aligned = [sentence_map[s["sentence_id"]] for s in source_sentences]
                alignment_ok = all(text.strip() for text in aligned) and not duplicate_sentences and not orphan_sentences
            elif not sentence_map and len(source_sentences) == 1:
                method = "single_sentence"
                aligned = [translation]
                alignment_ok = True
            elif not sentence_map:
                target_sentences = split_sentences(translation, "target")
                if len(target_sentences) == len(source_sentences):
                    method = "ordinal_inferred_from_sentence_counts"
                    aligned = [s["text"] for s in target_sentences]
                    alignment_ok = True
                else:
                    method = "paragraph_only_count_mismatch"
                    aligned = [""] * len(source_sentences)
            else:
                method = "partial_explicit_sentence_ids"
                aligned = [sentence_map.get(s["sentence_id"], "") for s in source_sentences]
        elif not source_sentences:
            method = "no_source_sentence"
        sentence_records = []
        for position, source_sentence in enumerate(source_sentences):
            target = aligned[position] if position < len(aligned) else ""
            verification = verify_segment(source_sentence["text"], target) if target else verify_segment(source_sentence["text"], "")
            sentence_records.append({
                "sentence_id": source_sentence["sentence_id"],
                "source": source_sentence["text"],
                "translation": target,
                "char_start": source_sentence["char_start"],
                "char_end": source_sentence["char_end"],
                "source_sha256": source_sentence["source_sha256"],
                "verification": verification,
            })
        rationale = str(item.get("translation_rationale") or item.get("rationale") or "") if isinstance(item, dict) else ""
        notes = str(item.get("notes") or "") if isinstance(item, dict) else ""
        verification = verify_segment(paragraph["text"], translation)
        verification["sentence_alignment_ok"] = None if not translation else alignment_ok
        verification["sentence_alignment_method"] = method
        verification["rationale_ok"] = None if not translation else bool(rationale.strip())
        verification["manual_review"] = {}
        for key in verification["manual_required"]:
            value = _semantic_value(item, key)
            verification["manual_review"][key] = value
            verification[key + "_ok"] = True if value is True else False if value is False else None
        if not verification["manual_required"]:
            verification["manual_review_ok"] = True if translation else None
        else:
            values = list(verification["manual_review"].values())
            verification["manual_review_ok"] = (False if any(v is False for v in values)
                                                else True if all(v is True for v in values) else None)
        deterministic = [v["ok"] for v in verification["checks"].values()]
        sentence_failed = any(check["ok"] is False for sentence in sentence_records
                              for check in sentence["verification"]["checks"].values())
        failed = any(v is False for v in deterministic) or sentence_failed
        failed = failed or paragraph_sentence_mismatch or bool(duplicate_sentences or orphan_sentences)
        failed = failed or any(verification.get(key + "_ok") is False for key in verification["manual_required"])
        pending = bool(translation) and (not alignment_ok or not rationale.strip() or
                    any(verification["manual_review"].get(key) is None for key in verification["manual_required"]))
        verification["status"] = "not_run" if not translation else "failed" if failed else "pending" if pending else "passed"
        segments.append({
            "para_id": pid,
            "paragraph_id": pid,
            "source": paragraph["text"],
            "translation": translation,
            "source_anchor": paragraph["source_anchor"],
            "kind": paragraph.get("kind") or "body",
            "page": paragraph.get("page"),
            "section": paragraph.get("section") or "",
            "sentences": sentence_records,
            "sentence_alignment": {"ok": None if not translation else alignment_ok, "method": method},
            "translation_rationale": rationale,
            "notes": notes,
            "verification": verification,
        })
    return segments, sentence_issues


def verify_terminology(terms, segments):
    occurrences = []
    violations = []
    by_kind = {}
    for term in terms:
        source = term.get("source", "")
        target = str(term.get("target") or "").strip()
        locked = term.get("lock_status") == "locked" and bool(target)
        unresolved = term.get("lock_status") == "unresolved"
        for segment in segments:
            units = []
            if segment["sentence_alignment"]["ok"]:
                units = [(s["sentence_id"], s["source"], s["translation"]) for s in segment["sentences"]]
            else:
                units = [(None, segment["source"], segment["translation"])]
            for sentence_id, source_text, target_text in units:
                matches = term_occurrences(source_text, source)
                if not matches:
                    continue
                kind = segment["kind"]
                by_kind.setdefault(kind, {"occurrences": 0, "verified": 0, "failed": 0})
                by_kind[kind]["occurrences"] += len(matches)
                target_count = target_text.count(target) if target_text and target else 0
                found = bool(target_text) and bool(target) and target_count >= len(matches)
                record = {"source": source, "expected_target": target, "para_id": segment["para_id"],
                          "sentence_id": sentence_id, "kind": kind, "occurrences": len(matches),
                          "target_occurrences": target_count, "target_found": found if locked else None}
                occurrences.append(record)
                if unresolved:
                    by_kind[kind]["failed"] += len(matches)
                    violations.append(dict(record, issue="locked term has no target rendering"))
                elif locked and not found:
                    by_kind[kind]["failed"] += len(matches)
                    violations.append(dict(record, issue="required target rendering absent in this aligned source unit"))
                elif locked:
                    by_kind[kind]["verified"] += len(matches)
            if locked:
                for forbidden in term.get("forbidden", []):
                    if forbidden and forbidden in segment["translation"]:
                        violations.append({"source": source, "expected_target": target, "para_id": segment["para_id"],
                                           "sentence_id": None, "kind": segment["kind"],
                                           "issue": "forbidden alternative rendering present: %s" % forbidden})
    for segment in segments:
        related = [v for v in violations if v["para_id"] == segment["para_id"]]
        segment["verification"]["terminology_ok"] = False if related else True
        if related and segment["translation"]:
            segment["verification"]["status"] = "failed"
    return {"ok": not violations, "occurrences": occurrences, "violations": violations, "by_kind": by_kind}


def source_fingerprint(paragraphs):
    digest = hashlib.sha256()
    for paragraph in paragraphs:
        digest.update(paragraph["paragraph_id"].encode("utf-8"))
        digest.update(b"\0")
        digest.update(paragraph["text"].encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _issue(check, reason, para_id=None, sentence_id=None, pending=False, **details):
    value = {"check": check, "reason": reason, "para_id": para_id, "sentence_id": sentence_id,
             "severity": "pending" if pending else "error"}
    value.update(details)
    return value


def collect_issues(segments, coverage, term_check, sentence_issues, source_errors, contract_missing, unclear):
    issues = []
    for error in source_errors:
        low = error.lower()
        check = ("annotations" if "annotation" in low else
                 "case" if "case.json" in low else
                 "terminology" if "terminolog" in low or "glossary" in low else "source")
        issues.append(_issue(check, error))
    for pid in coverage["duplicate_annotation_ids"]:
        issues.append(_issue("coverage", "duplicate paragraph annotations are ambiguous; neither value was applied", pid))
    for pid in coverage["orphan_annotation_ids"]:
        issues.append(_issue("coverage", "annotation does not match any source paragraph anchor", pid))
    for item in sentence_issues:
        issues.append(_issue("coverage", item["issue"].replace("_", " "), item["paragraph_id"], item["sentence_id"]))
    for pid in coverage["untranslated_segments"]:
        issues.append(_issue("coverage", "source paragraph or one of its sentences has no translation", pid))
    for violation in term_check["violations"]:
        issues.append(_issue("terminology", violation["issue"], violation["para_id"], violation.get("sentence_id"),
                             source_term=violation.get("source"), expected_target=violation.get("expected_target")))
    for segment in segments:
        pid = segment["para_id"]
        verification = segment["verification"]
        for name, check in verification["checks"].items():
            if check["ok"] is False:
                issues.append(_issue(name, "bidirectional preservation mismatch", pid,
                                     missing=check["missing"], extra=check["extra"]))
        if verification.get("sentence_alignment_ok") is False:
            issues.append(_issue("sentence_alignment", "supply every stable sentence_id; no text was discarded", pid,
                                 pending=True, method=verification.get("sentence_alignment_method")))
        if verification.get("rationale_ok") is False:
            issues.append(_issue("translation_rationale", "translation rationale is required for auditability", pid, pending=True))
        for key, value in verification.get("manual_review", {}).items():
            if value is False:
                issues.append(_issue(key, "agent semantic review reported failure", pid))
            elif value is None:
                issues.append(_issue(key, "semantic scope/direction review is required for detected cues", pid, pending=True))
        if segment["sentence_alignment"]["ok"]:
            for sentence in segment["sentences"]:
                for name, check in sentence["verification"]["checks"].items():
                    if check["ok"] is False:
                        issues.append(_issue(name, "sentence-level bidirectional preservation mismatch", pid,
                                             sentence["sentence_id"], missing=check["missing"], extra=check["extra"]))
    for item in unclear:
        issues.append(_issue("unclear", item.get("note", "unclear source or translation"), item.get("para_id") or None,
                             item.get("sentence_id") or None, pending=True))
    for path in contract_missing:
        issues.append(_issue("output_contract", "no honest value mapping is known for required contract field: %s" % path,
                             pending=True, contract_path=path))
    return issues


def _contract_key(key):
    return re.sub(r"[^a-z0-9]", "", key.lower())


def materialize_contract(template, payload, path=""):
    """Populate every known nested output_contract field; report unknown leaves."""
    missing = []

    def lookup(key, original, current_path):
        norm = _contract_key(key)
        aliases = {
            "caseid": "case_id", "inputid": "case_id", "status": "status", "runstatus": "status",
            "executionstatus": "status", "statusreason": "status_reasons", "statusreasons": "status_reasons",
            "sources": "sources", "sourceinfo": "sources", "sourcefiles": "sources", "inputfiles": "sources",
            "uncertainty": "uncertainty", "uncertainties": "uncertainty", "limitations": "uncertainty",
            "warnings": "uncertainty", "changelog": "change_log", "changes": "change_log",
            "changerecords": "change_log", "terminology": "terminology", "terms": "terminology",
            "glossary": "terminology", "termtable": "terminology", "segments": "segments",
            "paragraphs": "segments", "translations": "segments", "bilingualparagraphs": "segments",
            "translationunits": "segments", "verification": "verification", "qualitychecks": "verification",
            "checks": "verification", "qa": "verification", "untranslated": "untranslated_segments",
            "untranslatedsegments": "untranslated_segments", "unclear": "unclear", "unresolved": "unclear",
            "evidence": "evidence", "sourcelocations": "evidence", "anchors": "evidence",
            "stats": "stats", "statistics": "stats", "metrics": "stats", "coverage": "coverage",
            "paragraphcoverage": "coverage", "reviewqueue": "review_queue", "failedchecks": "failed_checks",
            "pendingchecks": "pending_checks", "manualreview": "review_queue", "outputfiles": "output_files",
            "artifacts": "output_files", "deliverables": "output_files", "runtime": "runtime",
            "runtimecommand": "runtime", "command": "runtime", "errors": "status_reasons",
            "sourcefingerprint": "source_fingerprint", "editableoutput": "editable_output",
            "editableartifact": "editable_output", "bilingualfile": "editable_output",
            "markdownfile": "markdown_file", "csvfile": "csv_file", "translationfile": "translation_file",
            "resultfile": "result_file", "sourcelanguage": "source_language", "targetlanguage": "target_language",
            "schema": "schema", "paragraphcount": "paragraph_count", "translatedcount": "translated_count",
            "untranslatedcount": "untranslated_count", "termcount": "term_count",
            "success": "success", "complete": "success",
        }
        if norm in ("translation", "bilingual", "bilingualtranslation", "bilingualresult", "mainresult", "answer", "result"):
            if isinstance(original, dict):
                return False, None
            return True, copy.deepcopy(payload["segments"])
        if norm == "source":
            return True, payload["sources"].get("selected")
        if norm in ("notes", "message", "summary"):
            return True, "; ".join(payload["status_reasons"]) if payload["status_reasons"] else "All required checks passed"
        if norm not in aliases:
            return False, None
        target = aliases[norm]
        if target == "runtime":
            if norm == "runtimecommand" or not isinstance(original, dict):
                return True, payload["runtime"]["command"]
            return True, copy.deepcopy(payload["runtime"])
        if target == "output_files":
            if isinstance(original, list):
                return True, sorted(payload["output_files"].values())
            return True, copy.deepcopy(payload["output_files"])
        if target == "sources":
            if isinstance(original, list):
                selected = payload["sources"].get("selected")
                return True, [selected] if selected else []
            if isinstance(original, str):
                return True, payload["sources"].get("selected")
            return True, copy.deepcopy(payload["sources"])
        if target == "editable_output":
            return True, payload["output_files"]["bilingual_md"]
        derived = {
            "paragraph_count": payload["stats"]["paragraphs"],
            "translated_count": payload["stats"]["translated"],
            "untranslated_count": payload["stats"]["untranslated"],
            "term_count": payload["stats"]["terms"],
            "success": payload["status"] == "complete",
        }
        if target in derived:
            return True, derived[target]
        return True, copy.deepcopy(payload[target])

    def walk(node, current_path, key=""):
        found, value = lookup(key, node, current_path) if key else (False, None)
        if found:
            if isinstance(value, dict) and isinstance(node, dict) and key and _contract_key(key) not in ("sources", "runtime"):
                # A contract object may describe a subset of nested fields.
                if node and not set(node).issubset({"type", "description", "required"}):
                    return walk_children(value, node, current_path)
            return value
        if isinstance(node, dict):
            if "properties" in node and isinstance(node["properties"], dict):
                node = node["properties"]
            elif node and set(node).issubset({"type", "description", "required", "items", "enum"}):
                missing.append(current_path)
                return None
            return walk_children(None, node, current_path)
        if isinstance(node, list):
            if not node:
                return []
            # Unknown list exemplars cannot justify inventing records.
            missing.append(current_path)
            return []
        missing.append(current_path)
        return None

    def walk_children(value, node, current_path):
        output = copy.deepcopy(value) if isinstance(value, dict) else {}
        for child_key, child_value in node.items():
            if child_key in ("description", "required", "type", "$schema"):
                if child_key in output:
                    continue
            child_path = current_path + "." + child_key if current_path else child_key
            output[child_key] = walk(child_value, child_path, child_key)
        return output

    result = walk(template, path)
    return result, missing


def _markdown_escape(text):
    return str(text or "").replace("|", "\\|").replace("\n", "<br>")


def write_bilingual(path_md, path_csv, case_id, status, segments):
    lines = [
        "# Bilingual paper translation", "",
        "- Case ID: `%s`" % case_id,
        "- Status: **%s**" % status,
        "- Edit translations here or in `bilingual.csv`; stable IDs and source hashes must remain unchanged.", "",
    ]
    rows = []
    for segment in segments:
        anchor = segment["source_anchor"]
        lines.extend([
            "<a id=\"%s\"></a>" % html.escape(segment["para_id"], quote=True),
            "## `%s` · %s" % (segment["para_id"], segment["kind"]), "",
            "**Source:** `%s`; page: `%s`; section: `%s`; SHA-256: `%s`" % (
                anchor["source_path"], anchor.get("page"), anchor.get("section"), anchor["sha256"]), "",
        ])
        if segment["sentence_alignment"]["ok"]:
            lines.extend(["| Stable sentence anchor | Source | Translation |", "|---|---|---|"])
            for sentence in segment["sentences"]:
                lines.append("| `%s` | %s | %s |" % (sentence["sentence_id"],
                             _markdown_escape(sentence["source"]), _markdown_escape(sentence["translation"])))
                rows.append(_csv_row(segment, sentence["sentence_id"], sentence["source"], sentence["translation"]))
        else:
            lines.extend(["| Stable paragraph anchor | Source | Translation |", "|---|---|---|",
                          "| `%s` | %s | %s |" % (segment["para_id"], _markdown_escape(segment["source"]),
                                                   _markdown_escape(segment["translation"])), "",
                          "**Unaligned source sentence anchors:** " + ", ".join(
                              "`%s`" % s["sentence_id"] for s in segment["sentences"])])
            rows.append(_csv_row(segment, "", segment["source"], segment["translation"]))
        lines.extend(["", "**Translation rationale:** " + (segment["translation_rationale"] or "_Not provided._"),
                      "", "**Verification:** `%s`" % segment["verification"]["status"], ""])
    with open(path_md, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines).rstrip() + "\n")
    fields = ["case_id", "status", "paragraph_id", "sentence_id", "paragraph_anchor", "source_path", "page",
              "section", "kind", "source_sha256", "source", "translation", "alignment_method",
              "translation_rationale", "notes", "verification_status"]
    with open(path_csv, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            row["case_id"] = case_id
            row["status"] = status
            writer.writerow(row)


def _csv_row(segment, sentence_id, source, translation):
    anchor = segment["source_anchor"]
    return {"paragraph_id": segment["para_id"], "sentence_id": sentence_id,
            "paragraph_anchor": json.dumps(anchor, ensure_ascii=False, sort_keys=True),
            "source_path": anchor["source_path"], "page": anchor.get("page"), "section": anchor.get("section"),
            "kind": segment["kind"], "source_sha256": anchor["sha256"], "source": source,
            "translation": translation, "alignment_method": segment["sentence_alignment"]["method"],
            "translation_rationale": segment["translation_rationale"], "notes": segment["notes"],
            "verification_status": segment["verification"]["status"]}


def write_work_ledger(work_dir, paragraphs, terms, fingerprint, command):
    ledger = []
    for index, paragraph in enumerate(paragraphs):
        previous = paragraphs[index - 1] if index else None
        following = paragraphs[index + 1] if index + 1 < len(paragraphs) else None
        ledger.append({
            "paragraph_id": paragraph["paragraph_id"], "source_anchor": paragraph["source_anchor"],
            "kind": paragraph["kind"], "page": paragraph.get("page"), "section": paragraph.get("section"),
            "text": paragraph["text"], "sentences": paragraph["sentences"],
            "previous_paragraph_id": previous["paragraph_id"] if previous else None,
            "previous_sentence_context": previous["sentences"][-1]["text"] if previous and previous["sentences"] else "",
            "next_paragraph_id": following["paragraph_id"] if following else None,
        })
    _write_json(os.path.join(work_dir, "source_paragraphs.json"), {
        "schema": SCHEMA + "/source-ledger", "source_fingerprint": fingerprint,
        "runtime_command": command,
        "terminology_candidates": [{"source": t["source"], "first_seen": t.get("first_seen", "")}
                                   for t in terms if t.get("lock_status") == "candidate"],
        "locked_terminology": [copy.deepcopy(t) for t in terms if t.get("lock_status") != "candidate"],
        "paragraphs": ledger,
    })
    template = {
        "schema": SCHEMA + "/annotations", "source_fingerprint": fingerprint,
        "source_language": "en", "target_language": "zh",
        "terminology": [{"source": t["source"], "target": t.get("target", ""),
                         "first_seen": t.get("first_seen", ""), "forbidden": t.get("forbidden", [])}
                        for t in terms if t.get("lock_status") != "candidate"],
        "terminology_candidates": [{"source": t["source"], "first_seen": t.get("first_seen", "")}
                                   for t in terms if t.get("lock_status") == "candidate"],
        "translations": [{
            "paragraph_id": p["paragraph_id"], "translation": "",
            "sentences": [{"sentence_id": s["sentence_id"], "translation": ""} for s in p["sentences"]],
            "translation_rationale": "",
            "semantic_checks": {"negation_scope": None, "qualifiers": None, "relations": None, "pronouns": None},
            "notes": "",
        } for p in paragraphs],
        "unclear": [],
    }
    _write_json(os.path.join(work_dir, "annotations.template.json"), template)


def _runtime_command(args):
    argv = [os.path.abspath(sys.executable), os.path.abspath(__file__),
            "--input", os.path.abspath(args.input), "--work", os.path.abspath(args.work),
            "--output", os.path.abspath(args.output)]
    if getattr(args, "source_text", None):
        argv.extend(["--source-text", os.path.abspath(args.source_text)])
    if getattr(args, "prepare", False):
        argv.append("--prepare")
    return {"argv": argv, "command": shlex.join(argv), "python": argv[0], "script": argv[1]}


def run_pipeline(args):
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)
    files = discover(args.input)
    case_path = next((f["path"] for f in files if f["lower"] == "case.json"), "")
    case, case_error = _loadj_detailed(case_path) if case_path else ({}, "case.json not found")
    case = case if isinstance(case, dict) else {}
    contract = contract_from(files, case)
    runtime = _runtime_command(args)
    paragraphs, source_info, source_errors, source_warnings = load_source(
        files, args.work, case, getattr(args, "source_text", None))
    fingerprint = source_fingerprint(paragraphs)
    candidates = extract_terms(paragraphs)
    glossary, glossary_errors = load_glossary(files, case)

    annotations = {}
    annotation_errors = []
    if not args.prepare:
        annotation_path = os.path.join(args.work, "annotations.json")
        if os.path.isfile(annotation_path):
            annotations, error = _loadj_detailed(annotation_path)
            if error:
                annotation_errors.append(error)
                annotations = {}
            elif not isinstance(annotations, dict):
                annotation_errors.append("annotations.json must contain a JSON object")
                annotations = {}
        elif paragraphs:
            annotation_errors.append("annotations.json is missing; all source segments remain untranslated")
    else:
        annotation_errors.append("preparation-only run; final annotations were intentionally not applied")
    supplied_terms = glossary + (annotations.get("terminology", []) if isinstance(annotations.get("terminology"), list) else [])
    terms, term_errors = merge_terms(candidates, supplied_terms)
    for term in terms:
        if term.get("lock_status") == "unresolved":
            term_errors.append("supplied terminology target is empty: %s" % term["source"])
        if not term.get("first_seen"):
            term["first_seen"] = find_first_seen(paragraphs, term["source"])
    write_work_ledger(args.work, paragraphs, terms, fingerprint, runtime["command"])

    stale = False
    supplied_fingerprint = annotations.get("source_fingerprint") if isinstance(annotations, dict) else None
    if supplied_fingerprint and supplied_fingerprint != fingerprint:
        stale = True
        annotation_errors.append("annotations source_fingerprint does not match the selected source; translations were not applied")
    annotation_index, duplicate_ids, orphan_ids, index_errors = index_annotations(annotations, paragraphs)
    if stale:
        annotation_index = {}
    segments, sentence_issues = build_segments(paragraphs, annotations, annotation_index)
    term_check = verify_terminology(terms, segments)
    untranslated = [s["para_id"] for s in segments if not s["translation"].strip() or
                    any(not sentence["translation"].strip() for sentence in s["sentences"])]
    output_ids = [s["para_id"] for s in segments]
    source_ids = [p["paragraph_id"] for p in paragraphs]
    coverage = {
        "ok": bool(paragraphs) and source_ids == output_ids and len(output_ids) == len(set(output_ids))
              and not duplicate_ids and not orphan_ids and not sentence_issues and not untranslated,
        "structural_one_to_one": source_ids == output_ids and len(output_ids) == len(set(output_ids)),
        "source_paragraph_ids": source_ids, "output_paragraph_ids": output_ids,
        "source_paragraph_count": len(source_ids), "output_paragraph_count": len(output_ids),
        "missing_output_ids": sorted(set(source_ids) - set(output_ids)),
        "unexpected_output_ids": sorted(set(output_ids) - set(source_ids)),
        "duplicate_source_ids": source_info.get("duplicate_source_ids", []),
        "duplicate_annotation_ids": sorted(duplicate_ids), "orphan_annotation_ids": sorted(orphan_ids),
        "untranslated_segments": untranslated,
        "untranslated_sentences": [sentence["sentence_id"] for segment in segments for sentence in segment["sentences"]
                                   if segment["translation"] and not sentence["translation"].strip()],
    }
    unclear_raw = annotations.get("unclear", []) if isinstance(annotations.get("unclear"), list) else []
    unclear = []
    for item in unclear_raw:
        if isinstance(item, str):
            unclear.append({"para_id": "", "sentence_id": "", "note": item})
        elif isinstance(item, dict):
            unclear.append({"para_id": str(item.get("para_id") or item.get("paragraph_id") or ""),
                            "sentence_id": str(item.get("sentence_id") or ""),
                            "note": str(item.get("note") or item.get("reason") or "unclear")})
    verification_flat = []
    for segment in segments:
        verification_flat.append({"para_id": segment["para_id"], **segment["verification"]})
    stats = {
        "paragraphs": len(paragraphs), "terms": len(terms),
        "locked_terms": sum(t.get("lock_status") == "locked" for t in terms),
        "candidate_terms": sum(t.get("lock_status") == "candidate" for t in terms),
        "translated": len(paragraphs) - len({s["para_id"] for s in segments if not s["translation"].strip()}),
        "fully_translated": len(paragraphs) - len(untranslated), "untranslated": len(untranslated),
        "sentences": sum(len(p["sentences"]) for p in paragraphs),
        "kinds": dict(Counter(p["kind"] for p in paragraphs)),
    }
    errors = source_errors + glossary_errors + annotation_errors + term_errors + index_errors
    if case_error:
        errors.append(case_error)
    output_files = {
        "translation_json": os.path.abspath(os.path.join(args.output, "translation.json")),
        "result_json": os.path.abspath(os.path.join(args.output, "result.json")),
        "bilingual_md": os.path.abspath(os.path.join(args.output, "bilingual.md")),
        "bilingual_csv": os.path.abspath(os.path.join(args.output, "bilingual.csv")),
        "review_queue_json": os.path.abspath(os.path.join(args.output, "review_queue.json")),
    }
    sources = dict(source_info)
    sources.update({"paragraphs": len(paragraphs), "terms": len(terms), "case_json": case_path or None})
    evidence = [{"para_id": s["para_id"], "source_anchor": s["source_anchor"],
                 "sentence_ids": [sentence["sentence_id"] for sentence in s["sentences"]]} for s in segments]
    payload = {
        "schema": SCHEMA, "case_id": case.get("case_id"), "status": "partial",
        "stage": "prepared" if args.prepare else "final",
        "source_language": case.get("source_language") or annotations.get("source_language") or "en",
        "target_language": case.get("target_language") or annotations.get("target_language") or "zh",
        "sources": sources, "source_fingerprint": fingerprint,
        "terminology": terms, "terminology_verification": term_check,
        "segments": segments, "verification": verification_flat,
        "coverage": coverage, "untranslated_segments": untranslated, "unclear": unclear,
        "evidence": evidence, "stats": stats, "output_files": output_files, "runtime": runtime,
        "editable_output": output_files["bilingual_md"], "markdown_file": output_files["bilingual_md"],
        "csv_file": output_files["bilingual_csv"], "translation_file": output_files["translation_json"],
        "result_file": output_files["result_json"], "status_reasons": [], "uncertainty": [],
        "change_log": [], "review_queue": [], "failed_checks": [], "pending_checks": [],
    }
    contract_preview, contract_missing = materialize_contract(contract, payload)
    issues = collect_issues(segments, coverage, term_check, sentence_issues, errors, contract_missing, unclear)
    failed = [issue for issue in issues if issue["severity"] == "error"]
    pending = [issue for issue in issues if issue["severity"] == "pending"]
    status = "complete" if paragraphs and coverage["ok"] and not failed and not pending else "partial"
    reasons = []
    if not paragraphs:
        reasons.append("no translatable source paragraphs were available")
    if untranslated:
        reasons.append("%d/%d paragraphs lack complete translation" % (len(untranslated), len(paragraphs)))
    if failed:
        reasons.append("%d failed checks require correction" % len(failed))
    if pending:
        reasons.append("%d checks require review or contract-field attention" % len(pending))
    if not reasons:
        reasons.append("all coverage, terminology, bidirectional token, sentence alignment, and semantic review checks passed")
    uncertainty = list(dict.fromkeys([w for w in source_warnings if w] +
                   ["%s%s: %s" % (i["para_id"] or "global", "/" + i["sentence_id"] if i.get("sentence_id") else "", i["reason"])
                    for i in pending] +
                   ["%s: %s" % (u["para_id"] or "global", u["note"]) for u in unclear]))
    if stats["candidate_terms"]:
        uncertainty.append("%d automatically extracted terminology candidates remain suggestions, not locked translations" % stats["candidate_terms"])
    payload.update({
        "status": status, "status_reasons": reasons, "uncertainty": uncertainty,
        "change_log": ["selected actual source with task.md excluded",
                       "created %d unique paragraph anchors and %d sentence anchors" % (len(paragraphs), stats["sentences"]),
                       "merged annotations with duplicate/orphan rejection; no last-write-wins overwrite",
                       "checked omissions and additions for numbers, units, formulas, citations, references, negation, qualifiers, and relations",
                       "wrote editable bilingual Markdown and CSV plus review queue"],
        "review_queue": issues, "failed_checks": failed, "pending_checks": pending,
        "unpopulated_contract_fields": contract_missing,
    })
    # Materialize again so nested status/review fields receive the final values.
    contract_result, contract_missing_final = materialize_contract(contract, payload)
    payload["unpopulated_contract_fields"] = contract_missing_final
    export = {key: copy.deepcopy(payload[key]) for key in (
        "schema", "case_id", "status", "stage", "source_language", "target_language", "sources",
        "source_fingerprint", "terminology", "terminology_verification", "segments", "verification",
        "coverage", "untranslated_segments", "unclear", "evidence", "stats", "runtime", "output_files",
        "status_reasons", "uncertainty", "change_log", "review_queue", "failed_checks", "pending_checks")}
    _write_json(output_files["translation_json"], export)
    write_bilingual(output_files["bilingual_md"], output_files["bilingual_csv"], payload["case_id"], status, segments)
    _write_json(output_files["review_queue_json"], {"case_id": payload["case_id"], "status": status,
                                                    "failed_checks": failed, "pending_checks": pending})
    result = contract_preview if isinstance(contract_preview, dict) else {}
    result = _deep_merge(result, contract_result if isinstance(contract_result, dict) else {})
    result.update({key: copy.deepcopy(value) for key, value in payload.items()})
    _write_json(output_files["result_json"], result)
    print(json.dumps({"status": status, "paragraphs": len(paragraphs), "sentences": stats["sentences"],
                      "terms": len(terms), "translated": stats["translated"], "untranslated": len(untranslated),
                      "failed_checks": len(failed), "pending_checks": len(pending),
                      "runtime_command": runtime["command"]}, ensure_ascii=False))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="/input")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--source-text", default=None,
                        help="optional OCR/plain-text override; task.md is rejected")
    parser.add_argument("--prepare", action="store_true",
                        help="write the stable source ledger, annotation template, and honest partial outputs only")
    args = parser.parse_args(argv)
    try:
        return run_pipeline(args)
    except Exception as exc:
        # A deterministic fallback is preferable to a missing result on failure.
        try:
            os.makedirs(args.output, exist_ok=True)
            result = {"schema": SCHEMA, "case_id": None, "status": "partial", "stage": "failed",
                      "sources": {}, "segments": [], "terminology": [], "verification": [],
                      "runtime": _runtime_command(args),
                      "untranslated_segments": [], "uncertainty": ["internal error: %s: %s" % (type(exc).__name__, exc)],
                      "status_reasons": ["pipeline failed before normal verification completed"],
                      "change_log": ["wrote failure fallback; no scientific content was fabricated"],
                      "failed_checks": [{"check": "runtime", "reason": str(exc), "severity": "error"}]}
            _write_json(os.path.join(args.output, "result.json"), result)
        except Exception as write_exc:
            print("failed to write partial result: %s" % write_exc, file=sys.stderr)
        print("translate-paper failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
