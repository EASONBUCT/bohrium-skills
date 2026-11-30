#!/usr/bin/env python3
"""Build editable, section-aligned, evidence-linked notes from a real paper.

The deterministic pass is deliberately conservative: it supplies candidate notes
and exact source spans, while an agent can provide faithful synthesis in
``annotations.json``. Evidence is validated once, without repairing bad quotes
or silently moving an anchor to another section.

Usage:
  python run.py [--input /input] [--work /app/work] [--output /app/output]
"""

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata


def discover(root):
    out = {}
    for dp, _d, files in os.walk(root):
        for fn in files:
            out[fn.lower()] = os.path.join(dp, fn)
    return out


def _read(path):
    if not path:
        return ""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as handle:
                return handle.read()
        except Exception:
            continue
    return ""


def _loadj(path):
    try:
        return json.loads(_read(path))
    except Exception:
        return None


def read_docx(path):
    """Extract paragraph text from a .docx (a zip of Word XML)."""
    try:
        import zipfile
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", errors="replace")
        paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
        out = []
        for para in paras:
            texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.S)
            out.append(html.unescape("".join(texts)))
        return "\n\n".join(out)
    except Exception:
        return ""


# These keys describe the assignment, not the scientific source. In particular,
# an embedded copy of task.md must not become a surrogate paper.
NON_MATERIAL_KEYS = {
    "task", "taskmd", "tasktext", "instructions", "instruction", "prompt",
    "outputcontract", "rubric", "scoring", "whiteboard",
}


def walk_strings(obj, out):
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if re.sub(r"[^a-z0-9]", "", str(key).lower()) in NON_MATERIAL_KEYS:
                continue
            walk_strings(value, out)
    elif isinstance(obj, list):
        for value in obj:
            walk_strings(value, out)


def _balanced_json(text, start):
    pairs = {"{": "}", "[": "]"}
    opening = text[start]
    stack, quoted, escaped = [pairs[opening]], False, False
    for i in range(start + 1, len(text)):
        char = text[i]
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
                return text[start:i + 1]
    return None


def contract_from(files, case):
    """Read the output contract without treating task.md as paper material."""
    contract = {}
    raw = case.get("output_contract") if isinstance(case, dict) else None
    if isinstance(raw, dict):
        contract.update(raw)
    md = _read(files.get("task.md", ""))
    assigned = []
    for match in re.finditer(r'"output_contract"\s*:\s*', md):
        start = match.end()
        if start < len(md) and md[start] in "[{":
            fragment = _balanced_json(md, start)
            try:
                value = json.loads(fragment) if fragment else None
                if isinstance(value, dict):
                    assigned.append(value)
            except Exception:
                pass
    for value in assigned:
        contract.update(value)
    if not assigned:
        for match in re.finditer(r'```json\s*(.*?)```', md, re.S):
            try:
                value = json.loads(match.group(1))
                if isinstance(value, dict) and isinstance(value.get("output_contract"), dict):
                    contract.update(value["output_contract"])
                elif (isinstance(value, dict) and value.get("type") == "object"
                      and isinstance(value.get("properties"), dict)):
                    contract.update(value)
            except Exception:
                pass
    return contract


def contract_result(contract):
    """Return a type-aware skeleton; real values are populated after notes exist."""
    contract = contract if isinstance(contract, dict) else {}
    props = contract.get("properties")
    if isinstance(props, dict):
        out = {}
        for key, spec in props.items():
            typ = spec.get("type") if isinstance(spec, dict) else None
            if isinstance(typ, list):
                typ = next((t for t in typ if t != "null"), None)
            out[key] = [] if typ == "array" else ({} if typ == "object" else None)
    else:
        out = dict(contract)
    if isinstance(contract.get("required"), list):
        for key in contract["required"]:
            out.setdefault(key, None)
    return out


KNOWN_HEADINGS = (
    "abstract", "abstracts", "summary", "introduction", "introductions",
    "background", "related work", "materials and methods", "methodology",
    "method", "methods", "experiments", "experimental setup", "results",
    "results and discussion", "discussion", "discussions", "conclusion",
    "conclusions", "limitations", "future work", "appendix", "references",
    "acknowledgements", "acknowledgments", "摘要", "引言", "相关工作", "方法",
    "实验", "结果", "讨论", "结论", "局限", "参考文献", "附录", "致谢",
)
KNOWN_HEADING_RE = re.compile(
    r"^(?:" + "|".join(re.escape(h) for h in sorted(KNOWN_HEADINGS, key=len, reverse=True))
    + r")\s*[:：]?$", re.I)
NUMBERED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+(.+?)\s*$")
HEAD_RE = re.compile(
    r"^(?:Abstracts?|摘要|Introductions?|Related Work|Methods?|Experiments?|Results?|"
    r"Discussions?|Conclusions?|References|附录|致谢|参考文献|引言|相关工作|方法|实验|结果|讨论|结论)\b"
    r"|^\d+(\.\d+)*\.?\s+\S", re.I)


def as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("paragraphs", "items", "entries", "records", "sections", "documents"):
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


def pid_of(paragraph, index):
    if not isinstance(paragraph, dict):
        return "para-%d" % index
    for key in ("paragraph_id", "para_id", "id", "pid", "paragraphId"):
        if paragraph.get(key) is not None and str(paragraph.get(key)).strip():
            return str(paragraph[key])
    return "para-%d" % index


def normalize_page(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, float) and not value.is_integer():
            return None
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def page_of(node, inherited=None):
    if isinstance(node, dict):
        for key in ("page", "page_number", "pageNumber", "pdf_page", "pdfPage"):
            if key in node:
                page = normalize_page(node.get(key))
                if page is not None:
                    return page
    return normalize_page(inherited)


def split_section_path(value):
    if isinstance(value, (list, tuple)):
        return tuple(str(v).strip() for v in value if str(v).strip())
    if isinstance(value, str) and value.strip():
        return tuple(part.strip() for part in re.split(r"\s+>\s+", value.strip()) if part.strip())
    return ()


MATERIAL_NAMES = (
    "material.json", "primary-material.json", "secondary-material.json",
    "paper.json", "manuscript.json", "document.json", "content.json",
    "paragraphs.json", "sections.json",
)
CHILD_KEYS = ("paragraphs", "items", "content", "body", "children", "sections", "subsections")
TEXT_KEYS = ("text", "content", "body", "paragraph", "para", "value")


