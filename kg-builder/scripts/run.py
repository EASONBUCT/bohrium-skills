#!/usr/bin/env python3
"""Build and query an evidence-bound graph from two independent JATS papers.

The agent may provide work/annotations.json.  Its scientific content is used,
but its evidence and query results are never trusted without verification:
quotes must occur in the cited source paragraph and queries are executed here.
Paragraph locators are JATS paragraph IDs, never PDF page numbers.
"""

import argparse
import copy
import csv
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET


# ---------------------------------------------------------------------------
# Input and output-contract handling


def _read(path):
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=encoding) as handle:
                return handle.read()
        except (OSError, UnicodeError):
            continue
    return ""


def _loadj(path):
    try:
        return json.loads(_read(path))
    except (ValueError, TypeError):
        return None


def discover(root):
    out = {}
    if not os.path.isdir(root):
        return out
    for directory, _subdirs, filenames in os.walk(root):
        for filename in filenames:
            # Prefer the shallowest representation when a format is repeated.
            path = os.path.join(directory, filename)
            key = filename.lower()
            if key not in out or len(path) < len(out[key]):
                out[key] = path
    return out


def _balanced_json(text, start):
    pairs = {"{": "}", "[": "]"}
    opening = text[start]
    stack, quoted, escaped = [pairs[opening]], False, False
    for index in range(start + 1, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in pairs:
            stack.append(pairs[char])
        elif stack and char == stack[-1]:
            stack.pop()
            if not stack:
                return text[start:index + 1]
    return None


def contract_from(files, case):
    contract = {}
    raw = case.get("output_contract") if isinstance(case, dict) else None
    if isinstance(raw, (dict, list)):
        contract = copy.deepcopy(raw)
    markdown = _read(files.get("task.md", ""))
    assigned = []
    if isinstance(contract, dict):
        for match in re.finditer(r'"output_contract"\s*:\s*', markdown):
            start = match.end()
            if start < len(markdown) and markdown[start] in "[{":
                fragment = _balanced_json(markdown, start)
                try:
                    value = json.loads(fragment) if fragment else None
                    if isinstance(value, dict):
                        assigned.append(value)
                except (ValueError, TypeError):
                    pass
        for value in assigned:
            contract.update(value)
        if not assigned and not contract:
            for match in re.finditer(r'```json\s*(.*?)```', markdown, re.S):
                try:
                    value = json.loads(match.group(1))
                    if isinstance(value, dict):
                        nested = value.get("output_contract")
                        contract.update(nested if isinstance(nested, dict) else value)
                except (ValueError, TypeError):
                    pass
    return contract


def _contract_default(spec):
    if isinstance(spec, str) and spec.lower() in (
            "string", "str", "text", "number", "integer", "boolean", "array", "object"):
        shorthand = spec.lower()
        if shorthand == "array":
            return []
        if shorthand == "object":
            return {}
        return None
    if isinstance(spec, dict) and "type" in spec:
        kind = spec.get("type")
        if kind == "array":
            return []
        if kind == "object":
            props = spec.get("properties")
            if isinstance(props, dict):
                return {key: _contract_default(value) for key, value in props.items()}
            return {}
        if kind == "boolean":
            return None
        return None
    if isinstance(spec, dict) and isinstance(spec.get("properties"), dict):
        return {key: _contract_default(value) for key, value in spec["properties"].items()}
    return copy.deepcopy(spec)


def contract_result(contract):
    """Create honest empty values while retaining every contracted field."""
    if isinstance(contract, list):
        out = {}
        for item in contract:
            if isinstance(item, str):
                out[item] = None
            elif isinstance(item, dict) and item.get("name"):
                out[str(item["name"])] = _contract_default(item)
        return out
    if not isinstance(contract, dict):
        return {}
    props = contract.get("properties")
    if isinstance(props, dict):
        out = {key: _contract_default(spec) for key, spec in props.items()}
    else:
        reserved = {"$schema", "$id", "title", "description", "required", "type"}
        out = {key: _contract_default(value) for key, value in contract.items()
               if key not in reserved}
    if isinstance(contract.get("required"), list):
        for key in contract["required"]:
            if isinstance(key, str):
                out.setdefault(key, None)
    return out


def honor_contract_types(result, contract):
    """Keep contracted fields present and avoid obvious top-level type mismatches."""
    if not isinstance(contract, dict):
        return result
    properties = contract.get("properties")
    if not isinstance(properties, dict):
        properties = {key: value for key, value in contract.items()
                      if isinstance(value, str) and value.lower() in
                      ("string", "str", "text", "number", "integer", "boolean", "array", "object")}
    for key, spec in properties.items():
        expected = spec.get("type") if isinstance(spec, dict) else spec
        expected = str(expected or "").lower()
        value = result.get(key)
        if value is None:
            continue
        if expected in ("string", "str", "text") and not isinstance(value, str):
            if key in ("graph", "graph_json"):
                result[key] = "graph.json"
            elif key in ("editable_graph", "graphml"):
                result[key] = "graph.graphml"
            elif isinstance(value, (dict, list)):
                result[key] = json.dumps(value, ensure_ascii=False)
            else:
                result[key] = str(value)
        elif expected == "array" and not isinstance(value, list):
            if key == "sources" and isinstance(value, dict):
                result[key] = value.get("source_ids", [])
            else:
                result[key] = [value]
        elif expected == "object" and not isinstance(value, dict):
            result[key] = {"value": value}
    return result


# ---------------------------------------------------------------------------


def as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("sources", "papers", "documents", "paragraphs", "items",
                    "entries", "records", "sections"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def text_of(paragraph):
    if isinstance(paragraph, str):
        return paragraph
    if not isinstance(paragraph, dict):
        return ""
    for key in ("text", "content", "body", "paragraph", "para", "value", "title"):
        if isinstance(paragraph.get(key), str):
            return paragraph[key]
    return ""


def pid_of(paragraph):
    if isinstance(paragraph, dict):
        for key in ("paragraph_id", "para_id", "id", "pid", "jats_id", "paragraphId"):
            if paragraph.get(key) is not None and str(paragraph.get(key)).strip():
                return str(paragraph[key]).strip()
    # A missing JATS ID remains missing; a synthetic page/paragraph is not evidence.
    return ""


def sid_of(paragraph, default=""):
    if isinstance(paragraph, dict):
        for key in ("source_id", "source", "paper_id", "paper", "doc_id", "doi"):
            if paragraph.get(key) is not None and str(paragraph.get(key)).strip():
                return str(paragraph[key]).strip()
    return default


def _norm_doi(value):
    value = str(value or "").strip().lower()
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value)
    value = re.sub(r"^doi\s*:\s*", "", value)
    return value.rstrip(" .;")


def _norm_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _manifest_records(manifest):
    if isinstance(manifest, list):
        return manifest
    if not isinstance(manifest, dict):
        return []
    records = as_list(manifest)
    if records:
        return records
    out = []
    for role in ("primary", "secondary"):
        value = manifest.get(role)
        if isinstance(value, dict):
            record = dict(value)
            record.setdefault("source_id", role)
            out.append(record)
    return out


def _record_hash(record):
    for key in ("source_hash", "content_hash", "sha256", "hash"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
        if isinstance(value, dict):
            for subkey in ("sha256", "value", "hash"):
                if value.get(subkey):
                    return str(value[subkey]).strip().lower()
    return ""


def _paper_identity(record, index):
    doi = _norm_doi(record.get("doi"))
    if doi:
        return "doi:" + doi
    content_hash = _record_hash(record)
    if content_hash:
        return "hash:" + content_hash
    title = _norm_text(record.get("title"))
    authors = _norm_text(record.get("authors", record.get("author", "")))
    if title:
        # Fallback only; independent papers normally have distinct DOI/hash IDs.
        return "title-authors:" + title + "|" + authors
    return "manifest-record:%d" % index


def load_papers(files):
    """Load metadata per paper and collapse repeated DOI/hash representations."""
    manifest = _loadj(files.get("corpus-manifest.json", ""))
    records = _manifest_records(manifest)
    papers, by_identity = [], {}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            continue
        identity = _paper_identity(record, index)
        role = str(record.get("role") or "").strip().lower()
        source_id = str(record.get("source_id") or record.get("id") or
                          (role if role in ("primary", "secondary") else "") or
                          record.get("doi") or "paper-%d" % (index + 1)).strip()
        paper = {
            "source_id": source_id,
            "title": record.get("title", ""),
            "authors": record.get("authors", record.get("author", "")),
            "doi": record.get("doi", ""),
            "license": record.get("license", record.get("licence", "")),
            "source_hash": _record_hash(record),
            "identity_key": identity,
            "representations": [],
            "aliases": [source_id],
        }
        if paper["doi"]:
            paper["aliases"].extend([paper["doi"], _norm_doi(paper["doi"]),
                                     "https://doi.org/" + _norm_doi(paper["doi"])])
        if identity in by_identity:
            existing = by_identity[identity]
            existing["representations"].append({
                "source_id": source_id,
                "format": record.get("format", record.get("type", "")),
                "path": record.get("path", record.get("file", "")),
            })
            existing["aliases"].extend(paper["aliases"])
            for field in ("title", "authors", "doi", "license", "source_hash"):
                if not existing.get(field) and paper.get(field):
                    existing[field] = paper[field]
            continue
        paper["representations"].append({
            "source_id": source_id,
            "format": record.get("format", record.get("type", "")),
            "path": record.get("path", record.get("file", "")),
        })
        by_identity[identity] = paper
        papers.append(paper)

    # The per-paper files are authoritative for text.  Missing metadata stays
    # blank; root case DOI/title/authors are deliberately never consulted.
    for index, filename in enumerate(("primary-material.json", "secondary-material.json")):
        if filename not in files:
            continue
        if len(papers) <= index:
            role = "primary" if index == 0 else "secondary"
            data = _loadj(files[filename])
            metadata = data if isinstance(data, dict) else {}
            papers.append({
                "source_id": role,
                "title": metadata.get("title", ""),
                "authors": metadata.get("authors", metadata.get("author", "")),
                "doi": metadata.get("doi", ""),
                "license": metadata.get("license", metadata.get("licence", "")),
                "source_hash": _record_hash(metadata),
                "identity_key": ("doi:" + _norm_doi(metadata.get("doi"))
                                 if metadata.get("doi") else "file-role:" + role),
                "representations": [{"source_id": role, "format": "json", "path": filename}],
                "aliases": [role],
            })
    for index, paper in enumerate(papers):
        role = "primary" if index == 0 else ("secondary" if index == 1 else "paper-%d" % (index + 1))
        paper["aliases"].extend([role, "paper%d" % (index + 1), "paper-%d" % (index + 1)])
        paper["aliases"] = sorted(set(str(x) for x in paper["aliases"] if str(x).strip()))
    return papers


def _source_aliases(papers):
    aliases = {}
    for paper in papers:
        for alias in paper.get("aliases", []) + [paper["source_id"]]:
            aliases[_norm_text(alias)] = paper["source_id"]
            if _norm_doi(alias):
                aliases[_norm_doi(alias)] = paper["source_id"]
    return aliases


def canonical_source(value, papers, default=""):
    raw = str(value or default or "").strip()
    if not raw:
        return ""
    aliases = _source_aliases(papers)
    return aliases.get(_norm_text(raw), aliases.get(_norm_doi(raw), raw))


def _paragraph_records(data, inherited_source=""):
    """Yield paragraph dictionaries, including papers:[{paragraphs:[...]}]."""
    if isinstance(data, list):
        for item in data:
            for record in _paragraph_records(item, inherited_source):
                yield record
        return
    if not isinstance(data, dict):
        if isinstance(data, str):
            yield {"text": data, "source_id": inherited_source}
        return
    if text_of(data) and any(key in data for key in
                             ("paragraph_id", "para_id", "pid", "jats_id", "paragraphId")):
        record = dict(data)
        if inherited_source and not sid_of(record):
            record["source_id"] = inherited_source
        yield record
        return
    for key in ("paragraphs", "items", "entries", "records", "sections"):
        if isinstance(data.get(key), list):
            for item in data[key]:
                for record in _paragraph_records(item, sid_of(data, inherited_source)):
                    yield record
            return
    for key in ("papers", "documents", "sources"):
        if isinstance(data.get(key), list):
            for item in data[key]:
                for record in _paragraph_records(item, sid_of(data, inherited_source)):
                    yield record
            return
    if text_of(data):
        record = dict(data)
        if inherited_source and not sid_of(record):
            record["source_id"] = inherited_source
        yield record


def load_paragraphs(files, papers):
    """Load authoritative per-paper text first and de-duplicate file formats."""
    aliases = _source_aliases(papers)
    candidates = []
    for index, filename in enumerate(("primary-material.json", "secondary-material.json")):
        if filename not in files or index >= len(papers):
            continue
        data = _loadj(files.get(filename, ""))
        if data is None:
            continue
        forced = papers[index]["source_id"]
        for position, item in enumerate(_paragraph_records(data, forced)):
            candidates.append({
                "source_id": forced,  # never inherit root/other-paper metadata
                "paragraph_id": pid_of(item),
                "text": text_of(item),
                "origin": filename,
                "position": position,
            })
    index_data = _loadj(files.get("material.json", ""))
    if index_data is not None:
        for position, item in enumerate(_paragraph_records(index_data)):
            raw_sid = sid_of(item, papers[0]["source_id"] if papers else "primary")
            sid = aliases.get(_norm_text(raw_sid), aliases.get(_norm_doi(raw_sid), raw_sid))
            candidates.append({"source_id": sid, "paragraph_id": pid_of(item),
                               "text": text_of(item), "origin": "material.json",
                               "position": position})

    if not candidates:
        for filename, path in sorted(files.items()):
            if not filename.endswith(".json") or filename in ("case.json", "corpus-manifest.json"):
                continue
            data = _loadj(path)
            for position, item in enumerate(_paragraph_records(data)):
                if text_of(item).strip():
                    candidates.append({"source_id": sid_of(item, "primary"),
                                       "paragraph_id": pid_of(item), "text": text_of(item),
                                       "origin": filename, "position": position})
            if candidates:
                break

    paragraphs, seen_exact, seen_format_text = [], set(), {}
    for paragraph in candidates:
        text = paragraph["text"].strip()
        if not text:
            continue
        paragraph["text"] = text
        exact = (paragraph["source_id"], paragraph["paragraph_id"], text)
        if exact in seen_exact:
            continue
        seen_exact.add(exact)
        # Same source + same substantive text in another file is another format,
        # not another paper or another evidentiary paragraph.
        text_key = (paragraph["source_id"], _norm_text(text))
        prior = seen_format_text.get(text_key)
        if (prior is not None and len(text) >= 40 and prior["origin"] != paragraph["origin"]):
            prior.setdefault("alternate_locators", []).append({
                "paragraph_id": paragraph["paragraph_id"], "origin": paragraph["origin"]
            })
            continue
        seen_format_text[text_key] = paragraph
        paragraphs.append(paragraph)
    return paragraphs


def paragraph_index(paragraphs):
    out = {}
    for paragraph in paragraphs:
        # Per-paper files were loaded first and therefore win over the index.
        out.setdefault((paragraph["source_id"], paragraph["paragraph_id"]), paragraph["text"])
    return out


# ---------------------------------------------------------------------------
# Independent evidence validation and graph construction


def quote_of(text, term, width=180):
    match = re.search(re.escape(str(term)), text, re.I)
    if not match:
        return ""
    start = max(0, match.start() - 35)
    end = min(len(text), max(match.end() + 80, match.start() + width))
    return text[start:end].strip()


def verified_quote(text, quote, max_length=320):
    """Return the exact source substring, allowing only whitespace normalization."""
    quote = str(quote or "").strip()
    if not quote or len(quote) > max_length or not text:
        return ""
    if quote in text:
        return quote
    pattern = r"\s+".join(re.escape(part) for part in quote.split())
    match = re.search(pattern, text)
    return match.group(0) if match and len(match.group(0)) <= max_length else ""


def _paragraph_text(index, source_id, paragraph_id):
    return index.get((source_id, paragraph_id), "")


def extract_acronyms(text):
    out = []
    for match in re.finditer(r"\b([A-Z][a-zA-Z\- ]{1,40}?)\s*\(([A-Z][A-Z0-9]{1,10})\)", text):
        out.append({"label": match.group(2), "full": match.group(1).strip(), "type": "term"})
    return out


def extract_candidate_terms(text):
    candidates = []
    for acronym in extract_acronyms(text):
        candidates.append({"label": acronym["label"], "type": "term", "full": acronym["full"]})
    for match in re.finditer(r"\b[A-Z][a-z]+(?:[ \-][A-Z][a-z]+){1,3}\b", text):
        candidates.append({"label": match.group(0), "type": "method"})
    for match in re.finditer(r"\b\d+(?:\.\d+)?\s*(?:%|nm|µm|°C|mm|kg|g|s|ms|mL|mol|Hz|GHz|m|cm)\b", text):
        candidates.append({"label": match.group(0), "type": "metric"})
    return candidates


SCOPE_FIELDS = ("condition", "sample", "sample_id", "dataset", "dataset_id",
                "model_instance_id", "object_id", "granularity", "value", "unit",
                "numeric_result", "result_scope")


def _scope(node):
    return {key: copy.deepcopy(node[key]) for key in SCOPE_FIELDS if key in node}


def _scope_signature(value):
    return json.dumps(_scope(value), ensure_ascii=False, sort_keys=True, default=str)


def _unique_id(preferred, used, prefix):
    candidate = str(preferred or "").strip()
    if not candidate or candidate in used:
        candidate = "%s%d" % (prefix, len(used))
        suffix = 2
        while candidate in used:
            candidate = "%s%d-%d" % (prefix, len(used), suffix)
            suffix += 1
    used.add(candidate)
    return candidate


def build_nodes(paragraphs, annotations, papers):
    nodes, rejected, used_ids, seen = [], [], set(), set()
    index = paragraph_index(paragraphs)
    annotated = (annotations or {}).get("nodes", []) if isinstance(annotations, dict) else []
    if isinstance(annotated, dict):
        annotated = annotated.get("nodes", annotated.get("items", []))

    def add_node(label, node_type, source_id, paragraph_id, quote, original=None, fallback=False):
        original = original if isinstance(original, dict) else {}
        source_id = canonical_source(source_id, papers)
        paragraph_id = str(paragraph_id or "").strip()
        surface = str(original.get("surface") or label or "").strip()
        text = _paragraph_text(index, source_id, paragraph_id)
        reason = ""
        if not str(label or "").strip() or not source_id or not paragraph_id:
            reason = "label, source_id and JATS paragraph_id are required"
        elif not text:
            reason = "cited source_id/paragraph_id does not exist"
        else:
            quote = quote or (quote_of(text, surface) if fallback or original.get("quote") is None else "")
            quote = verified_quote(text, quote)
            if not quote:
                reason = "quote is absent, too long, or not verbatim in the cited paragraph"
            elif not _norm_text(surface) or _norm_text(surface) not in _norm_text(text):
                reason = "entity surface form does not occur in the cited paragraph"
        if reason:
            rejected.append({"kind": "node", "label": str(label or ""), "source_id": source_id,
                             "paragraph_id": paragraph_id, "reason": reason})
            return None
        signature = (str(label).casefold(), str(node_type), source_id, paragraph_id,
                     _scope_signature(original))
        if signature in seen:
            return None
        seen.add(signature)
        node_id = _unique_id(original.get("id"), used_ids, "n")
        evidence = {"source_id": source_id, "paragraph_id": paragraph_id,
                    "quote": quote, "surface": surface,
                    "locator_type": "JATS paragraph_id"}
        node = {"id": node_id, "label": str(label).strip(),
                "type": str(node_type or "entity"),
                "source_id": source_id, "paragraph_id": paragraph_id, "quote": quote,
                "surface": surface, "locator_type": "JATS paragraph_id",
                "mentions": [evidence]}
        node.update(_scope(original))
        nodes.append(node)
        return node

    for item in annotated if isinstance(annotated, list) else []:
        if not isinstance(item, dict):
            continue
        label = item.get("label") or item.get("name") or ""
        # Missing evidence is rejected, not defaulted to the primary paper.
        add_node(label, item.get("type", "entity"), item.get("source_id", ""),
                 item.get("paragraph_id", ""), item.get("quote", ""), item)

    if not nodes:
        for paragraph in paragraphs:
            if not paragraph["paragraph_id"]:
                continue
            for term in extract_candidate_terms(paragraph["text"])[:8]:
                add_node(term["label"], term["type"], paragraph["source_id"],
                         paragraph["paragraph_id"], "", term, fallback=True)
    return nodes, rejected


def _node_label_forms(node):
    forms = {_norm_text(node.get("label")), _norm_text(node.get("surface"))}
    for mention in node.get("mentions", []):
        forms.add(_norm_text(mention.get("surface")))
    return {form for form in forms if form}


def _resolve_endpoint(value, nodes, source_id, paragraph_id="", explicit_id=""):
    if explicit_id:
        matches = [node for node in nodes if node["id"] == explicit_id]
    else:
        normalized = _norm_text(value)
        matches = [node for node in nodes
                   if node["source_id"] == source_id and normalized in _node_label_forms(node)]
    matches = [node for node in matches if node["source_id"] == source_id]
    if not matches:
        return None, "endpoint is missing or belongs to another paper"
    same_paragraph = [node for node in matches if node["paragraph_id"] == paragraph_id]
    if len(same_paragraph) == 1:
        return same_paragraph[0], ""
    if len(matches) == 1:
        return matches[0], ""
    return None, "ambiguous endpoint; provide source_node_id/target_node_id"


RELATION_VERBS = {
    "uses": "uses", "use": "uses", "used": "uses", "utilizes": "uses", "utilized": "uses",
    "improves": "improves", "improve": "improves", "improved": "improves",
    "reduces": "reduces", "reduce": "reduces", "reduced": "reduces",
    "outperforms": "outperforms", "outperform": "outperforms", "outperformed": "outperforms",
    "compares": "compares", "compared": "compares",
    "achieves": "achieves", "achieve": "achieves", "achieved": "achieves",
    "shows": "shows", "show": "shows", "showed": "shows",
    "requires": "requires", "require": "requires",
    "proposes": "proposes", "propose": "proposes", "proposed": "proposes",
    "applies": "applied_to", "applied": "applied_to",
    "increases": "increases", "increase": "increases", "increased": "increases",
}


def build_edges(nodes, paragraphs, annotations, papers):
    edges, rejected, used_ids = [], [], set()
    index = paragraph_index(paragraphs)
    annotated = (annotations or {}).get("relations", []) if isinstance(annotations, dict) else []
    if isinstance(annotations, dict) and not annotated:
        annotated = annotations.get("edges", [])
    if isinstance(annotated, dict):
        annotated = annotated.get("edges", annotated.get("relations", []))

    def add_edge(source, target, relation_type, direction, condition, source_id,
                 paragraph_id, quote, original=None, strength="direct"):
        original = original if isinstance(original, dict) else {}
        source_id = canonical_source(source_id, papers)
        paragraph_id = str(paragraph_id or "").strip()
        text = _paragraph_text(index, source_id, paragraph_id)
        quote = verified_quote(text, quote)
        if not source or not target:
            return False
        if not source_id or not paragraph_id or not text or not quote:
            rejected.append({"kind": "edge", "source_id": source_id, "paragraph_id": paragraph_id,
                             "reason": "edge requires its own valid source_id, JATS paragraph_id and short quote"})
            return False
        if source["source_id"] != source_id or target["source_id"] != source_id:
            rejected.append({"kind": "edge", "source_id": source_id, "paragraph_id": paragraph_id,
                             "reason": "one-paragraph edge cannot join different papers; use a conflict/alignment record"})
            return False
        if strength not in ("direct", "inferred"):
            rejected.append({"kind": "edge", "source_id": source_id, "paragraph_id": paragraph_id,
                             "reason": "unsupported evidence strength"})
            return False
        evidence = {"source_id": source_id, "paragraph_id": paragraph_id, "quote": quote,
                    "strength": strength, "locator_type": "JATS paragraph_id"}
        edge_id = _unique_id(original.get("id"), used_ids, "e")
        edge = {"id": edge_id, "source": source["id"], "target": target["id"],
                "type": str(relation_type or "related"),
                "direction": str(direction or "forward"),
                "condition": str(condition if condition not in (None, "") else "not reported"),
                "condition_reported": condition not in (None, ""),
                "source_id": source_id, "paragraph_id": paragraph_id, "quote": quote,
                "locator_type": "JATS paragraph_id", "evidence_strength": strength,
                "evidence": [evidence]}
        edge.update(_scope(original))
        # The explicit condition above is authoritative even when scope was copied.
        edge["condition"] = str(condition if condition not in (None, "") else "not reported")
        edges.append(edge)
        return True

    for item in annotated if isinstance(annotated, list) else []:
        if not isinstance(item, dict):
            continue
        source_id = canonical_source(item.get("source_id", ""), papers)
        paragraph_id = str(item.get("paragraph_id") or "").strip()
        source, source_error = _resolve_endpoint(
            item.get("source") or item.get("from"), nodes, source_id, paragraph_id,
            item.get("source_node_id") or item.get("source_node") or "")
        target, target_error = _resolve_endpoint(
            item.get("target") or item.get("to"), nodes, source_id, paragraph_id,
            item.get("target_node_id") or item.get("target_node") or "")
        if not source or not target:
            rejected.append({"kind": "edge", "source_id": source_id, "paragraph_id": paragraph_id,
                             "reason": "; ".join(x for x in (source_error, target_error) if x)})
            continue
        add_edge(source, target, item.get("type", "related"), item.get("direction", "forward"),
                 item.get("condition", ""), source_id, paragraph_id, item.get("quote", ""),
                 item, item.get("evidence_strength", item.get("strength", "direct")))

    # Conservative fallback: source label and target label must occur in the same
    # sentence with the relation verb between them.  Co-occurrence alone is not enough.
    if not edges:
        node_pairs = {}
        for node in nodes:
            node_pairs.setdefault((node["source_id"], node["paragraph_id"]), []).append(node)
        for paragraph in paragraphs:
            key = (paragraph["source_id"], paragraph["paragraph_id"])
            candidates = node_pairs.get(key, [])
            if len(candidates) < 2:
                continue
            text = paragraph["text"]
            for sentence_match in re.finditer(r"[^.!?\n]+[.!?]?", text):
                sentence = sentence_match.group(0).strip()
                if len(sentence) > 320 or re.search(r"\b(?:may|might|could|potentially)\b", sentence, re.I):
                    continue
                for verb, relation_type in RELATION_VERBS.items():
                    verb_match = re.search(r"\b" + re.escape(verb) + r"\b", sentence, re.I)
                    if not verb_match:
                        continue
                    before, after = sentence[:verb_match.start()], sentence[verb_match.end():]
                    sources = [node for node in candidates
                               if any(form and re.search(r"\b" + re.escape(form) + r"\b", before, re.I)
                                      for form in _node_label_forms(node))]
                    targets = [node for node in candidates
                               if any(form and re.search(r"\b" + re.escape(form) + r"\b", after, re.I)
                                      for form in _node_label_forms(node))]
                    if len(sources) == 1 and len(targets) == 1 and sources[0]["id"] != targets[0]["id"]:
                        add_edge(sources[0], targets[0], relation_type, "forward", "",
                                 paragraph["source_id"], paragraph["paragraph_id"], sentence,
                                 {"evidence_strength": "direct"}, "direct")
                    break
    return edges, rejected


# ---------------------------------------------------------------------------
# Conservative cross-paper alignment and explicit non-merge decisions


def _valid_alignment_evidence(items, papers, index):
    evidence, errors = [], []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        source_id = canonical_source(item.get("source_id", ""), papers)
        paragraph_id = str(item.get("paragraph_id") or "").strip()
        text = _paragraph_text(index, source_id, paragraph_id)
        quote = verified_quote(text, item.get("quote", ""))
        if not text or not quote:
            errors.append("invalid alignment evidence at %s/%s" % (source_id, paragraph_id))
            continue
        evidence.append({"source_id": source_id, "paragraph_id": paragraph_id, "quote": quote,
                         "locator_type": "JATS paragraph_id"})
    return evidence, errors


def _resolve_members(record, nodes, papers):
    members = record.get("members", record.get("nodes", [])) if isinstance(record, dict) else []
    resolved = []
    if isinstance(members, list):
        for member in members:
            if isinstance(member, str):
                by_id = [node for node in nodes if node["id"] == member]
                resolved.extend(by_id[:1])
                continue
            if not isinstance(member, dict):
                continue
            if member.get("node_id") or member.get("id"):
                node_id = member.get("node_id") or member.get("id")
                match = [node for node in nodes if node["id"] == node_id]
            else:
                source_id = canonical_source(member.get("source_id", ""), papers)
                label = _norm_text(member.get("label") or member.get("term"))
                match = [node for node in nodes if node["source_id"] == source_id
                         and label in _node_label_forms(node)]
                if member.get("paragraph_id"):
                    match = [node for node in match
                             if node["paragraph_id"] == str(member["paragraph_id"])]
            if len(match) == 1 and match[0] not in resolved:
                resolved.append(match[0])
            elif len(match) > 1:
                return [], "ambiguous alignment member; specify node_id or paragraph_id"
    if not resolved and isinstance(record, dict) and record.get("term") and record.get("canonical"):
        # Backward-compatible only when exactly two mention nodes resolve.  The
        # merge still needs explicit positive evidence and passes scope guards.
        terms = {_norm_text(record["term"]), _norm_text(record["canonical"])}
        resolved = [node for node in nodes if _node_label_forms(node) & terms]
    if len(resolved) < 2:
        return [], "at least two unambiguous member nodes are required"
    return resolved, ""


def _merge_block_reason(members, evidence):
    types = {node.get("type") for node in members}
    if len(types) > 1:
        return "member entity types differ"
    for node in members:
        granularity = str(node.get("granularity", "concept")).lower()
        if granularity not in ("", "concept", "class", "term"):
            return "instances/samples/datasets/conditions/results stay paper-specific"
    for field in ("sample_id", "dataset_id", "model_instance_id", "object_id",
                  "numeric_result", "result_scope"):
        values = [json.dumps(node[field], sort_keys=True, default=str) for node in members if field in node]
        if len(set(values)) > 1:
            return "member %s values differ" % field
    conditions = [_norm_text(node.get("condition")) for node in members if node.get("condition")]
    if len(set(conditions)) > 1:
        return "member conditions differ"
    source_ids = {node["source_id"] for node in members}
    if len(source_ids) > 1 and any("granularity" not in node for node in members):
        return "cross-paper merge requires explicit concept/class/term granularity on every member"
    if len(source_ids) > 1 and {item["source_id"] for item in evidence} != source_ids:
        return "cross-paper merge needs independent positive evidence in each paper"
    return ""


def apply_alignments(nodes, edges, annotations, papers, paragraphs):
    index = paragraph_index(paragraphs)
    requested = (annotations or {}).get("merges", []) if isinstance(annotations, dict) else []
    applied, rejected, non_merges = [], [], []
    for record in requested if isinstance(requested, list) else []:
        if not isinstance(record, dict):
            continue
        members, member_error = _resolve_members(record, nodes, papers)
        evidence, evidence_errors = _valid_alignment_evidence(
            record.get("evidence", record.get("identity_evidence", [])), papers, index)
        reason = str(record.get("reason", record.get("merge_justification", ""))).strip()
        kind = str(record.get("kind", "alias")).strip()
        block = member_error or _merge_block_reason(members, evidence) if members else member_error
        if members and len({node["source_id"] for node in members}) > 1:
            member_sources = {node["source_id"] for node in members}
            member_identities = {paper.get("identity_key") for paper in papers
                                 if paper["source_id"] in member_sources}
            fingerprints = set()
            for source_id in member_sources:
                source_text = "\n".join(sorted(_norm_text(p["text"]) for p in paragraphs
                                               if p["source_id"] == source_id and _norm_text(p["text"])))
                if source_text:
                    fingerprints.add(hashlib.sha256(source_text.encode("utf-8")).hexdigest())
            if len(member_identities) < 2 or len(fingerprints) == 1:
                block = "same-paper formats/content are not independent cross-paper identity evidence"
        if not members:
            block = member_error or "members did not resolve"
        elif not evidence:
            block = "positive verbatim identity evidence is required"
        elif not reason:
            block = "a merge justification is required"
        elif kind.lower() not in ("alias", "abbreviation", "same-identifier", "same_identifier", "explicit-identity"):
            block = "merge kind is not positive identity evidence"
        if evidence_errors and not block:
            block = "; ".join(evidence_errors)
        if block:
            item = {"kind": kind or "alias",
                    "nodes": [node["id"] for node in members],
                    "reason": block, "status": "rejected", "evidence": evidence}
            rejected.append(item)
            non_merges.append(dict(item, kind="rejected-merge"))
            continue
        keep = members[0]
        canonical = str(record.get("canonical") or keep["label"]).strip()
        old_ids = [node["id"] for node in members]
        mentions = []
        for node in members:
            mentions.extend(copy.deepcopy(node.get("mentions", [])))
        keep["label"] = canonical
        keep["mentions"] = mentions
        keep["source_ids"] = sorted({item["source_id"] for item in mentions})
        keep["merged_from"] = old_ids
        keep["merge_justification"] = reason
        keep["merge_kind"] = kind
        for node in members[1:]:
            nodes.remove(node)
        remap = {old_id: keep["id"] for old_id in old_ids}
        for edge in edges:
            edge["source"] = remap.get(edge["source"], edge["source"])
            edge["target"] = remap.get(edge["target"], edge["target"])
        applied.append({"kind": kind, "canonical": canonical, "canonical_node": keep["id"],
                        "nodes": old_ids, "merged_from": old_ids, "reason": reason,
                        "evidence": evidence, "status": "applied"})

    declared_non_merges = (annotations or {}).get("non_merges", []) if isinstance(annotations, dict) else []
    conflicts = (annotations or {}).get("conflicts", []) if isinstance(annotations, dict) else []
    normalized_conflicts = []
    for collection, target, default_kind in ((declared_non_merges, non_merges, "explicit-non-merge"),
                                             (conflicts, normalized_conflicts, "declared-conflict")):
        for record in collection if isinstance(collection, list) else []:
            if not isinstance(record, dict):
                continue
            item = copy.deepcopy(record)
            members, _error = _resolve_members(record, nodes, papers)
            if members:
                item["nodes"] = [node["id"] for node in members]
                item.setdefault("evidence", [copy.deepcopy(node["mentions"][0]) for node in members])
            item.setdefault("kind", default_kind)
            item.setdefault("reason", "kept separate; identity not established")
            target.append(item)

    # Shared strings across papers are explicit unresolved candidates, never auto-merges.
    by_surface = {}
    for node in nodes:
        for surface in _node_label_forms(node):
            by_surface.setdefault(surface, []).append(node)
    existing_pairs = {tuple(sorted(record.get("nodes", []))) for record in non_merges}
    for surface, candidates in sorted(by_surface.items()):
        source_ids = {node["source_id"] for node in candidates}
        if len(source_ids) < 2:
            continue
        for left_index, left in enumerate(candidates):
            for right in candidates[left_index + 1:]:
                if left["source_id"] == right["source_id"]:
                    continue
                pair = tuple(sorted((left["id"], right["id"])))
                if pair in existing_pairs:
                    continue
                existing_pairs.add(pair)
                non_merges.append({
                    "kind": "shared-term-not-proven-identical", "term": surface,
                    "nodes": list(pair),
                    "reason": "shared surface form is only a candidate; no validated cross-paper identity merge",
                    "evidence": [copy.deepcopy(left["mentions"][0]), copy.deepcopy(right["mentions"][0])],
                })
    return applied, rejected, non_merges, normalized_conflicts


# ---------------------------------------------------------------------------
# Actual query execution (annotation-supplied answers/evidence are ignored)


def _node_evidence(node):
    return [dict(copy.deepcopy(mention), node_id=node["id"]) for mention in node.get("mentions", [])]


def _edge_evidence(edge):
    evidence = copy.deepcopy(edge.get("evidence", []))
    if not evidence:
        evidence = [{"source_id": edge["source_id"], "paragraph_id": edge["paragraph_id"],
                     "quote": edge["quote"], "strength": edge.get("evidence_strength", "direct"),
                     "locator_type": "JATS paragraph_id"}]
    return [dict(item, edge_id=edge["id"]) for item in evidence]


def _query_result(query_id, label, query_type, parameters, result_nodes, result_edges):
    node_map = {node["id"]: node for node in result_nodes}
    edge_map = {edge["id"]: edge for edge in result_edges}
    evidence = []
    for edge in result_edges:
        evidence.extend(_edge_evidence(edge))
    if not evidence:
        for node in result_nodes:
            evidence.extend(_node_evidence(node))
    return {
        "id": query_id, "query": label, "query_type": query_type,
        "parameters": parameters, "status": "executed", "executed": True,
        "execution": "scripts/run.py:run_queries",
        "result_count": len(result_nodes) + len(result_edges),
        "result_node_count": len(result_nodes), "result_edge_count": len(result_edges),
        "result_nodes": list(node_map), "result_edges": list(edge_map),
        "result_subgraph": {"nodes": copy.deepcopy(result_nodes), "edges": copy.deepcopy(result_edges)},
        "evidence": evidence,
    }


def _execute_query(spec, nodes, edges, papers):
    query_type = str(spec.get("query_type") or spec.get("type") or spec.get("kind") or "label")
    source_id = canonical_source(spec.get("source_id", ""), papers) if spec.get("source_id") else ""
    result_nodes, result_edges = [], []
    if query_type in ("source_nodes", "paper_nodes", "source"):
        result_nodes = [node for node in nodes if not source_id or node["source_id"] == source_id
                        or source_id in node.get("source_ids", [])]
    elif query_type in ("relations", "edges"):
        result_edges = [edge for edge in edges
                        if (not source_id or edge["source_id"] == source_id)
                        and (not spec.get("relation_type") or edge["type"] == spec["relation_type"])]
        ids = {value for edge in result_edges for value in (edge["source"], edge["target"])}
        result_nodes = [node for node in nodes if node["id"] in ids]
    elif query_type in ("neighbors", "neighbours"):
        node_id = str(spec.get("node_id") or "")
        if not node_id:
            label = _norm_text(spec.get("label"))
            matches = [node for node in nodes if label in _node_label_forms(node)
                       and (not source_id or node["source_id"] == source_id)]
            node_id = matches[0]["id"] if len(matches) == 1 else ""
        result_edges = [edge for edge in edges if node_id and node_id in (edge["source"], edge["target"])]
        ids = {value for edge in result_edges for value in (edge["source"], edge["target"])}
        ids.add(node_id)
        result_nodes = [node for node in nodes if node["id"] in ids]
    elif query_type in ("shared_terms", "alignment_candidates"):
        forms = {}
        for node in nodes:
            for form in _node_label_forms(node):
                forms.setdefault(form, set()).add(node["source_id"])
        shared = {form for form, sources in forms.items() if len(sources) >= 2}
        result_nodes = [node for node in nodes if _node_label_forms(node) & shared]
    elif query_type in ("label", "search"):
        term = _norm_text(spec.get("term", spec.get("label", spec.get("query", ""))))
        result_nodes = [node for node in nodes
                        if term and any(term in form for form in _node_label_forms(node))]
    else:
        # An unknown query executes as an explicit no-match, never a hardcoded answer.
        result_nodes, result_edges = [], []
    return result_nodes, result_edges


def run_queries(nodes, edges, papers, annotations=None):
    requests = []
    if isinstance(annotations, dict) and isinstance(annotations.get("queries"), list):
        for item in annotations["queries"]:
            if isinstance(item, dict):
                requests.append({key: value for key, value in item.items()
                                 if key not in ("result", "results", "result_nodes", "result_edges",
                                                "result_subgraph", "evidence", "executed", "status")})
            elif isinstance(item, str):
                requests.append({"query_type": "label", "term": item, "query": item})
    defaults = []
    for paper in papers[:2]:
        defaults.append({"query_type": "source_nodes", "source_id": paper["source_id"],
                         "query": "List evidence-bound nodes for source %s" % paper["source_id"]})
    defaults.extend([
        {"query_type": "relations", "query": "List all directly evidenced relations and their evidence"},
        {"query_type": "shared_terms", "query": "Find cross-paper shared-term candidates without merging them"},
    ])
    if len(defaults) < 3:
        defaults.append({"query_type": "source_nodes", "query": "List all available evidence-bound nodes"})
    requests.extend(defaults)
    queries, seen = [], set()
    for spec in requests:
        query_type = str(spec.get("query_type") or spec.get("type") or spec.get("kind") or "label")
        source_id = canonical_source(spec.get("source_id", ""), papers) if spec.get("source_id") else ""
        signature = json.dumps({"query_type": query_type, "source_id": source_id,
                                "node_id": spec.get("node_id"), "label": spec.get("label"),
                                "term": spec.get("term"), "relation_type": spec.get("relation_type")},
                               sort_keys=True, default=str)
        if signature in seen:
            continue
        seen.add(signature)
        result_nodes, result_edges = _execute_query(spec, nodes, edges, papers)
        label = str(spec.get("query") or spec.get("term") or query_type)
        queries.append(_query_result("q%d" % (len(queries) + 1), label, query_type,
                                     {key: copy.deepcopy(value) for key, value in spec.items()
                                      if key not in ("query", "query_type", "type", "kind")},
                                     result_nodes, result_edges))
    return queries


# ---------------------------------------------------------------------------
# Serialization and audit


def _public_paper(paper):
    return {key: copy.deepcopy(value) for key, value in paper.items() if key != "identity_key"}


def _corpus_audit(papers, paragraphs):
    fingerprints = {}
    for paper in papers:
        texts = sorted(_norm_text(p["text"]) for p in paragraphs
                       if p["source_id"] == paper["source_id"] and _norm_text(p["text"]))
        if texts:
            digest = hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()
            fingerprints.setdefault(digest, []).append(paper["source_id"])
    duplicate_content = [sources for sources in fingerprints.values() if len(sources) > 1]
    distinct_identities = {paper.get("identity_key") for paper in papers}
    independent = len(papers) >= 2 and not duplicate_content and len(distinct_identities) >= 2
    warnings = []
    if len(papers) < 2:
        warnings.append("fewer than two distinct manifest/file paper identities")
    if duplicate_content:
        warnings.append("identical full text under multiple source IDs is one paper, not two: %s" % duplicate_content)
    if any(len(paper.get("representations", [])) > 1 for paper in papers):
        warnings.append("multiple manifest representations with the same DOI/hash were grouped as one paper")
    missing_ids = sorted({p["source_id"] for p in paragraphs if not p["paragraph_id"]})
    if missing_ids:
        warnings.append("paragraphs without JATS paragraph_id cannot support substantive nodes: %s" % missing_ids)
    return {"independent_two_paper_input": independent,
            "independent_paper_count": len(papers) if independent else min(len(papers), 1),
            "duplicate_content_groups": duplicate_content, "warnings": warnings}


def _write_csv(path, fieldnames, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: (json.dumps(row.get(key), ensure_ascii=False)
                                   if isinstance(row.get(key), (dict, list)) else row.get(key, ""))
                             for key in fieldnames})


def export_graph(output, graph):
    with open(os.path.join(output, "graph.json"), "w", encoding="utf-8") as handle:
        json.dump(graph, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(output, "queries.json"), "w", encoding="utf-8") as handle:
        json.dump(graph["queries"], handle, ensure_ascii=False, indent=2)
    _write_csv(os.path.join(output, "nodes.csv"),
               ["id", "label", "type", "source_id", "paragraph_id", "quote", "locator_type",
                "condition", "sample_id", "dataset_id", "numeric_result", "mentions", "merged_from"],
               graph["nodes"])
    _write_csv(os.path.join(output, "edges.csv"),
               ["id", "source", "target", "type", "direction", "condition", "source_id",
                "paragraph_id", "quote", "locator_type", "evidence_strength", "evidence"],
               graph["edges"])

    namespace = "http://graphml.graphdrawing.org/xmlns"
    ET.register_namespace("", namespace)
    root = ET.Element("{%s}graphml" % namespace)
    graphml_keys = {}
    for domain, names in (("node", ("label", "type", "source_id", "paragraph_id", "quote",
                                    "locator_type", "mentions_json", "condition", "numeric_result")),
                          ("edge", ("type", "direction", "condition", "source_id", "paragraph_id",
                                    "quote", "locator_type", "evidence_json"))):
        for name in names:
            key_id = domain + "_" + name
            graphml_keys[(domain, name)] = key_id
            ET.SubElement(root, "{%s}key" % namespace, {
                "id": key_id, "for": domain, "attr.name": name, "attr.type": "string"})
    graph_element = ET.SubElement(root, "{%s}graph" % namespace,
                                  {"id": "kg-builder", "edgedefault": "directed"})
    for node in graph["nodes"]:
        element = ET.SubElement(graph_element, "{%s}node" % namespace, {"id": node["id"]})
        values = {"label": node.get("label", ""), "type": node.get("type", ""),
                  "source_id": node.get("source_id", ""), "paragraph_id": node.get("paragraph_id", ""),
                  "quote": node.get("quote", ""), "locator_type": "JATS paragraph_id",
                  "mentions_json": json.dumps(node.get("mentions", []), ensure_ascii=False),
                  "condition": node.get("condition", ""),
                  "numeric_result": json.dumps(node.get("numeric_result", ""), ensure_ascii=False)}
        for name, value in values.items():
            ET.SubElement(element, "{%s}data" % namespace,
                          {"key": graphml_keys[("node", name)]}).text = str(value)
    for edge in graph["edges"]:
        element = ET.SubElement(graph_element, "{%s}edge" % namespace,
                                {"id": edge["id"], "source": edge["source"], "target": edge["target"]})
        values = {"type": edge.get("type", ""), "direction": edge.get("direction", ""),
                  "condition": edge.get("condition", ""), "source_id": edge.get("source_id", ""),
                  "paragraph_id": edge.get("paragraph_id", ""), "quote": edge.get("quote", ""),
                  "locator_type": "JATS paragraph_id",
                  "evidence_json": json.dumps(edge.get("evidence", []), ensure_ascii=False)}
        for name, value in values.items():
            ET.SubElement(element, "{%s}data" % namespace,
                          {"key": graphml_keys[("edge", name)]}).text = str(value)
    ET.ElementTree(root).write(os.path.join(output, "graph.graphml"), encoding="utf-8", xml_declaration=True)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="/input")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    args = parser.parse_args(argv)
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)

    files = discover(args.input)
    case = _loadj(files.get("case.json", "")) or {}
    contract = contract_from(files, case)
    annotations = _loadj(os.path.join(args.work, "annotations.json")) or {}
    papers = load_papers(files)
    paragraphs = load_paragraphs(files, papers)
    nodes, rejected_nodes = build_nodes(paragraphs, annotations, papers)
    edges, rejected_edges = build_edges(nodes, paragraphs, annotations, papers)
    merges, rejected_merges, non_merges, conflicts = apply_alignments(
        nodes, edges, annotations, papers, paragraphs)
    queries = run_queries(nodes, edges, papers, annotations)
    corpus_audit = _corpus_audit(papers, paragraphs)
    uncertainty = list(corpus_audit["warnings"])
    if not paragraphs:
        uncertainty.append("no paragraph material detected under input")
    if not edges:
        uncertainty.append("no directly evidenced relations; co-occurrence not exported")
    if rejected_nodes or rejected_edges:
        uncertainty.append("some annotations were rejected because evidence/endpoints failed validation")
    if rejected_merges:
        uncertainty.append("some requested merges were rejected and retained as explicit non-merges")
    if any(edge.get("condition_reported") is False for edge in edges):
        uncertainty.append("some relation conditions were not reported; no condition was inferred")

    executed = [query for query in queries if query.get("executed")]
    successful_queries = [query for query in executed
                          if query.get("result_count", 0) > 0 and query.get("evidence")]
    three_queries_have_results_and_evidence = len(successful_queries) >= 3
    complete = bool(paragraphs and nodes and edges and corpus_audit["independent_two_paper_input"]
                    and len(executed) >= 3 and three_queries_have_results_and_evidence
                    and not rejected_nodes and not rejected_edges)
    graph = {
        "schema": "kg-builder/v3",
        "position_semantics": "source_id + JATS paragraph_id + verbatim quote; not PDF pages",
        "papers": [_public_paper(paper) for paper in papers],
        "corpus": dict(corpus_audit, sources=[_public_paper(paper) for paper in papers]),
        "nodes": nodes, "edges": edges, "queries": queries,
        "merges": merges, "rejected_merges": rejected_merges,
        "non_merges": non_merges, "conflicts": conflicts,
        "evidence_audit": {"rejected_nodes": rejected_nodes, "rejected_edges": rejected_edges,
                           "quotes_verified_against_jats": True},
        "stats": {"paragraphs": len(paragraphs), "nodes": len(nodes), "edges": len(edges),
                  "queries": len(queries), "executed_queries": len(executed),
                  "queries_with_results_and_evidence": len(successful_queries),
                  "independent_papers": corpus_audit["independent_paper_count"],
                  "merges_applied": len(merges), "merges_rejected": len(rejected_merges),
                  "non_merges": len(non_merges)},
    }
    export_graph(args.output, graph)

    artifacts = {"graph_json": "graph.json", "editable_graphml": "graph.graphml",
                 "editable_nodes_csv": "nodes.csv", "editable_edges_csv": "edges.csv",
                 "executed_queries_json": "queries.json"}
    result = contract_result(contract)
    result.update({
        "case_id": case.get("case_id"),
        "status": "complete" if complete else "partial",
        "sources": {"papers": [_public_paper(paper) for paper in papers],
                    "source_ids": [paper["source_id"] for paper in papers],
                    "paragraphs": len(paragraphs), "corpus_audit": corpus_audit},
        "uncertainty": uncertainty,
        "change_log": ["built %d nodes / %d edges from %d JATS paragraphs" %
                       (len(nodes), len(edges), len(paragraphs)),
                       "executed %d queries; %d have results+evidence (at least 3=%s)" %
                       (len(executed), len(successful_queries), three_queries_have_results_and_evidence),
                       "applied %d merges; rejected %d; recorded %d non-merges" %
                       (len(merges), len(rejected_merges), len(non_merges))],
        "nodes": nodes, "edges": edges, "queries": queries,
        "merges": merges, "rejected_merges": rejected_merges,
        "non_merges": non_merges, "conflicts": conflicts,
        "graph": graph, "graph_path": "graph.json", "artifacts": artifacts,
        "editable_graph": "graph.graphml",
        "output_contract_fields": sorted(contract_result(contract)),
        "position_semantics": graph["position_semantics"],
    })
    honor_contract_types(result, contract)
    with open(os.path.join(args.output, "result.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({"status": result["status"], "paragraphs": len(paragraphs),
                      "nodes": len(nodes), "edges": len(edges), "queries": len(queries),
                      "independent_papers": corpus_audit["independent_paper_count"]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
