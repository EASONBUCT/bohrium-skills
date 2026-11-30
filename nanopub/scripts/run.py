#!/usr/bin/env python3
"""Build and validate evidence-bound nanopublications from real case material.

The agent may provide atomic assertions in annotations.json. Every supplied
quote is matched back to the loaded source; assertion text is never silently
reused as evidence. Without annotations, a conservative sentence-level fallback
is exported and the case remains partial pending semantic review.

Usage:
  python run.py --input /input --work /app/work --output /app/output
  python run.py --validate-only /app/output/nanopubs.json
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

MISSING = "未报告"
WORKFLOW_VERSION = "3.0.0"
QUALIFIER_KEYS = (
    "condition", "scope", "population", "intervention", "comparator",
    "metric", "value", "unit", "time", "setting", "polarity", "modality",
)

# Alias mapping normalizes grammatical form, not meaning. In particular,
# associated_with is symmetric; causal and comparative relations are directional.
RELATION_ALIASES = {
    "improves": ("improves", "improve", "improved", "outperforms", "outperform", "outperformed"),
    "reduces": ("reduces", "reduce", "reduced", "decreases", "decrease", "decreased", "lowers", "lowered"),
    "increases": ("increases", "increase", "increased", "raises", "raise", "raised"),
    "uses": ("uses", "use", "used", "utilizes", "utilized"),
    "measures": ("measures", "measure", "measured", "quantifies", "quantified"),
    "supports": ("supports", "support", "supported"),
    "contradicts": ("contradicts", "contradict", "contradicted"),
    "equals": ("equals", "equal", "is identical to", "is the same as"),
    "produces": ("produces", "produce", "produced", "generates", "generated", "yields", "yielded"),
    "causes": ("causes", "cause", "caused"),
    "associated_with": ("is associated with", "are associated with", "was associated with", "were associated with", "associated with", "correlates with", "correlated with"),
    "predicts": ("predicts", "predict", "predicted"),
    "requires": ("requires", "require", "required"),
    "contains": ("contains", "contain", "contained", "includes", "include", "included"),
    "part_of": ("is part of", "is a component of", "belongs to"),
    "treats": ("treats", "treat", "treated"),
    "prevents": ("prevents", "prevent", "prevented"),
    "binds": ("binds", "bind", "bound"),
    "inhibits": ("inhibits", "inhibit", "inhibited"),
    "activates": ("activates", "activate", "activated"),
    "evaluates": ("evaluates", "evaluate", "evaluated"),
    "achieves": ("achieves", "achieve", "achieved"),
    "proposes": ("proposes", "propose", "proposed"),
    "reports": ("reports", "report", "reported"),
    "has_property": ("is", "are", "was", "were", "has", "have", "had"),
}
CONTROLLED_RELATIONS = tuple(RELATION_ALIASES) + ("unmapped",)
SYMMETRIC_RELATIONS = {"associated_with", "equals"}
SUPPORT_RANK = {"conflict": 4, "unsupported": 3, "needs_review": 2, "inferred": 1, "direct": 0}
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}

_ALIAS_TO_RELATION = {}
for _relation, _aliases in RELATION_ALIASES.items():
    for _alias in _aliases:
        _ALIAS_TO_RELATION[_alias.lower()] = _relation
_ALIAS_PATTERN = re.compile(
    r"(?<![\w])(" + "|".join(re.escape(a) for a in sorted(_ALIAS_TO_RELATION, key=len, reverse=True)) + r")(?![\w])",
    re.I,
)


def discover(root):
    """Return relative-path -> absolute-path without flattening duplicate names."""
    out = {}
    if not os.path.isdir(root):
        return out
    for dp, dirs, files in os.walk(root):
        dirs.sort()
        for fn in sorted(files):
            path = os.path.join(dp, fn)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            out[rel] = path
    return out


def file_named(files, name):
    name = name.lower()
    for rel, path in files.items():
        if rel.lower() == name or rel.rsplit("/", 1)[-1].lower() == name:
            return path
    return ""


def _read(path):
    if not path:
        return ""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as handle:
                return handle.read()
        except UnicodeError:
            continue
        except OSError:
            return ""
    return ""


def _loadj(path):
    try:
        return json.loads(_read(path))
    except (ValueError, TypeError, OSError):
        return None


def _contract_dict(value):
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list):
        fields = {}
        for item in value:
            if isinstance(item, str):
                fields[item] = None
            elif isinstance(item, dict) and item.get("name"):
                fields[str(item["name"])] = {k: v for k, v in item.items() if k != "name"}
        return fields
    return {}


def contract_from(files, case):
    """Read only explicit output_contract objects; ignore unrelated JSON examples."""
    contract = _contract_dict(case.get("output_contract") if isinstance(case, dict) else None)
    md = _read(file_named(files, "task.md"))
    decoder = json.JSONDecoder()
    for match in re.finditer(r'"output_contract"\s*:\s*', md):
        try:
            value, _end = decoder.raw_decode(md, match.end())
        except ValueError:
            continue
        contract.update(_contract_dict(value))
    return contract


def as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("paragraphs", "items", "entries", "records", "sections", "documents", "papers"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def text_of(paragraph):
    if isinstance(paragraph, str):
        return paragraph
    if not isinstance(paragraph, dict):
        return ""
    for key in ("text", "content", "body", "paragraph", "para", "value"):
        if isinstance(paragraph.get(key), str):
            return paragraph[key]
    return ""


def pid_of(paragraph, index):
    if isinstance(paragraph, dict):
        for key in ("paragraph_id", "para_id", "id", "pid", "paragraphId"):
            if paragraph.get(key) not in (None, ""):
                return str(paragraph[key])
    return "p%04d" % (index + 1)


def _location_fields(record):
    record = record if isinstance(record, dict) else {}
    out = {}
    for source_key, target_key in (
        ("page", "page"), ("page_number", "page"), ("pageNumber", "page"),
        ("section", "section"), ("section_title", "section"),
        ("figure", "figure"), ("table", "table"), ("source_id", "source_id"),
        ("paper_id", "source_id"),
    ):
        value = record.get(source_key)
        if value not in (None, ""):
            out[target_key] = value
    return out


def _paragraph(record, index, source_file, inherited=None):
    text = text_of(record)
    if not text.strip():
        return None
    inherited = inherited or {}
    loc = dict(inherited)
    loc.update(_location_fields(record))
    item = {
        "paragraph_id": pid_of(record, index),
        "text": text,
        "source_file": source_file,
    }
    item.update(loc)
    return item


def _records(value, inherited=None):
    """Yield paragraph records while carrying section/page/source context."""
    inherited = inherited or {}
    if isinstance(value, list):
        for child in value:
            yield from _records(child, inherited)
        return
    if isinstance(value, str):
        yield value, inherited
        return
    if not isinstance(value, dict):
        return
    context = dict(inherited)
    context.update(_location_fields(value))
    if text_of(value).strip():
        yield value, context
        return
    for key in ("paragraphs", "items", "entries", "records", "sections", "documents", "papers"):
        if isinstance(value.get(key), list):
            for child in value[key]:
                yield from _records(child, context)


def _text_blocks(raw, source_file, extension):
    paragraphs = []
    pages = raw.split("\f")
    for page_index, page_text in enumerate(pages, 1):
        for block in re.split(r"\n\s*\n", page_text):
            if not block.strip():
                continue
            record = {
                "paragraph_id": "p%04d" % (len(paragraphs) + 1),
                "text": block.strip(),
            }
            # Form feeds are real page boundaries. A single-block plain text file
            # gets no invented page number; PDF extraction always has pages.
            if extension == ".pdf" or len(pages) > 1:
                record["page"] = page_index
            item = _paragraph(record, len(paragraphs), source_file)
            if item:
                paragraphs.append(item)
    return paragraphs


def load_paras(files, work_dir):
    """Load structured text, else PDFs, else plain text; return extraction errors."""
    errors = []
    excluded_json = {"case.json", "annotations.json", "nanopubs.json", "result.json", "nanopub.schema.json"}
    for rel, path in files.items():
        base = rel.rsplit("/", 1)[-1]
        if not base.lower().endswith(".json") or base.lower() in excluded_json or "manifest" in base.lower():
            continue
        data = _loadj(path)
        paragraphs = []
        for record, inherited in _records(data):
            item = _paragraph(record, len(paragraphs), rel, inherited)
            if item:
                paragraphs.append(item)
        if paragraphs:
            return paragraphs, errors
        if data is not None:
            errors.append("No paragraph text found in JSON candidate: " + rel)

    pdfs = [(rel, path) for rel, path in files.items() if rel.lower().endswith(".pdf")]
    paragraphs = []
    for rel, path in pdfs:
        tool = shutil.which("pdftotext")
        txt = os.path.join(work_dir, "extracted-" + hashlib.sha1(rel.encode("utf-8")).hexdigest()[:10] + ".txt")
        if not tool:
            errors.append("pdftotext unavailable for " + rel)
            continue
        try:
            completed = subprocess.run(
                [tool, "-layout", path, txt], check=True, capture_output=True, timeout=120,
            )
            del completed
            raw = _read(txt)
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append("PDF extraction failed for %s: %s" % (rel, type(exc).__name__))
            continue
        parsed = _text_blocks(raw, rel, ".pdf")
        if not parsed:
            errors.append("No text layer detected in " + rel)
        paragraphs.extend(parsed)
    if paragraphs or pdfs:
        return paragraphs, errors

    excluded_text = {"task.md", "readme.md", "skill.md"}
    for rel, path in files.items():
        base = rel.rsplit("/", 1)[-1].lower()
        if not base.endswith((".txt", ".md")) or base in excluded_text:
            continue
        raw = _read(path)
        if raw.strip():
            paragraphs.extend(_text_blocks(raw, rel, os.path.splitext(base)[1]))
    return paragraphs, errors


def sentence_spans(text):
    """Return conservative sentence spans with raw offsets (decimals stay intact)."""
    spans = []
    start = 0
    abbreviations = ("et al", "fig", "figs", "eq", "dr", "prof", "e.g", "i.e")
    for match in re.finditer(r"[.!?。！？](?:[\"')\]]+)?(?=\s|$)", text):
        prefix = text[:match.start()].rstrip().lower()
        if any(prefix.endswith(abbr) for abbr in abbreviations):
            continue
        end = match.end()
        raw = text[start:end]
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw.rstrip())
        if raw.strip():
            spans.append((start + leading, start + trailing, raw.strip()))
        start = end
    if start < len(text):
        raw = text[start:]
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw.rstrip())
        if raw.strip():
            spans.append((start + leading, start + trailing, raw.strip()))
    return spans


def split_sentences(text):
    return [span[2] for span in sentence_spans(text)]


def map_relation(predicate):
    normalized = str(predicate or "").strip().lower()
    if normalized in RELATION_ALIASES:
        return normalized
    return _ALIAS_TO_RELATION.get(normalized, "")


def extract_spo(sentence):
    """Split at the earliest known relation; never reverse passive constructions."""
    matches = list(_ALIAS_PATTERN.finditer(sentence.strip()))
    for match in matches:
        subject = sentence[:match.start()].strip(" -\t\r\n")
        obj = sentence[match.end():].strip(" -\t\r\n.,;。，；")
        if subject and obj:
            raw = match.group(0)
            return subject, raw, obj
    return "", "", sentence.strip().rstrip(".,;。，；")


def _string(value):
    if value is None:
        return ""
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()
    return ""


def _passive_be_construction(predicate, obj):
    return predicate.strip().lower() in ("is", "are", "was", "were") and bool(
        re.match(r"^(?:\w+(?:ed|en)|known|shown|made|found|bound)\s+by\b", obj.strip(), re.I)
    )


def _authors(value):
    if isinstance(value, list):
        result = []
        for author in value:
            if isinstance(author, dict):
                name = author.get("name") or " ".join(
                    _string(author.get(k)) for k in ("given", "family") if _string(author.get(k))
                )
                if _string(name):
                    result.append(_string(name))
            elif _string(author):
                result.append(_string(author))
        return result or [MISSING]
    return [_string(value)] if _string(value) else [MISSING]


def _sha256_file(path):
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


def _source_record(record, metadata_source, source_files, files):
    record = record if isinstance(record, dict) else {}
    title = _string(record.get("title")) or MISSING
    doi = _string(record.get("doi"))
    supplied_id = _string(record.get("source_id") or record.get("id"))
    source_path = _string(record.get("source_file") or record.get("path") or record.get("file"))
    actual_files = [source_path] if source_path else list(source_files)
    stable = supplied_id or doi or (title + "|" + "|".join(actual_files))
    source_id = supplied_id or ("source-" + hashlib.sha256(stable.encode("utf-8")).hexdigest()[:12])
    raw_year = record.get("year")
    year = raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) else (_string(raw_year) or MISSING)
    primary_path = actual_files[0] if actual_files else ""
    hashes = {}
    for rel in actual_files:
        if rel in files:
            digest = _sha256_file(files[rel])
            if digest:
                hashes[rel] = digest
    return {
        "source_id": source_id,
        "title": title,
        "authors": _authors(record.get("authors", record.get("author"))),
        "year": year,
        "version": _string(record.get("version")) or MISSING,
        "doi": doi or MISSING,
        "arxiv_id": _string(record.get("arxiv_id") or record.get("arxiv")) or MISSING,
        "pmid": _string(record.get("pmid")) or MISSING,
        "url": _string(record.get("url")) or MISSING,
        "data_source": primary_path or MISSING,
        "source_files": actual_files,
        "content_sha256": hashes,
        "license": _string(record.get("license") or record.get("licence")) or MISSING,
        "metadata_source": metadata_source,
        "source_path_hint": source_path,
    }


def paper_sources(files, case, paragraphs):
    source_files = sorted({p["source_file"] for p in paragraphs})
    manifest_path = file_named(files, "corpus-manifest.json")
    manifest = _loadj(manifest_path)
    records = []
    metadata_source = "corpus-manifest.json"
    if isinstance(manifest, list):
        records = [r for r in manifest if isinstance(r, dict)]
    elif isinstance(manifest, dict):
        nested = as_list(manifest)
        records = [r for r in nested if isinstance(r, dict)] if nested else [manifest]
    if not records and isinstance(case, dict):
        case_records = case.get("papers", case.get("sources"))
        if isinstance(case_records, list):
            records = [r for r in case_records if isinstance(r, dict)]
            metadata_source = "case.json"
    if records:
        # Without a per-record path, assigning every paragraph file to every
        # manifest record would create false cross-paper provenance matches.
        record_files = source_files if len(records) == 1 else []
        sources = [_source_record(r, metadata_source, record_files, files) for r in records]
    else:
        sources = [_source_record(case, "case.json" if case else MISSING, source_files, files)]
    for source in sources:
        own_files = sorted({p["source_file"] for p in paragraphs if p.get("source_id") == source["source_id"]})
        if not source["source_files"] and (own_files or (len(sources) == 1 and len(source_files) == 1)):
            assigned = own_files or list(source_files)
            source["source_files"] = assigned
            source["data_source"] = assigned[0]
            for rel in assigned:
                if rel in files:
                    digest = _sha256_file(files[rel])
                    if digest:
                        source["content_sha256"][rel] = digest
    return sources


def _select_source(sources, annotation, evidences):
    requested = _string(annotation.get("source_id"))
    verified = [ev for ev in evidences if ev.get("verification", {}).get("verified")]
    evidence_ids = {_string(ev.get("location", {}).get("source_id")) for ev in verified}
    evidence_ids.discard("")
    requested = requested or (next(iter(evidence_ids)) if len(evidence_ids) == 1 else "")
    if requested:
        for source in sources:
            if source["source_id"] == requested:
                return source, []
        return _source_record({}, MISSING, [], {}), ["unknown-source-id"]
    evidence_files = {ev.get("location", {}).get("source_file") for ev in verified}
    evidence_files.discard(None)
    matches = []
    for source in sources:
        hint = source.get("source_path_hint")
        if evidence_files & set(source.get("source_files") or []):
            matches.append(source)
        elif hint and (hint in evidence_files or os.path.basename(hint) in {os.path.basename(x) for x in evidence_files}):
            matches.append(source)
    if len(matches) == 1:
        return matches[0], []
    if len(sources) == 1:
        return sources[0], []
    if len(matches) > 1:
        return matches[0], ["multiple-source-match"]
    return _source_record({}, MISSING, sorted(evidence_files), {}), ["missing-source"]


def _whitespace_normalized_with_map(text):
    chars = []
    positions = []
    pending_space = None
    for index, char in enumerate(text):
        if char.isspace():
            if chars:
                pending_space = index
            continue
        if pending_space is not None and chars and chars[-1] != " ":
            chars.append(" ")
            positions.append(pending_space)
        pending_space = None
        chars.append(char)
        positions.append(index)
    while chars and chars[-1] == " ":
        chars.pop()
        positions.pop()
    return "".join(chars), positions


def _find_quote(text, quote):
    if not quote:
        return []
    matches = []
    start = 0
    while True:
        index = text.find(quote, start)
        if index < 0:
            break
        matches.append((index, index + len(quote), "exact"))
        start = index + 1
    if matches:
        return matches
    normalized_text, text_map = _whitespace_normalized_with_map(text)
    normalized_quote, _quote_map = _whitespace_normalized_with_map(quote)
    if not normalized_quote:
        return []
    start = 0
    while True:
        index = normalized_text.find(normalized_quote, start)
        if index < 0:
            break
        raw_start = text_map[index]
        raw_end = text_map[index + len(normalized_quote) - 1] + 1
        matches.append((raw_start, raw_end, "whitespace-normalized"))
        start = index + 1
    return matches


def _location_hint(evidence):
    location = evidence.get("location")
    hint = {}
    if isinstance(location, dict):
        hint.update(location)
    elif _string(location):
        hint["paragraph_id"] = _string(location)
    for key in ("paragraph_id", "page", "section", "source_file", "figure", "table", "source_id"):
        if evidence.get(key) not in (None, ""):
            hint[key] = evidence[key]
    return hint


def _matches_hint(paragraph, hint):
    for key, expected in hint.items():
        if key in ("char_start", "char_end"):
            continue
        actual = paragraph.get(key)
        if actual is None and key == "paragraph_id":
            continue
        if _string(actual) != _string(expected):
            return False
    return True


def _bind_evidence(evidence, paragraphs, default_strength=""):
    if isinstance(evidence, str):
        evidence = {"quote": evidence}
    if not isinstance(evidence, dict):
        evidence = {}
    quote = _string(evidence.get("quote") or evidence.get("evidence"))
    hint = _location_hint(evidence)
    candidates = [p for p in paragraphs if _matches_hint(p, hint)] if hint else list(paragraphs)
    matches = []
    for paragraph in candidates:
        for start, end, match_type in _find_quote(paragraph["text"], quote):
            matches.append((paragraph, start, end, match_type))
    if "char_start" in hint or "char_end" in hint:
        expected_start = hint.get("char_start")
        expected_end = hint.get("char_end")
        matches = [
            match for match in matches
            if (expected_start is None or match[1] == expected_start)
            and (expected_end is None or match[2] == expected_end)
        ]
    strength = _string(evidence.get("strength") or evidence.get("support") or default_strength).lower()
    if strength not in ("direct", "inferred"):
        strength = "unknown"
    bound = {
        "quote": quote,
        "location": {k: v for k, v in hint.items() if k in ("source_file", "page", "paragraph_id", "section", "figure", "table", "source_id")},
        "strength": strength,
        "rationale": _string(evidence.get("rationale") or evidence.get("basis")),
        "verification": {"verified": False, "verbatim": False, "match": "none"},
    }
    issues = []
    if not quote:
        issues.append("missing-evidence-quote")
    elif not candidates and hint:
        issues.append("location-not-found")
    elif not matches:
        issues.append("quote-not-found-at-location" if hint else "quote-not-found")
    elif len(matches) > 1:
        issues.append("ambiguous-evidence-location")
        bound["verification"].update({"verbatim": True, "match": "ambiguous", "match_count": len(matches)})
    else:
        paragraph, start, end, match_type = matches[0]
        raw_quote = paragraph["text"][start:end]
        location = {key: paragraph[key] for key in ("source_file", "page", "paragraph_id", "section", "figure", "table", "source_id") if key in paragraph}
        location.update({"char_start": start, "char_end": end})
        bound["quote"] = raw_quote
        bound["location"] = location
        bound["verification"] = {
            "verified": True,
            "verbatim": True,
            "match": match_type,
            "match_count": 1,
            "normalization": "whitespace only" if match_type != "exact" else "none",
        }
        if len(sentence_spans(raw_quote)) > 1:
            issues.append("evidence-not-minimal-multi-sentence")
        if raw_quote == paragraph["text"] and len(sentence_spans(paragraph["text"])) > 1:
            issues.append("evidence-not-minimal-whole-paragraph")
    if strength == "unknown":
        issues.append("missing-evidence-strength")
    if strength == "inferred" and not bound["rationale"]:
        issues.append("missing-inference-rationale")
    return bound, issues


def _atomicity(annotation, text):
    declared = annotation.get("atomic")
    if declared is False or _string(annotation.get("atomicity")).lower() in ("compound", "non-atomic", "non_atomic"):
        return "compound", ["non-atomic-assertion"]
    strong_connector = re.search(r"\b(?:because|therefore|whereas|while)\b|[；;]", text, re.I)
    relation_count = len(list(_ALIAS_PATTERN.finditer(text)))
    coordinated = bool(re.search(r"\b(?:and|but|以及|并且|同时)\b", text, re.I)) and relation_count > 1
    causal_chinese = bool(re.search(r"因为|因此|导致|但是|然而", text))
    if strong_connector or coordinated or causal_chinese:
        return "compound", ["possible-compound-assertion"]
    return "atomic", []


def _quality(codes):
    messages = {
        "missing-subject": "Assertion subject is empty.",
        "missing-predicate": "Assertion predicate is empty.",
        "missing-object": "Assertion object is empty.",
        "uncontrolled-predicate": "Predicate is not in the controlled vocabulary; use unmapped and review the relation.",
        "possible-passive-direction": "Passive be + participle + by was not reversed automatically; rewrite with the agent as subject and verify direction.",
        "non-atomic-assertion": "The supplied assertion is explicitly marked compound.",
        "possible-compound-assertion": "Compound/causal coordination detected; split only into independently checkable assertions.",
        "missing-evidence-quote": "No evidence quote was supplied; assertion text was not substituted.",
        "location-not-found": "No source paragraph matches the supplied location.",
        "quote-not-found-at-location": "Quote was not found at the supplied location; it was not relocated silently.",
        "quote-not-found": "Quote was not found verbatim (apart from whitespace) in the loaded material.",
        "ambiguous-evidence-location": "Quote has multiple matches; add a source/page/paragraph locator.",
        "missing-evidence-strength": "Evidence must be explicitly classified as direct or inferred.",
        "missing-inference-rationale": "Inferred support requires a quote-specific inference rationale.",
        "evidence-conflict": "Supplied annotation declares that the evidence conflicts with the assertion.",
        "evidence-not-minimal-multi-sentence": "Evidence spans multiple sentences; verify that all are necessary and minimal.",
        "evidence-not-minimal-whole-paragraph": "Whole paragraph was supplied although shorter evidence may suffice.",
        "missing-source": "Paper provenance could not be selected unambiguously.",
        "unknown-source-id": "The annotation source_id does not occur in source metadata.",
        "multiple-source-match": "More than one paper matches the evidence location.",
        "multiple-evidence-sources": "One assertion cites multiple papers; split it by source.",
        "invalid-confidence": "Confidence level must be high, medium, or low.",
        "possible-unqualified-hedge": "Evidence contains a hedge but modality was not retained.",
        "possible-unqualified-negation": "Evidence contains possible negation but polarity was not retained.",
    }
    return [{"code": code, "message": messages.get(code, code.replace("-", " "))} for code in dict.fromkeys(codes)]


def _confidence(value, support_status, issues):
    level = ""
    rationale = ""
    if isinstance(value, dict):
        level = _string(value.get("level") or value.get("value")).lower()
        rationale = _string(value.get("rationale") or value.get("basis"))
    elif _string(value).lower() in CONFIDENCE_RANK:
        level = _string(value).lower()
    local_issues = list(issues)
    if level not in CONFIDENCE_RANK:
        level = "low" if support_status in ("unsupported", "conflict", "needs_review") else ("medium" if support_status == "direct" else "low")
        if value not in (None, "") and not (isinstance(value, str) and value.lower() in ("direct", "inferred")):
            local_issues.append("invalid-confidence")
    if not rationale:
        if support_status == "direct":
            rationale = "Mechanical check: the quote and exact source offsets were verified; confidence concerns extraction fidelity, not scientific truth."
        elif support_status == "inferred":
            rationale = "Inference is explicitly labeled; see each evidence rationale for the stated reasoning step."
        else:
            rationale = "Verification or semantic review is incomplete; see quality issues."
    if support_status in ("unsupported", "conflict", "needs_review"):
        level = "low"
    return {"level": level, "rationale": rationale}, local_issues


def _evidence_input(annotation):
    raw = annotation.get("evidence", annotation.get("evidence_quote"))
    if isinstance(raw, list):
        items = raw
    elif raw in (None, ""):
        items = []
    else:
        items = [raw]
    defaults = {key: annotation[key] for key in ("paragraph_id", "page", "section", "source_file") if key in annotation}
    if isinstance(annotation.get("location"), (dict, str)):
        defaults["location"] = annotation["location"]
    default_strength = _string(annotation.get("evidence_strength") or annotation.get("support_status"))
    if isinstance(annotation.get("confidence"), str) and annotation["confidence"].lower() in ("direct", "inferred"):
        default_strength = annotation["confidence"]
    normalized = []
    for item in items:
        if isinstance(item, str):
            merged = dict(defaults)
            merged["quote"] = item
            if default_strength:
                merged["strength"] = default_strength
            normalized.append(merged)
        elif isinstance(item, dict):
            merged = dict(defaults)
            merged.update(item)
            if default_strength and "strength" not in merged:
                merged["strength"] = default_strength
            normalized.append(merged)
        else:
            normalized.append({})
    return normalized, default_strength


def make_nanopub(annotation, paragraphs, sources, mode="agent_annotation"):
    if not isinstance(annotation, dict):
        annotation = {}
    subject = _string(annotation.get("subject"))
    raw_predicate = _string(annotation.get("predicate") or annotation.get("relation"))
    obj = _string(annotation.get("object"))
    predicate = map_relation(raw_predicate) or "unmapped"
    passive_direction = _passive_be_construction(raw_predicate, obj)
    if passive_direction:
        predicate = "unmapped"
    text = _string(annotation.get("assertion") or annotation.get("text"))
    if not text:
        text = " ".join(x for x in (subject, raw_predicate, obj) if x)
    qualifiers = {}
    supplied_qualifiers = annotation.get("qualifiers") if isinstance(annotation.get("qualifiers"), dict) else {}
    for key in QUALIFIER_KEYS:
        value = supplied_qualifiers.get(key, annotation.get(key))
        if key == "polarity":
            normalized = _string(value).lower()
            value = normalized if normalized in ("affirmed", "negated") else value
        if key == "modality":
            normalized = _string(value).lower()
            value = normalized if normalized in ("observed", "suggested", "hypothesized") else value
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and _string(value):
            qualifiers[key] = _string(value)
    qualifiers.setdefault("polarity", "affirmed")
    qualifiers.setdefault("modality", "observed")

    evidence_input, default_strength = _evidence_input(annotation)
    evidences = []
    issues = []
    for item in evidence_input:
        bound, evidence_issues = _bind_evidence(item, paragraphs, default_strength)
        evidences.append(bound)
        issues.extend(evidence_issues)
    if not evidence_input:
        issues.append("missing-evidence-quote")
    if not subject:
        issues.append("missing-subject")
    if not raw_predicate:
        issues.append("missing-predicate")
    if not obj:
        issues.append("missing-object")
    if predicate == "unmapped":
        issues.append("uncontrolled-predicate")
    if passive_direction:
        issues.append("possible-passive-direction")

    atomic_status, atomic_issues = _atomicity(annotation, text)
    issues.extend(atomic_issues)
    verified = [ev for ev in evidences if ev["verification"]["verified"]]
    declared_quality = annotation.get("quality")
    conflict_declared = annotation.get("conflict") is True or _string(annotation.get("support_status")).lower() == "conflict"
    if isinstance(declared_quality, str):
        conflict_declared = conflict_declared or declared_quality.lower() == "conflict"
    elif isinstance(declared_quality, list):
        conflict_declared = conflict_declared or any(
            isinstance(item, dict) and item.get("code") in ("conflict", "evidence-conflict") for item in declared_quality
        )
    if conflict_declared:
        support_status = "conflict"
        issues.append("evidence-conflict")
    elif not verified:
        support_status = "unsupported"
    elif len(verified) != len(evidences):
        support_status = "needs_review"
    elif any(ev["strength"] == "unknown" for ev in evidences):
        support_status = "needs_review"
    elif any(ev["strength"] == "inferred" for ev in evidences):
        support_status = "inferred"
    else:
        support_status = "direct"

    all_quotes = " ".join(ev["quote"] for ev in verified)
    if "modality" not in supplied_qualifiers and "modality" not in annotation:
        if re.search(r"\b(?:may|might|could|suggests?|appears?|possibly)\b|可能|提示|或许", all_quotes, re.I):
            qualifiers["modality"] = "suggested"
    if qualifiers.get("modality") == "observed" and re.search(r"\b(?:may|might|could|suggests?|appears?|possibly)\b|可能|提示|或许", all_quotes, re.I):
        issues.append("possible-unqualified-hedge")
    if qualifiers.get("polarity") == "affirmed" and re.search(r"\b(?:no|not|never|neither)\b|未|无|不", all_quotes, re.I):
        issues.append("possible-unqualified-negation")

    if atomic_status != "atomic" or issues:
        if support_status in ("direct", "inferred"):
            support_status = "needs_review"
    confidence, issues = _confidence(annotation.get("confidence"), support_status, issues)
    provenance, source_issues = _select_source(sources, annotation, evidences)
    issues.extend(source_issues)
    evidence_sources = {ev["location"].get("source_file") for ev in verified}
    evidence_source_ids = {_string(ev["location"].get("source_id")) for ev in verified}
    evidence_source_ids.discard("")
    if len(evidence_sources) > 1 or len(evidence_source_ids) > 1:
        issues.append("multiple-evidence-sources")
        support_status = "needs_review"
        confidence["level"] = "low"
    quality = _quality(issues)
    if quality and support_status in ("direct", "inferred"):
        support_status = "needs_review"
        confidence["level"] = "low"

    assertion = {
        "text": text,
        "subject": subject,
        "predicate": predicate,
        "predicate_verbatim": raw_predicate,
        "object": obj,
        "qualifiers": qualifiers,
        "direction": "symmetric" if predicate in SYMMETRIC_RELATIONS else "subject_to_object",
        "atomicity": atomic_status,
    }
    identity_payload = {
        "assertion": assertion,
        "source_id": provenance.get("source_id"),
    }
    identifier = "urn:np:" + hashlib.sha256(
        json.dumps(identity_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:20]
    return {
        "id": "",
        "identifier": identifier,
        "assertion": assertion,
        "evidence": evidences,
        "provenance": provenance,
        "support_status": support_status,
        "quality": quality,
        "confidence": confidence,
        "extraction_mode": mode,
        "publication_info": {"generated_by": "nanopub-skill", "workflow_version": WORKFLOW_VERSION},
    }


def fallback_annotations(paragraphs):
    """Conservative source-sentence candidates; never manufacture missing S/P/O."""
    for paragraph in paragraphs:
        for start, end, sentence in sentence_spans(paragraph["text"]):
            if len(sentence) < 12:
                continue
            subject, predicate, obj = extract_spo(sentence)
            if not (subject and predicate and obj):
                continue
            evidence = {
                "quote": sentence,
                "paragraph_id": paragraph["paragraph_id"],
                "source_file": paragraph["source_file"],
                "strength": "direct",
                "rationale": "The complete source sentence is the assertion; no inference was added.",
            }
            for key in ("page", "section", "figure", "table", "source_id"):
                if key in paragraph:
                    evidence[key] = paragraph[key]
            yield {
                "text": sentence,
                "subject": subject,
                "predicate": predicate,
                "object": obj,
                "evidence": [evidence],
                "confidence": {
                    "level": "medium",
                    "rationale": "Automatic source-sentence fallback: verbatim evidence is verified, but atomicity and semantic S-P-O alignment still require review.",
                },
                "_fallback_offsets": [start, end],
            }


def _deduplicate(nanopubs):
    merged = []
    by_key = {}
    for nanopub in nanopubs:
        key_payload = {
            "assertion": nanopub["assertion"],
            "source_id": nanopub["provenance"].get("source_id"),
        }
        key = json.dumps(key_payload, ensure_ascii=False, sort_keys=True)
        if key not in by_key:
            by_key[key] = nanopub
            merged.append(nanopub)
            continue
        target = by_key[key]
        existing = {
            (ev.get("quote"), json.dumps(ev.get("location"), sort_keys=True, ensure_ascii=False))
            for ev in target["evidence"]
        }
        for evidence in nanopub["evidence"]:
            evidence_key = (evidence.get("quote"), json.dumps(evidence.get("location"), sort_keys=True, ensure_ascii=False))
            if evidence_key not in existing:
                target["evidence"].append(evidence)
                existing.add(evidence_key)
        target["quality"] = _quality([q["code"] for q in target["quality"] + nanopub["quality"]])
        if SUPPORT_RANK[nanopub["support_status"]] > SUPPORT_RANK[target["support_status"]]:
            target["support_status"] = nanopub["support_status"]
        if CONFIDENCE_RANK[nanopub["confidence"]["level"]] < CONFIDENCE_RANK[target["confidence"]["level"]]:
            target["confidence"]["level"] = nanopub["confidence"]["level"]
        rationales = list(dict.fromkeys([target["confidence"]["rationale"], nanopub["confidence"]["rationale"]]))
        target["confidence"]["rationale"] = " ".join(rationales)
        if target["extraction_mode"] != nanopub["extraction_mode"]:
            target["extraction_mode"] = "mixed"
    for index, nanopub in enumerate(merged, 1):
        nanopub["id"] = "np-%04d" % index
    return merged


def validate_export(export):
    """Structural and serialized-evidence invariants; semantic warnings stay separate."""
    errors = []
    warnings = []
    if not isinstance(export, dict):
        return {"valid": False, "errors": ["Root must be an object."], "warnings": [], "assertions_checked": 0}
    if export.get("schema") != "nanopub/v3":
        errors.append("schema must be nanopub/v3")
    sources = export.get("sources")
    if not isinstance(sources, list) or not sources:
        errors.append("sources must be a non-empty array")
        sources = []
    for source_index, source in enumerate(sources):
        source_prefix = "sources[%d]" % source_index
        if not isinstance(source, dict):
            errors.append(source_prefix + " must be an object")
            continue
        for field in ("source_id", "title", "year", "version", "doi", "data_source"):
            if field not in source:
                errors.append(source_prefix + " missing " + field)
        if not _string(source.get("source_id")):
            errors.append(source_prefix + " has empty source_id")
        if not isinstance(source.get("authors"), list) or not all(isinstance(author, str) for author in source.get("authors", [])):
            errors.append(source_prefix + ".authors must be an array of strings")
        if not isinstance(source.get("source_files"), list):
            errors.append(source_prefix + ".source_files must be an array")
    nanopubs = export.get("nanopublications")
    if not isinstance(nanopubs, list):
        errors.append("nanopublications must be an array")
        nanopubs = []
    ids = set()
    identifiers = set()
    for index, nanopub in enumerate(nanopubs):
        prefix = "nanopublications[%d]" % index
        if not isinstance(nanopub, dict):
            errors.append(prefix + " must be an object")
            continue
        for field in ("id", "identifier", "assertion", "evidence", "provenance", "support_status", "quality", "confidence"):
            if field not in nanopub:
                errors.append(prefix + " missing " + field)
        if nanopub.get("id") in ids:
            errors.append(prefix + " duplicate id")
        ids.add(nanopub.get("id"))
        if nanopub.get("identifier") in identifiers:
            errors.append(prefix + " duplicate identifier")
        identifiers.add(nanopub.get("identifier"))
        if not re.fullmatch(r"np-[0-9]{4}", _string(nanopub.get("id"))):
            errors.append(prefix + " has invalid id format")
        if not re.fullmatch(r"urn:np:[0-9a-f]{20}", _string(nanopub.get("identifier"))):
            errors.append(prefix + " has invalid identifier format")
        assertion = nanopub.get("assertion") or {}
        for field in ("text", "subject", "predicate", "object"):
            if not _string(assertion.get(field)):
                errors.append(prefix + ".assertion missing nonempty " + field)
        if assertion.get("predicate") not in CONTROLLED_RELATIONS:
            errors.append(prefix + " predicate outside controlled serialization vocabulary")
        if assertion.get("predicate") == "unmapped":
            warnings.append(prefix + " requires controlled-relation review")
        if assertion.get("direction") not in ("subject_to_object", "symmetric"):
            errors.append(prefix + " has invalid relation direction")
        if not isinstance(assertion.get("qualifiers"), dict):
            errors.append(prefix + ".assertion.qualifiers must be an object")
        if nanopub.get("support_status") not in SUPPORT_RANK:
            errors.append(prefix + " invalid support_status")
        quality = nanopub.get("quality")
        if not isinstance(quality, list):
            errors.append(prefix + ".quality must be an array")
            quality = []
        for quality_index, issue in enumerate(quality):
            if not isinstance(issue, dict) or not _string(issue.get("code")) or not _string(issue.get("message")):
                errors.append("%s.quality[%d] requires code and message" % (prefix, quality_index))
        evidence = nanopub.get("evidence")
        if not isinstance(evidence, list):
            errors.append(prefix + ".evidence must be an array")
            evidence = []
        if not evidence and nanopub.get("support_status") not in ("unsupported", "conflict", "needs_review"):
            errors.append(prefix + " supported assertion has no evidence")
        for ev_index, item in enumerate(evidence):
            ev_prefix = "%s.evidence[%d]" % (prefix, ev_index)
            if not isinstance(item, dict):
                errors.append(ev_prefix + " must be an object")
                continue
            if not _string(item.get("quote")):
                errors.append(ev_prefix + " missing quote")
            if item.get("strength") not in ("direct", "inferred", "unknown"):
                errors.append(ev_prefix + " invalid strength")
            verification = item.get("verification") or {}
            location = item.get("location")
            if not isinstance(location, dict):
                errors.append(ev_prefix + ".location must be an object")
            if verification.get("verified"):
                if not verification.get("verbatim"):
                    errors.append(ev_prefix + " verified evidence is not marked verbatim")
                if not isinstance(location, dict) or not location.get("source_file") or not location.get("paragraph_id"):
                    errors.append(ev_prefix + " verified evidence lacks source_file/paragraph_id")
                if not isinstance(location.get("char_start"), int) or not isinstance(location.get("char_end"), int):
                    errors.append(ev_prefix + " verified evidence lacks integer character offsets")
                elif location["char_end"] <= location["char_start"]:
                    errors.append(ev_prefix + " has invalid character offsets")
            if item.get("strength") == "inferred" and not _string(item.get("rationale")):
                errors.append(ev_prefix + " inferred evidence lacks rationale")
        support_status = nanopub.get("support_status")
        if support_status in ("direct", "inferred"):
            if quality:
                errors.append(prefix + " supported status conflicts with nonempty quality array")
            if any(not isinstance(item, dict) or not item.get("verification", {}).get("verified") for item in evidence):
                errors.append(prefix + " supported status contains unverified evidence")
        if support_status == "direct" and any(not isinstance(item, dict) or item.get("strength") != "direct" for item in evidence):
            errors.append(prefix + " direct status requires only direct evidence")
        if support_status == "inferred" and not any(isinstance(item, dict) and item.get("strength") == "inferred" for item in evidence):
            errors.append(prefix + " inferred status requires inferred evidence")
        confidence = nanopub.get("confidence") or {}
        if confidence.get("level") not in CONFIDENCE_RANK:
            errors.append(prefix + " invalid confidence level")
        if not _string(confidence.get("rationale")):
            errors.append(prefix + " missing confidence rationale")
        if not isinstance(nanopub.get("provenance"), dict) or not nanopub.get("provenance", {}).get("source_id"):
            errors.append(prefix + " missing provenance source_id")
        if nanopub.get("support_status") in ("unsupported", "conflict", "needs_review"):
            warnings.append(prefix + " is " + nanopub.get("support_status"))
    stats = export.get("stats") or {}
    if stats.get("assertions") != len(nanopubs):
        errors.append("stats.assertions does not match nanopublications length")
    expected_counts = {
        "direct": sum(isinstance(n, dict) and n.get("support_status") == "direct" for n in nanopubs),
        "inferred": sum(isinstance(n, dict) and n.get("support_status") == "inferred" for n in nanopubs),
        "needs_review_or_unsupported": sum(isinstance(n, dict) and n.get("support_status") in ("needs_review", "unsupported", "conflict") for n in nanopubs),
    }
    for field, expected in expected_counts.items():
        if stats.get(field) != expected:
            errors.append("stats.%s does not match support_status counts" % field)
    return {
        "valid": not errors,
        "errors": list(dict.fromkeys(errors)),
        "warnings": list(dict.fromkeys(warnings)),
        "assertions_checked": len(nanopubs),
    }


def _summary(nanopubs):
    counts = {key: 0 for key in SUPPORT_RANK}
    for nanopub in nanopubs:
        counts[nanopub["support_status"]] += 1
    return "Extracted %d assertions: %s." % (
        len(nanopubs), ", ".join("%s=%d" % (key, counts[key]) for key in sorted(counts))
    )


def _contract_fields(contract):
    """Return requested output fields from a mapping or JSON-Schema-style contract."""
    if not isinstance(contract, dict):
        return {}
    properties = contract.get("properties")
    if isinstance(properties, dict):
        fields = dict(properties)
    elif contract.get("type") == "object" and isinstance(contract.get("required"), list):
        reserved = {"$schema", "$id", "title", "description", "required", "type", "additionalProperties"}
        fields = {key: value for key, value in contract.items() if key not in reserved}
    else:
        fields = dict(contract)
    if isinstance(contract.get("required"), list):
        for key in contract["required"]:
            if isinstance(key, str):
                fields.setdefault(key, None)
    return fields


def _contract_default(spec):
    """Honest type-compatible empty values; schema text is never emitted as data."""
    kind = spec
    if isinstance(spec, dict):
        kind = spec.get("type")
        if not kind and isinstance(spec.get("properties"), dict):
            kind = "object"
    kinds = kind if isinstance(kind, list) else [kind]
    kinds = [str(item).lower() for item in kinds]
    if "array" in kinds:
        return []
    if "object" in kinds:
        properties = spec.get("properties") if isinstance(spec, dict) else None
        if isinstance(properties, dict):
            return {key: _contract_default(value) for key, value in properties.items()}
        return {}
    return None


def build_result(contract, case_id, status, sources, uncertainty, change_log, nanopubs, validation):
    """Preserve every contract key and never fill unknown requested fields with guesses."""
    fields = _contract_fields(contract)
    result = {key: _contract_default(spec) for key, spec in fields.items()}
    evidence = [item for nanopub in nanopubs for item in nanopub["evidence"]]
    source_alias = sources[0] if len(sources) == 1 else sources
    aliases = {
        "case_id": case_id,
        "status": status,
        "sources": sources,
        "source": source_alias,
        "provenance": source_alias,
        "source_metadata": source_alias,
        "nanopublications": nanopubs,
        "nanopubs": nanopubs,
        "assertions": nanopubs,
        "evidence": evidence,
        "uncertainty": uncertainty,
        "uncertainties": uncertainty,
        "change_log": change_log,
        "validation": validation,
        "summary": _summary(nanopubs),
        "answer": _summary(nanopubs),
        "result": nanopubs,
        "output": {"schema": "nanopub/v3", "sources": sources, "nanopublications": nanopubs},
    }
    missing = []
    for key in fields:
        if key in aliases:
            result[key] = aliases[key]
        else:
            result[key] = _contract_default(fields[key])
            missing.append(key)
    result.update({
        "case_id": case_id,
        "status": status,
        "output_contract": dict(contract),
        "sources": sources,
        "uncertainty": uncertainty,
        "change_log": change_log,
        "nanopublications": nanopubs,
        "validation": validation,
        "summary": _summary(nanopubs),
        "output_contract_fields": list(fields),
        "missing_output_contract_fields": missing,
    })
    if missing:
        result["status"] = "partial"
        result["uncertainty"] = list(result["uncertainty"]) + [
            "Unmapped output_contract fields left null or type-empty: " + ", ".join(missing)
        ]
    return result


def write_json(path, value):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    os.replace(temporary, path)


def run(args):
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)
    files = discover(args.input)
    case = _loadj(file_named(files, "case.json"))
    if not isinstance(case, dict):
        case = {}
    case_id = case.get("case_id", case.get("id"))
    contract = contract_from(files, case)
    uncertainty = []
    change_log = ["Read actual input material; no prepared case answers are used."]
    if not file_named(files, "case.json"):
        uncertainty.append("case.json is missing or invalid; case_id cannot be confirmed.")
    if case_id in (None, ""):
        uncertainty.append("case_id is not reported in case.json.")

    # Save an honest partial result before parsing potentially difficult material.
    early = build_result(contract, case_id, "partial", [], uncertainty + ["Extraction has not completed."], change_log, [], {"valid": False, "errors": ["Extraction pending"], "warnings": [], "assertions_checked": 0})
    write_json(os.path.join(args.output, "result.json"), early)

    paragraphs, extraction_errors = load_paras(files, args.work)
    uncertainty.extend(extraction_errors)
    sources = paper_sources(files, case, paragraphs)
    for source in sources:
        missing_fields = [key for key in ("title", "authors", "year", "version", "doi") if source.get(key) in (MISSING, [], "")]
        if missing_fields:
            uncertainty.append("Source %s has unreported metadata: %s." % (source["source_id"], ", ".join(missing_fields)))
    change_log.append("Loaded %d source paragraphs from %d files." % (len(paragraphs), len({p["source_file"] for p in paragraphs})))

    annotations_path = os.path.join(args.work, "annotations.json")
    annotations = _loadj(annotations_path) if os.path.exists(annotations_path) else {}
    annotation_present = os.path.exists(annotations_path)
    malformed_annotations = annotation_present and not isinstance(annotations, dict)
    if malformed_annotations:
        uncertainty.append("annotations.json is malformed or not an object; no supplied assertion was trusted.")
        annotations = {}
    raw_annotations = annotations.get("assertions", []) if isinstance(annotations, dict) else []
    if not isinstance(raw_annotations, list):
        uncertainty.append("annotations.json assertions must be an array; value ignored.")
        raw_annotations = []
    nanopubs = []
    invalid_annotations = 0
    for annotation in raw_annotations:
        if not isinstance(annotation, dict):
            invalid_annotations += 1
            continue
        nanopubs.append(make_nanopub(annotation, paragraphs, sources))
    if invalid_annotations:
        uncertainty.append("Ignored %d non-object annotation entries." % invalid_annotations)
    used_fallback = not raw_annotations and not annotation_present and not args.no_fallback
    if used_fallback:
        nanopubs = [make_nanopub(a, paragraphs, sources, "deterministic_fallback") for a in fallback_annotations(paragraphs)]
        uncertainty.append("Deterministic sentence fallback used; atomicity, qualifiers, and subject-relation direction require agent review.")
        change_log.append("Used source-sentence fallback because annotations.json was absent.")
    elif raw_annotations:
        change_log.append("Used agent annotations as the authoritative assertion set; no duplicate fallback assertions were added.")
    nanopubs = _deduplicate(nanopubs)

    if not paragraphs:
        uncertainty.append("No readable paper text was detected; missing material and extraction failure are not scientific findings.")
    unsupported = sum(n["support_status"] in ("unsupported", "conflict", "needs_review") for n in nanopubs)
    if unsupported:
        uncertainty.append("%d assertions are unsupported, conflicting, or need review; inspect per-assertion quality." % unsupported)

    if not nanopubs:
        status = "unable_to_determine" if not paragraphs else "partial"
    elif used_fallback or unsupported or extraction_errors or malformed_annotations or invalid_annotations:
        status = "partial"
    else:
        status = "complete"
    change_log.append("Verified every evidence quote against its cited source location; unverified quotes remain marked.")

    export = {
        "schema": "nanopub/v3",
        "workflow_version": WORKFLOW_VERSION,
        "case_id": case_id,
        "sources": sources,
        "nanopublications": nanopubs,
        "stats": {
            "assertions": len(nanopubs),
            "direct": sum(n["support_status"] == "direct" for n in nanopubs),
            "inferred": sum(n["support_status"] == "inferred" for n in nanopubs),
            "needs_review_or_unsupported": unsupported,
        },
    }
    validation = validate_export(export)
    if not validation["valid"]:
        status = "partial"
        uncertainty.append("Internal serialization validation failed; inspect validation_report.json.")
    export["validation"] = validation
    write_json(os.path.join(args.output, "nanopubs.json"), export)
    write_json(os.path.join(args.output, "validation_report.json"), validation)
    result = build_result(contract, case_id, status, sources, list(dict.fromkeys(uncertainty)), change_log, nanopubs, validation)
    write_json(os.path.join(args.output, "result.json"), result)
    print(json.dumps({"status": result["status"], "paragraphs": len(paragraphs), "assertions": len(nanopubs), "valid": validation["valid"]}, ensure_ascii=False))
    return 0 if validation["valid"] else 2


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="/input")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--no-fallback", action="store_true", help="Do not create source-sentence candidates when annotations are absent.")
    parser.add_argument("--validate-only", help="Validate an existing nanopubs.json and exit.")
    args = parser.parse_args(argv)
    if args.validate_only:
        report = validate_export(_loadj(args.validate_only))
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["valid"] else 1
    try:
        return run(args)
    except Exception as exc:  # Preserve a parseable partial deliverable on unexpected failure.
        os.makedirs(args.output, exist_ok=True)
        failure = {
            "case_id": None,
            "status": "partial",
            "output_contract": {},
            "sources": [],
            "uncertainty": ["Unexpected %s: %s" % (type(exc).__name__, str(exc))],
            "change_log": ["Stopped at unexpected failure; no missing values were fabricated."],
            "nanopublications": [],
            "validation": {"valid": False, "errors": [type(exc).__name__], "warnings": [], "assertions_checked": 0},
        }
        write_json(os.path.join(args.output, "result.json"), failure)
        print(json.dumps({"status": "partial", "error": type(exc).__name__}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