def _extract_paragraphs(node, out, section_path=(), page=None, source_file=None, _root=False):
    """Extract paragraphs while retaining nested section paths and source pages.

    Section heading nodes are retained as evidence for container sections. Body
    paragraphs carry the complete heading path, so a quote can subsequently be
    checked against both its paragraph and its actual section.
    """
    inherited_path = split_section_path(section_path)
    if isinstance(node, list):
        for item in node:
            _extract_paragraphs(item, out, inherited_path, page, source_file)
        return
    if isinstance(node, str):
        if node.strip() and (inherited_path or len(node.strip()) >= 25):
            blocks = [b.strip() for b in re.split(r"\n\s*\n", node) if b.strip()]
            for block in blocks:
                out.append({"paragraph_id": "para-%d" % len(out), "text": block,
                            "section_path": inherited_path, "page": page_of(None, page),
                            "source_file": source_file})
        return
    if not isinstance(node, dict):
        return

    local_page = page_of(node, page)
    explicit_path = split_section_path(node.get("section_path") or node.get("sectionPath"))
    children = [key for key in CHILD_KEYS if key in node]
    has_text_key = any(isinstance(node.get(key), str) for key in TEXT_KEYS)
    structural_children = [key for key in children if key not in ("content", "body")]
    heading = None
    heading_key = None
    for key in ("heading", "section", "title", "label", "name", "header"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            heading, heading_key = value.strip(), key
            break
    # A root title is document metadata, not an artificial top-level section.
    root_title = _root and heading_key in ("title", "name") and heading_key not in ("heading", "section")
    paragraph_with_section = heading_key == "section" and has_text_key and not structural_children
    if heading and children and not root_title and not paragraph_with_section:
        path = explicit_path or (inherited_path + (heading,))
        out.append({"paragraph_id": pid_of(node, len(out)), "text": heading,
                    "section_path": path, "page": local_page, "source_file": source_file,
                    "is_heading": True,
                    "heading_level": normalize_page(node.get("level") or node.get("heading_level"))})
        seen_children = set()
        for key in children:
            child = node[key]
            if id(child) in seen_children:
                continue
            seen_children.add(id(child))
            _extract_paragraphs(child, out, path, local_page, source_file)
        return

    text = text_of(node)
    if text.strip() and (has_text_key or (not children and len(text.strip()) >= 25)):
        path = explicit_path or inherited_path
        if not path and heading_key in ("section", "heading") and text.strip() != heading:
            path = (heading,)
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
        if not blocks:
            blocks = [text.strip()]
        for block_index, block in enumerate(blocks):
            pid = pid_of(node, len(out))
            if block_index:
                pid += "::block-%d" % block_index
            kind = str(node.get("kind") or node.get("type") or "paragraph")
            out.append({"paragraph_id": pid, "text": block, "section_path": path,
                        "page": local_page, "source_file": source_file,
                        "kind": kind,
                        "is_heading": bool(node.get("is_heading", False)),
                        "heading_level": normalize_page(node.get("level") or node.get("heading_level"))})
        return

    for key in children:
        _extract_paragraphs(node[key], out, explicit_path or inherited_path, local_page, source_file)


def finalize_paragraphs(paragraphs, source_file):
    out, used = [], set()
    for paragraph in paragraphs:
        text = str(paragraph.get("text") or "").strip()
        if not text:
            continue
        item = dict(paragraph)
        item["text"] = text
        item["source_file"] = item.get("source_file") or source_file
        item["section_path"] = split_section_path(item.get("section_path"))
        item["page"] = normalize_page(item.get("page"))
        base = str(item.get("paragraph_id") or ("para-%d" % len(out)))
        pid, suffix = base, 1
        while pid in used:
            suffix += 1
            pid = "%s::%d" % (base, suffix)
        item["paragraph_id"] = pid
        used.add(pid)
        out.append(item)
    return out


def paragraphs_from_text(raw, source_file, pdf=False):
    out = []
    pages = raw.split("\f") if pdf else [raw]
    for page_index, page_text in enumerate(pages, 1):
        for block_index, block in enumerate(re.split(r"\n\s*\n", page_text)):
            block = block.strip()
            if not block:
                continue
            md = re.match(r"^(#{1,6})\s+(.+?)\s*$", block)
            item = {
                "paragraph_id": ("page-%d-para-%d" % (page_index, block_index)) if pdf
                                else ("p%d" % len(out)),
                "text": md.group(2).strip() if md else block,
                "page": page_index if pdf else None,
                "source_file": source_file,
                "section_path": (),
            }
            if md:
                item["is_heading"] = True
                item["heading_level"] = len(md.group(1))
            out.append(item)
    return out


def is_non_material_filename(filename):
    name = filename.lower()
    return (name in {"task.md", "task.txt", "readme.md", "skill.md", "github_url.txt"}
            or name.startswith("task-") or name.startswith("task_"))


def load_paragraphs(files):
    # 1. Known material filenames first.
    for name in MATERIAL_NAMES:
        if name in files and not is_non_material_filename(name):
            data = _loadj(files[name])
            out = []
            _extract_paragraphs(data, out, source_file=os.path.basename(files[name]), _root=True)
            out = finalize_paragraphs(out, os.path.basename(files[name]))
            if out:
                return out

    # 2. Rank other JSON by substantial text; never use assignment/manifests.
    ranked = []
    for filename, path in files.items():
        if (not filename.endswith(".json") or filename in {
                "case.json", "corpus-manifest.json", "manifest.json", "metadata.json"}
                or is_non_material_filename(filename) or "contract" in filename):
            continue
        data = _loadj(path)
        out = []
        _extract_paragraphs(data, out, source_file=os.path.basename(path), _root=True)
        out = finalize_paragraphs(out, os.path.basename(path))
        total = sum(len(p["text"]) for p in out)
        if total:
            ranked.append((total, out))
    if ranked:
        ranked.sort(key=lambda pair: -pair[0])
        return ranked[0][1]

    # 3. PDF: preserve physical PDF page indices and use them in every anchor.
    for filename, path in files.items():
        if filename.endswith(".pdf"):
            tool = shutil.which("pdftotext") or "pdftotext"
            txt = os.path.join(args_out_tmp(), "extracted.txt")
            try:
                subprocess.run([tool, "-layout", path, txt], check=True,
                               capture_output=True, timeout=120)
                raw = _read(txt)
            except Exception:
                raw = ""
            out = paragraphs_from_text(raw, os.path.basename(path), pdf=True) if raw else []
            if out:
                return out
            break

    # 3b. DOCX.
    for filename, path in files.items():
        if filename.endswith(".docx"):
            raw = read_docx(path)
            out = paragraphs_from_text(raw, os.path.basename(path)) if raw else []
            if out:
                return out
            break

    # 3c. Long scientific text embedded in case.json, excluding task/prompt keys.
    case = _loadj(files.get("case.json", ""))
    if isinstance(case, dict):
        strings = []
        walk_strings(case, strings)
        candidates = []
        for value in strings:
            if len(value) > 200:
                out = paragraphs_from_text(value, "case.json")
                if len(out) >= 2:
                    candidates.append((sum(len(p["text"]) for p in out), out))
        if candidates:
            candidates.sort(key=lambda pair: -pair[0])
            return candidates[0][1]

    # 4. Plain text/Markdown, explicitly excluding task.md and other instructions.
    candidates = []
    for filename, path in files.items():
        if filename.endswith((".txt", ".md", ".markdown")) and not is_non_material_filename(filename):
            raw = _read(path)
            out = paragraphs_from_text(raw, os.path.basename(path))
            if out:
                candidates.append((sum(len(p["text"]) for p in out), out))
    if candidates:
        candidates.sort(key=lambda pair: -pair[0])
        return candidates[0][1]
    return []


def args_out_tmp():
    return os.environ.get("WORK_TMP", "/tmp")


def heading_info(text, forced=False, forced_level=None):
    value = (text or "").strip()
    if not value or len(value) >= 140:
        return None
    if forced:
        return value, normalize_page(forced_level) or 1
    if KNOWN_HEADING_RE.fullmatch(value):
        return value.rstrip(":："), 1
    match = NUMBERED_HEADING_RE.match(value)
    if match and not re.search(r"[!?。！？]$", match.group(2)):
        return value, match.group(1).count(".") + 1
    return None


def path_key(path):
    return tuple(unicodedata.normalize("NFKC", str(part)).casefold().strip()
                 for part in split_section_path(path))


def split_sections(paras):
    """Create an ordered section tree, retaining exact titles and parent links."""
    sections, lookup, stack = [], {}, []

    def ensure_path(path, level=None):
        path = split_section_path(path)
        current = None
        for depth in range(1, len(path) + 1):
            prefix = path[:depth]
            key = path_key(prefix)
            if key not in lookup:
                current = {
                    "id": "sec-%03d" % (len(sections) + 1),
                    "section": prefix[-1], "title": prefix[-1],
                    "section_path": prefix, "level": depth,
                    "parent_id": lookup[path_key(prefix[:-1])]["id"] if depth > 1 else None,
                    "paragraphs": [], "implicit": True,
                }
                lookup[key] = current
                sections.append(current)
            current = lookup[key]
        if current is not None:
            if level is not None:
                current["level"] = level
                current["parent_id"] = (lookup[path_key(path[:-1])]["id"]
                                        if len(path) > 1 else None)
        return current

    for original in paras:
        paragraph = dict(original)
        text = paragraph["text"].strip()
        explicit = split_section_path(paragraph.get("section_path") or paragraph.get("sectionPath"))
        if not explicit and paragraph.get("section") and not paragraph.get("is_heading"):
            explicit = split_section_path(paragraph.get("section"))
        if explicit:
            current = ensure_path(explicit, normalize_page(paragraph.get("heading_level")))
            current["implicit"] = False
            stack = [lookup[path_key(explicit[:i])] for i in range(1, len(explicit) + 1)]
        else:
            first_line = text.split("\n", 1)[0].strip()
            info = heading_info(first_line, bool(paragraph.get("is_heading")),
                                paragraph.get("heading_level"))
            if info:
                heading, level = info
                while stack and (stack[-1]["level"] >= level or stack[-1]["section"] == "(front)"):
                    stack.pop()
                parent_path = stack[-1]["section_path"] if stack else ()
                current = ensure_path(parent_path + (heading,), level)
                current["implicit"] = False
                stack.append(current)
            elif stack:
                current = stack[-1]
            else:
                current = ensure_path(("(front)",), 0)
                current["level"] = 0
                stack = [current]
        paragraph["section_path"] = current["section_path"]
        paragraph["section"] = current["section"]
        paragraph["section_id"] = current["id"]
        current["paragraphs"].append(paragraph)
    return sections


def key_items(text):
    """Deterministic extraction of searchable terms, values, and citations."""
    items = []
    for match in re.finditer(r"\[\d+(?:[-,]\d+)*\]", text):
        items.append(match.group(0))
    for match in re.finditer(r"\b\d+(?:\.\d+)?\s*(?:%|nm|°C|mm|kg|s|ms|mL|mol|Hz|GHz)\b", text):
        items.append(match.group(0))
    for match in re.finditer(r"\b(?:Fig(?:ure)?\.?|Table|Tab\.)\s*\d+\b", text, re.I):
        items.append(match.group(0))
    return list(dict.fromkeys(items))[:12]


def split_sent(text):
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?。！？])\s+", text.strip())
            if sentence.strip()]


def drop_heading(text):
    """Remove an inline heading prefix while retaining the body verbatim."""
    text = (text or "").strip()
    lines = text.split("\n", 1)
    if len(lines) == 2 and heading_info(lines[0].strip()):
        return lines[1].strip()
    return "" if heading_info(text) else text


def quote_for_paragraph(paragraph):
    if not paragraph:
        return ""
    body = drop_heading(paragraph.get("text", "")) or paragraph.get("text", "")
    sentences = split_sent(body)
    quote = sentences[0] if sentences else body
    return quote[:600]


def canonical(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[^\w]+", "", value, flags=re.UNICODE)


def section_matches(expected, paragraph):
    if not expected:
        return True
    actual_path = split_section_path(paragraph.get("section_path"))
    if not actual_path and paragraph.get("section"):
        actual_path = (str(paragraph["section"]),)
    expected_path = split_section_path(expected)
    if isinstance(expected, (list, tuple)) or (isinstance(expected, str) and ">" in expected):
        return path_key(expected_path) == path_key(actual_path)
    wanted = path_key(expected_path)
    return wanted == path_key(actual_path) or wanted == path_key(actual_path[-1:])


def validate_section_title(supplied, evidence):
    """Check an immediate title even when a full path was also supplied."""
    if not supplied or "source_section" not in evidence:
        return
    source = {"section": evidence.get("source_section"),
              "section_path": evidence.get("source_section_path", [])}
    if not section_matches(supplied, source):
        message = "section does not match source paragraph"
        if message not in evidence["validation_errors"]:
            evidence["validation_errors"].append(message)
        evidence["evidence_valid"] = False


def anchor_record(anchor, quote, paras, section=None, page=None):
    """Validate quote + paragraph + section + page against one source paragraph.

    An invalid supplied quote is returned unchanged. It is never replaced by a
    valid-looking source prefix, which previously allowed a second validation
    pass to launder the error into a valid anchor.
    """
    expected_page = normalize_page(page)
    supplied = (quote or "").strip()
    record = {
        "anchor": anchor, "paragraph_id": anchor, "section": section,
        "page": expected_page, "quote": supplied, "evidence_valid": False,
        "validation_errors": [],
    }
    paragraph = next((p for p in paras if p.get("paragraph_id") == anchor), None)
    if paragraph is None and anchor:
        record["validation_errors"].append("paragraph anchor not found")
        return record
    if paragraph is None and not supplied:
        record["validation_errors"].append("missing paragraph anchor and quote")
        return record
    if paragraph is None:
        matches = [p for p in paras if re.sub(r"\s+", " ", supplied) in re.sub(r"\s+", " ", p["text"])
                   and section_matches(section, p)
                   and (expected_page is None or p.get("page") == expected_page)]
        if len(matches) == 1:
            paragraph = matches[0]
            record["anchor"] = paragraph["paragraph_id"]
            record["paragraph_id"] = paragraph["paragraph_id"]
            record["anchor_resolution"] = "unique verbatim quote"
        else:
            record["validation_errors"].append("quote did not resolve to one matching source paragraph")
            return record

    actual_path = split_section_path(paragraph.get("section_path"))
    actual_section = paragraph.get("section") or (actual_path[-1] if actual_path else "")
    actual_page = normalize_page(paragraph.get("page"))
    record["source_section"] = actual_section
    record["source_section_path"] = list(actual_path)
    record["source_page"] = actual_page
    record["source_file"] = paragraph.get("source_file")
    if section is None:
        record["section"] = actual_section
    if expected_page is None:
        record["page"] = actual_page

    if not section_matches(section, paragraph):
        record["validation_errors"].append("section does not match source paragraph")
    if expected_page is not None and expected_page != actual_page:
        record["validation_errors"].append("page does not match source paragraph")
    if not supplied:
        supplied = quote_for_paragraph(paragraph)
        record["quote"] = supplied
        record["quote_selection"] = "deterministic exact source span"
    normalized_quote = re.sub(r"\s+", " ", supplied)
    normalized_source = re.sub(r"\s+", " ", paragraph["text"])
    if not normalized_quote or normalized_quote not in normalized_source:
        record["validation_errors"].append("quote is not a verbatim span of the anchored paragraph")
    record["evidence_valid"] = not record["validation_errors"]
    return record


FIELD_PATTERNS = {
    "research_question": [
        r"\?", r"\b(?:this paper|we|our work)\s+(?:address|aim|investigate|examine|explore|study|seek)\w*",
        r"\b(?:objective|goal|research question)s?\b", r"本文(?:旨在|研究|探讨)|研究问题",
    ],
    "data": [
        r"\b(?:dataset|corpus|benchmark|data ?set|database|samples?|participants|records?)\b",
        r"\b\d+(?:\.\d+)?\s*(?:%|nm|°C|mm|kg|s|ms|mL|mol|Hz|GHz)\b", r"数据集|样本|参与者|语料",
    ],
    "method": [
        r"\b(?:method|model|approach|framework|algorithm|network|architecture|protocol)\b",
        r"\b(?:we|this paper)\s+(?:propose|present|develop|design|use)", r"方法|模型|算法|本文提出",
    ],
    "conditions": [
        r"\b(?:under|given|conditioned on|setting|conditions?|temperature|split|baseline|evaluation setup)\b",
        r"\b(?:using|with|at|on)\s+(?:the\s+)?(?:test|training|validation|fixed|held-out)\b", r"在.+?(?:条件|设置|数据集|划分)下",
    ],
    "findings": [
        r"\b(?:improve|outperform|achieve|increase|reduce|show|demonstrate|indicate)\w*\b",
        r"\b(?:results?|findings?)\b", r"结果|发现|提高|降低|优于",
    ],
    "conclusion": [
        r"\b(?:in conclusion|we conclude|overall|therefore|thus)\b", r"\bconclusions?\b", r"结论|综上|总之",
    ],
    "limitations": [
        r"\b(?:limit|limitation|shortcoming|drawback|future work|however|although|remains?)\b",
        r"局限|限制|不足|未来工作",
    ],
}
FIELD_ALIASES = {
    "research_question": "research_question", "researchquestion": "research_question",
    "question": "research_question", "data": "data", "dataset": "data",
    "method": "method", "methods": "method", "methodology": "method",
    "conditions": "conditions", "condition": "conditions", "method_conditions": "conditions",
    "methodconditions": "conditions", "findings": "findings", "main_findings": "findings",
    "mainfindings": "findings", "result": "findings", "results": "findings",
    "conclusion": "conclusion", "conclusions": "conclusion",
    "limitations": "limitations", "limitation": "limitations",
}
CARD_LABELS = {
    "research_question": "研究问题", "data": "数据", "method": "方法",
    "conditions": "方法/结果条件", "findings": "主要发现", "conclusion": "结论",
    "limitations": "局限",
}


def extract_field(paras, patterns):
    """Return the best deterministic field candidate with full source metadata."""
    for paragraph in paras:
        text = paragraph["text"]
        for pattern in patterns:
            if re.search(pattern, text, re.I):
                for sentence in split_sent(text):
                    if re.search(pattern, sentence, re.I):
                        body = drop_heading(sentence)
                        return {"text": body, "anchor": paragraph["paragraph_id"],
                                "quote": body[:600], "section": paragraph.get("section"),
                                "section_path": list(split_section_path(paragraph.get("section_path"))),
                                "page": paragraph.get("page")}
    return {"text": "", "anchor": None, "quote": ""}


def extract_title(case, sections):
    title = case.get("title") or case.get("paper_title") or case.get("name")
    if isinstance(title, str) and title.strip():
        return title.strip()
    if sections and sections[0]["section"] != "(front)":
        return sections[0]["section"]
    return ""


def _display_anchor(item):
    path = item.get("section_path") or item.get("section") or "unavailable"
    if isinstance(path, list):
        path = " > ".join(str(part) for part in path)
    bits = ["section: %s" % path,
            "page: %s" % (item.get("page") if item.get("page") is not None else "unavailable"),
            "paragraph: %s" % (item.get("paragraph_id") or item.get("anchor") or "unavailable"),
            "evidence: %s" % ("valid" if item.get("evidence_valid") else "invalid/missing")]
    return "; ".join(bits)


def render_notes(title, abstract, card, sections, knowledge_points):
    """Render editable Markdown with hierarchy and visible verbatim evidence."""
    lines = ["# " + (title or "Structured paper notes"), "",
             "<!-- Editable notes generated from the supplied scientific source. -->", ""]
    if abstract:
        lines.extend(["## Abstract", "", abstract, ""])
    lines.extend(["## Paper card", ""])
    for key, item in card.items():
        lines.extend(["### %s" % item.get("field", key), "",
                      item.get("text") or "未报告 / Not reported in the extracted source", "",
                      "- **Anchor**: " + _display_anchor(item)])
        if item.get("quote"):
            lines.append("- **Verbatim quote**: " + item["quote"])
        if item.get("evidence_errors"):
            lines.append("- **Evidence problem**: " + "; ".join(item["evidence_errors"]))
        lines.append("")
    for note in sections:
        level = min(6, max(2, int(note.get("level", 1)) + 1))
        lines.extend(["#" * level + " " + note["section"], "",
                      "`*%s · %s`*" % (note.get("id", "section"), " > ".join(note.get("section_path", []))), "",
                      note.get("summary") or "未提取到本节的直接正文；请核对子节。 / No direct section body extracted.", ""])
        for key in ("purpose", "data", "method", "conditions", "result", "conclusion", "limitations", "transition"):
            if note.get(key):
                lines.append("- **%s**: %s" % (key, note[key]))
        if note.get("key_items"):
            lines.append("- **Key items**: " + ", ".join(note["key_items"]))
        lines.append("- **Anchor**: " + _display_anchor(note))
        if note.get("quote"):
            lines.append("- **Verbatim quote**: " + note["quote"])
        if note.get("evidence_errors"):
            lines.append("- **Evidence problem**: " + "; ".join(note["evidence_errors"]))
        lines.append("")
    lines.extend(["## Searchable knowledge entries", ""])
    if not knowledge_points:
        lines.extend(["未提取到可核验的知识条目。 / No verifiable knowledge entries extracted.", ""])
    for point in knowledge_points:
        aliases = ", ".join(point.get("aliases", [])) or "none"
        lines.extend(["### %s · %s" % (point.get("id", "kp"), point.get("concept", "")), "",
                      point.get("statement", ""), "",
                      "- **Type**: %s" % point.get("type", "concept"),
                      "- **Aliases**: " + aliases,
                      "- **Search text**: " + point.get("search_text", ""),
                      "- **Anchor**: " + _display_anchor(point)])
        if point.get("quote"):
            lines.append("- **Verbatim quote**: " + point["quote"])
        if point.get("evidence_errors"):
            lines.append("- **Evidence problem**: " + "; ".join(point["evidence_errors"]))
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _value_text(value):
    if isinstance(value, list):
        return "\n".join(str(v.get("text") if isinstance(v, dict) else v) for v in value if v is not None)
    if isinstance(value, dict):
        return str(value.get("text") or value.get("statement") or "")
    return str(value) if value is not None else ""


def _annotation_evidence(extra):
    if not isinstance(extra, dict):
        return {}
    evidence = extra.get("anchor") if isinstance(extra.get("anchor"), dict) else None
    source = dict(evidence or {})
    source.update({k: v for k, v in extra.items() if k in {
        "paragraph_id", "page", "quote", "section", "section_path"}})
    if not isinstance(extra.get("anchor"), dict) and extra.get("anchor") is not None:
        source["paragraph_id"] = extra.get("anchor")
    return source


def dedup_knowledge(points):
    """Merge only alias-equivalent entries with equivalent statements.

    Different statements—including conflicts and different conditions—remain
    separate. The first evidence pointer stays primary; alternate pointers are
    retained for audit rather than silently discarded.
    """
    out = []
    for raw in points:
        point = dict(raw)
        point["aliases"] = list(dict.fromkeys(str(a).strip() for a in as_list(point.get("aliases"))
                                               if str(a).strip()))
        statement_key = canonical(point.get("statement"))
        keys = {canonical(point.get("concept"))} | {canonical(a) for a in point["aliases"]}
        keys.discard("")
        match = None
        for existing in out:
            existing_keys = ({canonical(existing.get("concept"))}
                             | {canonical(a) for a in existing.get("aliases", [])})
            existing_keys.discard("")
            if statement_key and statement_key == canonical(existing.get("statement")) and keys & existing_keys:
                match = existing
                break
        if match is None:
            point["duplicate_count"] = 1
            out.append(point)
            continue
        labels = [match.get("concept"), point.get("concept")] + match.get("aliases", []) + point["aliases"]
        match["aliases"] = list(dict.fromkeys(str(a).strip() for a in labels
                                               if a and canonical(a) != canonical(match.get("concept"))))
        match["duplicate_count"] = match.get("duplicate_count", 1) + 1
        old_location = (match.get("section"), match.get("anchor"), match.get("page"), match.get("quote"))
        new_location = (point.get("section"), point.get("anchor"), point.get("page"), point.get("quote"))
        if new_location != old_location:
            match.setdefault("alternate_anchors", []).append({
                "section": point.get("section"), "section_path": point.get("section_path"),
                "paragraph_id": point.get("anchor"), "page": point.get("page"),
                "quote": point.get("quote"),
            })
        if point.get("section") and point.get("section") != match.get("section"):
            match.setdefault("also_reported_in", []).append(point["section"])
    return out


def build_hierarchy(section_notes):
    nodes = {note["id"]: {"id": note["id"], "title": note["section"],
                          "section_path": note.get("section_path", []),
                          "level": note.get("level"), "order": note.get("order"),
                          "children": []} for note in section_notes}
    roots = []
    for note in section_notes:
        node = nodes[note["id"]]
        parent = note.get("parent_id")
        if parent in nodes:
            nodes[parent]["children"].append(node)
        else:
            roots.append(node)
    return roots


def _contract_spec_type(spec):
    if not isinstance(spec, dict):
        return None
    typ = spec.get("type")
    if isinstance(typ, list):
        return next((t for t in typ if t != "null"), None)
    return typ


def _coerce_contract_value(value, typ, notes, notes_markdown, target=""):
    if typ == "string":
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, dict) and "text" in value:
            return str(value["text"])
        if target == "notes":
            return notes_markdown
        return json.dumps(value, ensure_ascii=False)
    if typ == "array":
        if value is None:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, dict) and "text" in value:
            return [value["text"]]
        return [value]
    if typ == "object":
        if isinstance(value, dict):
            return value
        if target == "notes":
            return notes
        return {"value": value}
    return value


def populate_contract(contract, canonical_result, notes, notes_markdown):
    """Populate every declared top-level output_contract field with real notes."""
    contract = contract if isinstance(contract, dict) else {}
    result = contract_result(contract)
    result.update(canonical_result)
    props = contract.get("properties") if isinstance(contract.get("properties"), dict) else None
    if props is not None:
        fields = list(props.items())
        for key in contract.get("required", []) if isinstance(contract.get("required"), list) else []:
            if key not in props:
                fields.append((key, {}))
    else:
        fields = []
        for key, raw in contract.items():
            if key == "required":
                continue
            spec = raw if isinstance(raw, dict) else (
                {"type": raw} if isinstance(raw, str) and raw in {"string", "object", "array"} else {})
            fields.append((key, spec))
        for key in contract.get("required", []) if isinstance(contract.get("required"), list) else []:
            if key not in contract:
                fields.append((key, {}))

    card = canonical_result["paper_card"]
    aliases = {
        "notes": "notes", "structurednotes": "notes", "readingresult": "notes",
        "notemd": "notes", "notesmarkdown": "notes", "notescontent": "notes",
        "editablecontent": "notes", "markdown": "notes", "content": "notes",
        "answer": "notes", "result": "notes", "output": "notes", "summary": "notes",
        "analysis": "notes", "card": "paper_card", "papercard": "paper_card",
        "fields": "paper_card", "sectionnotes": "sections", "sectionsummaries": "sections",
        "chapters": "sections", "hierarchy": "section_hierarchy",
        "sectionhierarchy": "section_hierarchy", "knowledge": "knowledge_points",
        "knowledgepoints": "knowledge_points", "knowledgeentries": "knowledge_points",
        "knowledgeindex": "knowledge_index", "evidence": "evidence_map",
        "evidencemap": "evidence_map", "anchors": "evidence_map", "citations": "evidence_map",
        "sourcefiles": "source_files", "runstatus": "status", "state": "status",
        "warnings": "uncertainty", "uncertainties": "uncertainty", "changes": "change_log",
        "changelog": "change_log", "diagnostic": "diagnostics", "caseid": "case_id",
        "inputid": "case_id", "editablefile": "notes_file", "notesfile": "notes_file",
        "researchquestion": "research_question", "question": "research_question",
        "data": "data", "dataset": "data", "method": "method", "methods": "method",
        "conditions": "conditions", "methodconditions": "conditions",
        "findings": "findings", "mainfindings": "findings", "results": "findings",
        "conclusion": "conclusion", "conclusions": "conclusion",
        "limitations": "limitations", "limitation": "limitations",
    }
    mapping, unmapped = {}, []
    for key, spec in fields:
        typ = _contract_spec_type(spec)
        normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
        if key in canonical_result:
            target = key
            value = canonical_result[key]
        elif normalized in aliases:
            target = aliases[normalized]
            if target in card:
                value = card[target]
            else:
                value = canonical_result.get(target)
        else:
            target = "notes"
            value = notes
            unmapped.append(key)
        if target == "sources" and typ == "array":
            value = canonical_result.get("source_files", [])
        if target == "notes" and typ == "string":
            value = notes_markdown
        value = _coerce_contract_value(value, typ, notes, notes_markdown, target)
        result[key] = value
        mapping[key] = target
    return result, mapping, unmapped


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="/input")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    args = parser.parse_args(argv)

    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)
    os.environ["WORK_TMP"] = args.work

    files = discover(args.input)
    case = _loadj(files.get("case.json", "")) or {}
    if not isinstance(case, dict):
        case = {}
    contract = contract_from(files, case)
    annotations = _loadj(os.path.join(args.work, "annotations.json")) or {}
    if not isinstance(annotations, dict):
        annotations = {}

    paras = load_paragraphs(files)
    raw_sections = split_sections(paras)
    all_paras = [paragraph for section in raw_sections for paragraph in section["paragraphs"]]

    section_first = {}
    for section in raw_sections:
        name = section["section"].lower()
        paragraph = next((p for p in section["paragraphs"] if drop_heading(p["text"])), None)
        if paragraph is None:
            continue
        if "abstract" in name or "摘要" in name or "introduction" in name or "引言" in name:
            section_first.setdefault("research_question", paragraph)
        if any(token in name for token in ("data", "experiment", "method", "方法", "实验", "数据")):
            for field in ("data", "method", "conditions"):
                section_first.setdefault(field, paragraph)
        if "result" in name or "结果" in name:
            section_first.setdefault("findings", paragraph)
            section_first.setdefault("conditions", paragraph)
        if "conclusion" in name or "结论" in name:
            section_first.setdefault("conclusion", paragraph)
            section_first.setdefault("limitations", paragraph)
        if "limitation" in name or "局限" in name or "discussion" in name or "讨论" in name:
            section_first.setdefault("limitations", paragraph)

    def field_note(field):
        found = extract_field(all_paras, FIELD_PATTERNS.get(field, []))
        if found["text"]:
            return {"field": CARD_LABELS[field], "text": found["text"],
                    "anchor": found["anchor"], "paragraph_id": found["anchor"],
                    "quote": found["quote"], "section": found.get("section"),
                    "section_path": found.get("section_path", []), "page": found.get("page"),
                    "uncertain": False, "extraction_mode": "pattern-matched source sentence"}
        paragraph = section_first.get(field)
        if paragraph:
            text = drop_heading(paragraph["text"])
            return {"field": CARD_LABELS[field], "text": text,
                    "anchor": paragraph["paragraph_id"], "paragraph_id": paragraph["paragraph_id"],
                    "quote": quote_for_paragraph(paragraph), "section": paragraph.get("section"),
                    "section_path": list(split_section_path(paragraph.get("section_path"))),
                    "page": paragraph.get("page"), "uncertain": True,
                    "extraction_mode": "section candidate; semantic verification required"}
        return {"field": CARD_LABELS[field], "text": "", "anchor": None,
                "paragraph_id": None, "quote": "", "section": None,
                "section_path": [], "page": None, "uncertain": True,
                "extraction_mode": "not reported in extracted source"}

    card = {field: field_note(field) for field in (
        "research_question", "data", "method", "conditions", "findings", "conclusion", "limitations")}

    title = extract_title(case, raw_sections)
    abstract = ""
    for section in raw_sections:
        if "abstract" in section["section"].lower() or "摘要" in section["section"]:
            abstract = " ".join(drop_heading(p["text"]) for p in section["paragraphs"]).strip()
            break

    section_notes = []
    for order, section in enumerate(raw_sections):
        body_paragraphs = [p for p in section["paragraphs"] if drop_heading(p["text"])]
        body = " ".join(drop_heading(p["text"]) for p in body_paragraphs).strip()
        anchor_paragraph = body_paragraphs[0] if body_paragraphs else (
            section["paragraphs"][0] if section["paragraphs"] else None)
        summary = " ".join(split_sent(body)[:2])[:500]
        section_notes.append({
            "id": section["id"], "title": section["title"], "section": section["section"],
            "section_path": list(section["section_path"]), "level": section["level"],
            "parent_id": section.get("parent_id"), "order": order,
            "summary": summary, "anchor": anchor_paragraph["paragraph_id"] if anchor_paragraph else None,
            "paragraph_id": anchor_paragraph["paragraph_id"] if anchor_paragraph else None,
            "page": anchor_paragraph.get("page") if anchor_paragraph else None,
            "quote": quote_for_paragraph(anchor_paragraph), "key_items": key_items(body),
            "uncertain": not bool(anchor_paragraph),
        })

    # Merge agent synthesis only by an exact path/id or a unique exact title.
    extras = annotations.get("section_summaries", []) or []
    unmatched_annotations, alignment_methods = [], {}
    for index, extra in enumerate(extras):
        if not isinstance(extra, dict):
            unmatched_annotations.append({"index": index, "reason": "not an object"})
            continue
        matches = []
        method = None
        if extra.get("section_id"):
            matches = [s for s in section_notes if s["id"] == extra["section_id"]]
            method = "section_id"
        if not matches and extra.get("section_path"):
            matches = [s for s in section_notes if path_key(s["section_path"]) == path_key(extra["section_path"])]
            method = "exact section_path"
        if not matches and extra.get("section"):
            value = extra["section"]
            matches = [s for s in section_notes if path_key(s["section_path"]) == path_key(value)]
            method = "exact section path"
            if not matches:
                matches = [s for s in section_notes if path_key((s["section"],)) == path_key((value,))]
                method = "unique exact section title"
        if not matches and not extra.get("section") and not extra.get("section_path") and not extra.get("section_id"):
            if len(extras) == len(section_notes) and index < len(section_notes):
                matches = [section_notes[index]]
                method = "legacy ordered annotation without a section label"
        if len(matches) != 1:
            unmatched_annotations.append({"index": index, "section": extra.get("section"),
                                          "reason": "no unique exact section match"})
            continue
        note = matches[0]
        alignment_methods[note["id"]] = method
        for key in ("summary", "purpose", "data", "method", "conditions", "result",
                    "conclusion", "limitations", "transition"):
            if extra.get(key):
                note[key] = _value_text(extra[key])
        evidence = _annotation_evidence(extra)
        if evidence:
            old_anchor = note.get("anchor")
            if evidence.get("paragraph_id") is not None:
                note["anchor"] = evidence["paragraph_id"]
                note["paragraph_id"] = evidence["paragraph_id"]
                if evidence["paragraph_id"] != old_anchor and "page" not in evidence:
                    note["page"] = None
            for key in ("page", "quote"):
                if key in evidence:
                    note[key] = evidence[key]
            if evidence.get("section"):
                note["evidence_section"] = evidence["section"]
            if evidence.get("section_path"):
                # Expected evidence location may differ only if validation fails;
                # the structural hierarchy itself remains the paper's own.
                note["evidence_section_path"] = list(split_section_path(evidence["section_path"]))

    raw_card = annotations.get("card") or {}
    if isinstance(raw_card, dict):
        for supplied_name, supplied in raw_card.items():
            normalized_name = str(supplied_name).strip()
            field = FIELD_ALIASES.get(normalized_name, FIELD_ALIASES.get(canonical(normalized_name)))
            if field not in card:
                continue
            extra = supplied if isinstance(supplied, dict) else {"text": supplied}
            old_text = card[field].get("text", "")
            new_text = _value_text(extra.get("text")) if extra.get("text") is not None else old_text
            card[field]["text"] = new_text
            for key in ("conditions", "uncertainty"):
                if extra.get(key) is not None:
                    card[field][key] = _value_text(extra[key])
            evidence = _annotation_evidence(extra)
            if evidence:
                old_anchor = card[field].get("anchor")
                if evidence.get("paragraph_id") is not None:
                    card[field]["anchor"] = evidence["paragraph_id"]
                    card[field]["paragraph_id"] = evidence["paragraph_id"]
                    if evidence["paragraph_id"] != old_anchor and "page" not in evidence:
                        card[field]["page"] = None
                for key in ("page", "quote", "section"):
                    if key in evidence:
                        card[field][key] = evidence[key]
                # Never carry a previous candidate's path/page over to a new
                # annotation anchor; that could invalidate or misalign evidence.
                card[field]["section_path"] = list(split_section_path(evidence.get("section_path")))
                card[field]["uncertain"] = bool(extra.get("uncertain", False))
                card[field]["extraction_mode"] = "agent synthesis with supplied evidence"
            elif new_text != old_text:
                card[field]["requires_agent_evidence"] = True
                card[field]["uncertain"] = True
            if extra.get("not_reported"):
                card[field]["not_reported"] = True
                card[field]["anchor"] = card[field]["paragraph_id"] = None
                card[field]["quote"] = ""
            if field == "method" and extra.get("conditions") and not any(
                    FIELD_ALIASES.get(str(k), FIELD_ALIASES.get(canonical(k))) == "conditions" for k in raw_card):
                card["conditions"]["text"] = _value_text(extra["conditions"])
                for key in ("anchor", "paragraph_id", "quote", "section", "section_path", "page"):
                    card["conditions"][key] = card[field].get(key)
                card["conditions"]["extraction_mode"] = "conditions attached to agent method note"

    # Searchable knowledge entries, including aliases and stable IDs.
    knowledge_points = []
    for raw in annotations.get("knowledge_points", []) or []:
        if not isinstance(raw, dict):
            continue
        concept = raw.get("concept") or raw.get("term") or raw.get("label") or ""
        statement = raw.get("statement") or raw.get("note") or raw.get("definition") or ""
        if not concept or not statement:
            continue
        evidence = _annotation_evidence(raw)
        anchor = evidence.get("paragraph_id")
        if anchor is None and not isinstance(raw.get("anchor"), dict):
            anchor = raw.get("anchor")
        point_type = str(raw.get("type") or "concept").lower()
        if point_type not in {"concept", "variable", "method", "conclusion"}:
            point_type = "concept"
        knowledge_points.append({
            "concept": str(concept), "statement": _value_text(statement), "type": point_type,
            "aliases": raw.get("aliases") if isinstance(raw.get("aliases"), list) else
                       ([raw["aliases"]] if raw.get("aliases") else []),
            "section": evidence.get("section", raw.get("section", "")),
            "section_path": list(split_section_path(evidence.get("section_path") or raw.get("section_path"))),
            "anchor": anchor, "paragraph_id": anchor, "page": normalize_page(evidence.get("page")),
            "quote": evidence.get("quote", raw.get("quote", "")),
            "uncertainty": raw.get("uncertainty", ""),
            "uncertain": bool(raw.get("uncertain", False)),
        })

    if not knowledge_points:
        for section in section_notes:
            for item in section.get("key_items", []):
                found = None
                for paragraph in all_paras:
                    if paragraph.get("section_id") != section["id"]:
                        continue
                    for sentence in split_sent(drop_heading(paragraph["text"])):
                        if item in sentence:
                            found = (paragraph, sentence)
                            break
                    if found:
                        break
                if found:
                    paragraph, sentence = found
                    knowledge_points.append({
                        "concept": item, "statement": sentence,
                        "type": "variable" if re.search(r"\d", item) else "concept",
                        "aliases": [], "section": paragraph.get("section"),
                        "section_path": list(split_section_path(paragraph.get("section_path"))),
                        "anchor": paragraph["paragraph_id"], "paragraph_id": paragraph["paragraph_id"],
                        "page": paragraph.get("page"), "quote": sentence,
                        "uncertainty": "", "uncertain": False,
                    })
        if not knowledge_points:
            for section in section_notes:
                if section.get("summary") and section.get("anchor"):
                    knowledge_points.append({
                        "concept": section["section"], "statement": section["summary"],
                        "type": "concept", "aliases": [], "section": section["section"],
                        "section_path": section["section_path"], "anchor": section["anchor"],
                        "paragraph_id": section["anchor"], "page": section.get("page"),
                        "quote": section.get("quote", ""), "uncertainty": "", "uncertain": False,
                    })

    knowledge_points = dedup_knowledge(knowledge_points)
    for index, point in enumerate(knowledge_points, 1):
        point["id"] = "kp-%03d" % index
        point["label"] = point["concept"]
        point["definition"] = point["statement"]
        point["search_text"] = " | ".join(str(v) for v in [
            point["concept"], " ".join(point.get("aliases", [])), point["statement"],
            point.get("section") or "", point.get("uncertainty") or ""] if v)

    # Validate once and directly reuse those same records in evidence_map.
    evidence_map = []
    validation_targets = ([("paper_card", key, item, item.get("section_path") or item.get("section"))
                           for key, item in card.items()]
                          + [("section", note["section"], note,
                              note.get("evidence_section_path") or note["section_path"])
                             for note in section_notes]
                          + [("knowledge_point", point["concept"], point,
                              point.get("section_path") or point.get("section"))
                             for point in knowledge_points])
    for kind, label, item, expected_section in validation_targets:
        expected_page = item.get("page")
        evidence = anchor_record(item.get("anchor") or item.get("paragraph_id"),
                                 item.get("quote", ""), all_paras,
                                 section=expected_section, page=expected_page)
        validate_section_title(item.get("section"), evidence)
        validate_section_title(item.get("evidence_section"), evidence)
        if item.get("requires_agent_evidence"):
            evidence["evidence_valid"] = False
            evidence["validation_errors"].append(
                "agent changed the field text without supplying a supporting anchor and quote")
        item["evidence_valid"] = evidence["evidence_valid"]
        item["evidence_errors"] = list(evidence["validation_errors"])
        if item.get("anchor") is None and evidence.get("anchor") is not None:
            item["anchor"] = evidence["anchor"]
        item["paragraph_id"] = evidence.get("paragraph_id") or item.get("paragraph_id")
        if item.get("page") is None:
            item["page"] = evidence.get("source_page")
        if not item.get("section"):
            item["section"] = evidence.get("source_section")
        if not item.get("section_path"):
            item["section_path"] = evidence.get("source_section_path", [])
        if not item.get("quote") and evidence.get("quote"):
            item["quote"] = evidence["quote"]
        item["uncertain"] = bool(item.get("uncertain")) or not evidence["evidence_valid"]
        evidence_map.append({"kind": kind, "label": label,
                             "note_id": item.get("id") or label, **evidence})
        item["all_evidence_valid"] = evidence["evidence_valid"]
        for alternate in item.get("alternate_anchors", []):
            alternate_evidence = anchor_record(
                alternate.get("paragraph_id") or alternate.get("anchor"),
                alternate.get("quote", ""), all_paras,
                section=alternate.get("section_path") or alternate.get("section"),
                page=alternate.get("page"))
            validate_section_title(alternate.get("section"), alternate_evidence)
            alternate["evidence_valid"] = alternate_evidence["evidence_valid"]
            alternate["evidence_errors"] = list(alternate_evidence["validation_errors"])
            for source_key in ("source_section", "source_section_path", "source_page", "source_file"):
                if source_key in alternate_evidence:
                    alternate[source_key] = alternate_evidence[source_key]
            item["all_evidence_valid"] = (item["all_evidence_valid"]
                                          and alternate_evidence["evidence_valid"])
            if not alternate_evidence["evidence_valid"]:
                item["uncertain"] = True
            evidence_map.append({"kind": kind, "label": label,
                                 "note_id": item.get("id") or label,
                                 "alternate": True, **alternate_evidence})

    knowledge_index = [{
        "id": point["id"], "label": point["label"], "aliases": point.get("aliases", []),
        "type": point["type"], "search_text": point["search_text"],
        "section": point.get("section"), "section_path": point.get("section_path", []),
        "paragraph_id": point.get("paragraph_id"), "page": point.get("page"),
    } for point in knowledge_points]
    section_hierarchy = build_hierarchy(section_notes)
    notes_markdown = render_notes(title, abstract, card, section_notes, knowledge_points)
    with open(os.path.join(args.output, "notes.md"), "w", encoding="utf-8") as handle:
        handle.write(notes_markdown)

    missing_fields = [field for field, item in card.items() if not item.get("text")]
    uncertain_card_fields = [field for field, item in card.items() if item.get("uncertain")]
    invalid_evidence = [e for e in evidence_map if not e["evidence_valid"]]
    source_files = sorted({p.get("source_file") for p in all_paras if p.get("source_file")})
    coverage = {
        "required_card_fields": list(card.keys()),
        "populated_card_fields": [field for field in card if field not in missing_fields],
        "missing_card_fields": missing_fields,
        "uncertain_card_fields": uncertain_card_fields,
        "valid_evidence": len(evidence_map) - len(invalid_evidence),
        "total_evidence": len(evidence_map),
        "section_annotations_aligned": len(alignment_methods),
        "section_annotations_unmatched": len(unmatched_annotations),
    }
    notes = {
        "schema": "note-builder/v3", "title": title, "abstract": abstract,
        "paper_card": card, "sections": section_notes, "section_hierarchy": section_hierarchy,
        "knowledge_points": knowledge_points, "knowledge_index": knowledge_index,
        "evidence_map": evidence_map,
        "coverage": coverage,
        "source_materials": source_files,
        "stats": {"paragraphs": len(all_paras), "sections": len(section_notes),
                  "knowledge_points": len(knowledge_points),
                  "pages": len({p.get("page") for p in all_paras if p.get("page") is not None})},
    }
    with open(os.path.join(args.output, "notes.json"), "w", encoding="utf-8") as handle:
        json.dump(notes, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(args.output, "knowledge_index.json"), "w", encoding="utf-8") as handle:
        json.dump({"case_id": case.get("case_id"), "entries": knowledge_index},
                  handle, ensure_ascii=False, indent=2)

    uncertainty = []
    if not all_paras:
        uncertainty.append("no paper material detected under input; task.md and instruction files are excluded as sources")
    if missing_fields:
        uncertainty.append("required fields not reported or not extracted: " + ", ".join(missing_fields))
    remaining_uncertain_card = [field for field in uncertain_card_fields if field not in missing_fields]
    if remaining_uncertain_card:
        uncertainty.append("card fields still marked uncertain or requiring semantic verification: "
                           + ", ".join(remaining_uncertain_card))
    if not knowledge_points:
        uncertainty.append("no searchable knowledge entries could be built")
    if invalid_evidence:
        uncertainty.append("%d evidence records are missing or failed quote/section/page validation" % len(invalid_evidence))
    if unmatched_annotations:
        uncertainty.append("%d section annotations were not merged because no unique exact section matched"
                           % len(unmatched_annotations))
    if case.get("case_id") is None:
        uncertainty.append("case_id is absent from case.json")
    complete = bool(all_paras and knowledge_points and case.get("case_id") is not None
                    and not missing_fields and not uncertain_card_fields
                    and not invalid_evidence and not unmatched_annotations)
    diagnostics = {
        "input_files": sorted(files.keys()),
        "excluded_as_paper_source": sorted(name for name in files if is_non_material_filename(name)),
        "source_files": source_files,
        "case_json_keys": sorted(case.keys()),
        "section_alignment_methods": alignment_methods,
        "unmatched_section_annotations": unmatched_annotations,
        "coverage": coverage,
        "output_contract_fields": [],
        "unmapped_output_contract_fields": [],
    }
    canonical_result = {
        "case_id": case.get("case_id"), "status": "complete" if complete else "partial",
        "sources": {"paragraphs": len(all_paras), "sections": len(section_notes),
                    "files": source_files},
        "source_files": source_files, "uncertainty": uncertainty,
        "change_log": [
            "built %d ordered sections and a 7-field paper card from %d source paragraphs"
            % (len(section_notes), len(all_paras)),
            "validated each note against paragraph, section, page when supplied, and a verbatim quote",
            "excluded task.md and instruction files from scientific source extraction",
        ],
        "title": title, "abstract": abstract, "paper_card": card,
        "sections": section_notes, "section_hierarchy": section_hierarchy,
        "knowledge_points": knowledge_points, "knowledge_index": knowledge_index,
        "evidence_map": evidence_map, "coverage": coverage, "notes": notes,
        "notes_markdown": notes_markdown, "editable_notes": notes_markdown,
        "notes_file": "notes.md", "notes_json": "notes.json",
        "knowledge_index_file": "knowledge_index.json",
        "editable_outputs": ["notes.md", "notes.json", "knowledge_index.json"],
        "diagnostics": diagnostics,
    }
    result, mapping, unmapped = populate_contract(contract, canonical_result, notes, notes_markdown)
    diagnostics["output_contract_fields"] = mapping
    diagnostics["unmapped_output_contract_fields"] = unmapped
    # Ensure diagnostics references in result and nested notes stay truthful.
    result["diagnostics"] = diagnostics
    with open(os.path.join(args.output, "result.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)

    print(json.dumps({"status": result["status"], "paragraphs": len(all_paras),
                      "sections": len(section_notes), "knowledge_points": len(knowledge_points),
                      "invalid_evidence": len(invalid_evidence)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
