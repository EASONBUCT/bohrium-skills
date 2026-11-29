#!/usr/bin/env python3
"""note-builder single entry point.

Turns a paper (PDF or paragraph-indexed JSON/text) into structured notes: a
paper card with the five core fields (research question, data, method, main
findings, limitations) plus per-section notes, every note anchored back to its
source location (paragraph id / page) with a verbatim quote.

The script reads the real material and produces the notes deterministically;
the agent may drop an optional /app/work/annotations.json with richer summaries,
which the script merges and anchors.

Usage:
  python run.py [--input /input] [--work /app/work] [--output /app/output]
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys


def discover(root):
    out = {}
    for dp, _d, files in os.walk(root):
        for fn in files:
            out[fn.lower()] = os.path.join(dp, fn)
    return out


def _read(p):
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with open(p, "r", encoding=enc) as f:
                return f.read()
        except Exception:
            continue
    return ""


def _loadj(p):
    try:
        return json.loads(_read(p))
    except Exception:
        return None


def read_docx(path):
    """Extract paragraph text from a .docx (a zip holding word/document.xml)."""
    try:
        import zipfile
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="replace")
        paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
        out = []
        for p in paras:
            texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S)
            out.append("".join(texts))
        return "\n\n".join(out)
    except Exception:
        return ""


def walk_strings(obj, out):
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            walk_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            walk_strings(v, out)


def _balanced_json(text, start):
    pairs = {"{": "}", "[": "]"}
    opening = text[start]
    stack, quoted, escaped = [pairs[opening]], False, False
    for i in range(start + 1, len(text)):
        ch = text[i]
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
            continue
        if ch == '"':
            quoted = True
        elif ch in pairs:
            stack.append(pairs[ch])
        elif stack and ch == stack[-1]:
            stack.pop()
            if not stack:
                return text[start:i + 1]
    return None


def contract_from(files, case):
    c = {}
    raw = case.get("output_contract") if isinstance(case, dict) else None
    if isinstance(raw, dict):
        c.update(raw)
    md = _read(files.get("task.md", ""))
    assigned = []
    for m in re.finditer(r'"output_contract"\s*:\s*', md):
        start = m.end()
        if start < len(md) and md[start] in "[{":
            frag = _balanced_json(md, start)
            try:
                d = json.loads(frag) if frag else None
                if isinstance(d, dict):
                    assigned.append(d)
            except Exception:
                pass
    for d in assigned:
        c.update(d)
    if not assigned:
        for m in re.finditer(r'```json\s*(.*?)```', md, re.S):
            try:
                d = json.loads(m.group(1))
                if isinstance(d, dict):
                    c.update(d.get("output_contract") if isinstance(d.get("output_contract"), dict) else d)
            except Exception:
                pass
    return c


def contract_result(contract):
    c = contract if isinstance(contract, dict) else {}
    props = c.get("properties")
    if isinstance(props, dict):
        out = {}
        for key, spec in props.items():
            typ = spec.get("type") if isinstance(spec, dict) else None
            out[key] = [] if typ == "array" else ({} if typ == "object" else None)
    else:
        out = dict(c)
    if isinstance(c.get("required"), list):
        for key in c["required"]:
            out.setdefault(key, None)
    return out


HEAD_RE = re.compile(
    r"^(Abstracts?|摘要|Introductions?|Related Work|Methods?|Experiments?|Results?|Discussions?|Conclusions?|References|附录|致谢|参考文献|引言|相关工作|方法|实验|结果|讨论|结论)\b|^\d+(\.\d+)*\.?\s+\S",
    re.I)


def as_list(x):
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for k in ("paragraphs", "items", "entries", "records", "sections", "documents"):
            if isinstance(x.get(k), list):
                return x[k]
    return []


def text_of(p):
    if isinstance(p, str):
        return p
    if not isinstance(p, dict):
        return ""
    for k in ("text", "content", "body", "paragraph", "para", "value", "title"):
        if isinstance(p.get(k), str):
            return p[k]
    return ""


def pid_of(p, i):
    if not isinstance(p, dict):
        return "para-%d" % i
    for k in ("paragraph_id", "para_id", "id", "pid", "paragraphId"):
        if p.get(k):
            return str(p[k])
    return "para-%d" % i


MATERIAL_NAMES = ("material.json", "primary-material.json", "secondary-material.json",
                  "paper.json", "manuscript.json", "document.json", "content.json",
                  "paragraphs.json", "sections.json")


def _extract_paragraphs(node, out):
    """Recursively pull substantial paragraph texts out of a JSON tree,
    preserving section headings so section alignment survives."""
    if isinstance(node, list):
        for item in node:
            _extract_paragraphs(item, out)
    elif isinstance(node, dict):
        # section node: heading + a children key
        heading = None
        for hk in ("heading", "section", "title", "label", "name"):
            v = node.get(hk)
            if isinstance(v, str) and v.strip():
                heading = v.strip()
                break
        children_key = next((k for k in ("paragraphs", "items", "content", "body", "children")
                             if k in node), None)
        if heading and children_key:
            out.append({"paragraph_id": pid_of(node, len(out)), "text": heading})
            _extract_paragraphs(node[children_key], out)
            return
        t = text_of(node)
        if t.strip() and len(t.strip()) >= 25:
            out.append({"paragraph_id": pid_of(node, len(out)), "text": t.strip()})
            return  # a paragraph node: do not double-count its children
        for k in ("paragraphs", "sections", "items", "content", "body", "children"):
            if k in node:
                _extract_paragraphs(node[k], out)


def load_paragraphs(files):
    # 1. known material filenames first
    for name in MATERIAL_NAMES:
        if name in files:
            data = _loadj(files[name])
            out = []
            _extract_paragraphs(data, out)
            if out:
                return out
    # 2. any JSON with substantial text, ranked by total length; skip manifests
    ranked = []
    for fname, path in files.items():
        if (not fname.endswith(".json")) or fname in ("case.json", "corpus-manifest.json",
                                                       "manifest.json", "metadata.json"):
            continue
        data = _loadj(path)
        out = []
        _extract_paragraphs(data, out)
        total = sum(len(p["text"]) for p in out)
        if total:
            ranked.append((total, out))
    if ranked:
        ranked.sort(key=lambda x: -x[0])
        return ranked[0][1]
    # 3. PDF
    for fname, path in files.items():
        if fname.endswith(".pdf"):
            tool = shutil.which("pdftotext") or "pdftotext"
            txt = os.path.join(args_out_tmp(), "extracted.txt")
            try:
                subprocess.run([tool, "-layout", path, txt], check=True,
                               capture_output=True, timeout=120)
                raw = _read(txt)
            except Exception:
                raw = ""
            out = []
            for i, blk in enumerate(re.split(r"\n\s*\n", raw)):
                if blk.strip():
                    out.append({"paragraph_id": "p%d" % i, "text": blk.strip()})
            if out:
                return out
            break
    # 3b. docx
    for fname, path in files.items():
        if fname.endswith(".docx"):
            raw = read_docx(path)
            out = []
            for i, blk in enumerate(re.split(r"\n\s*\n", raw)):
                if blk.strip():
                    out.append({"paragraph_id": "p%d" % i, "text": blk.strip()})
            if out:
                return out
            break
    # 3c. case.json embedded long strings
    if isinstance(case := _loadj(files.get("case.json", "")), dict):
        strs = []
        walk_strings(case, strs)
        for s in strs:
            if len(s) > 200:
                out = []
                for i, blk in enumerate(re.split(r"\n\s*\n", s)):
                    if blk.strip():
                        out.append({"paragraph_id": "case-p%d" % i, "text": blk.strip()})
                if len(out) >= 2:
                    return out
    # 4. txt/md
    for fname, path in files.items():
        if fname.endswith((".txt", ".md")):
            raw = _read(path)
            out = []
            for i, blk in enumerate(re.split(r"\n\s*\n", raw)):
                if blk.strip():
                    out.append({"paragraph_id": "p%d" % i, "text": blk.strip()})
            if out:
                return out
            break
    return []


def args_out_tmp():
    return os.environ.get("WORK_TMP", "/tmp")


def split_sections(paras):
    """Group paragraphs into sections by heading; split inline 'Heading\nbody' blocks."""
    sections = []
    cur = None
    for p in paras:
        text = p["text"].strip()
        lines = text.split("\n", 1)
        if HEAD_RE.match(lines[0].strip()) and len(lines[0].strip()) < 60:
            if cur:
                sections.append(cur)
            cur = {"section": lines[0].strip(), "paragraphs": [p]}
            if len(lines) > 1 and lines[1].strip():
                cur["paragraphs"].append({"paragraph_id": p["paragraph_id"],
                                          "text": lines[1].strip()})
        elif HEAD_RE.match(text):
            if cur:
                sections.append(cur)
            cur = {"section": text, "paragraphs": [p]}
        else:
            if cur is None:
                cur = {"section": "(front)", "paragraphs": []}
            cur["paragraphs"].append(p)
    if cur:
        sections.append(cur)
    return sections


def key_items(text):
    """Deterministic extraction of citable anchors: numbers, terms, citations."""
    items = []
    for m in re.finditer(r"\[\d+(?:[-,]\d+)*\]", text):
        items.append(m.group(0))
    for m in re.finditer(r"\b\d+(?:\.\d+)?\s*(?:%|nm|°C|mm|kg|s|ms|mL|mol|Hz|GHz)\b", text):
        items.append(m.group(0))
    for m in re.finditer(r"\b(?:Fig(?:ure)?\.?|Table|Tab\.)\s*\d+\b", text, re.I):
        items.append(m.group(0))
    return items[:12]


def split_sent(text):
    return [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", text.strip()) if s.strip()]


def drop_heading(text):
    """Remove an inline section heading prefix while retaining the body verbatim."""
    text = (text or "").strip()
    lines = text.split("\n", 1)
    if len(lines) == 2 and HEAD_RE.match(lines[0].strip()) and len(lines[0].strip()) < 60:
        return lines[1].strip()
    return "" if HEAD_RE.match(text) and len(text) < 60 else text


def anchor_record(anchor, quote, paras):
    """Resolve an anchor to the real paragraph and verify the supplied quote."""
    paragraph = next((p for p in paras if p["paragraph_id"] == anchor), None)
    if not paragraph:
        return {"anchor": anchor, "quote": quote or "", "evidence_valid": False}
    source = paragraph["text"]
    supplied = (quote or "").strip()
    if not supplied:
        return {"anchor": anchor, "quote": source[:180], "evidence_valid": True}
    valid = bool(supplied and (supplied in source or
                               re.sub(r"\s+", " ", supplied) in re.sub(r"\s+", " ", source)))
    return {"anchor": anchor, "quote": supplied if valid else source[:180],
            "evidence_valid": valid}


FIELD_PATTERNS = {
    "research_question": [r"\?",
                          r"\b(?:this paper|we|our work)\s+(?:address|aim|investigate|examine|explore|study|seek)\w*",
                          r"\b(?:objective|goal|research question)s?\b"],
    "data": [r"\b(?:dataset|corpus|benchmark|data ?set|database|samples?|participants?)\b",
             r"\b\d+(?:\.\d+)?\s*(?:%|nm|°C|mm|kg|s|ms|mL|mol|Hz|GHz)\b"],
    "method": [r"\b(?:method|model|approach|framework|algorithm|network|architecture)\b",
               r"\b(?:we|this paper)\s+(?:propose|present|develop|design)"],
    "findings": [r"\b(?:improve|outperform|achieve|increase|reduce|show|demonstrate|indicate)\w*\b",
                 r"\b(?:results?|findings?)\b"],
    "limitations": [r"\b(?:limit|limitation|shortcoming|drawback|future work|however|although|remains?)\b"],
}


def extract_field(paras, patterns):
    """Return the best-matching sentence for a field, anchored to its source."""
    for p in paras:
        text = p["text"]
        for pat in patterns:
            if re.search(pat, text, re.I):
                for s in split_sent(text):
                    if re.search(pat, s, re.I):
                        return {"text": s, "anchor": p["paragraph_id"], "quote": s[:140]}
    return {"text": "", "anchor": None, "quote": ""}


def extract_title(case, sections):
    t = case.get("title") or case.get("paper_title") or case.get("name")
    if isinstance(t, str) and t.strip():
        return t.strip()
    if sections and sections[0]["section"] != "(front)":
        return sections[0]["section"]
    return ""


def render_notes(title, abstract, card, sections, knowledge_points):
    """Human-readable, editable note that mirrors the paper's own structure."""
    lines = ["# " + (title or "Structured paper notes"), ""]
    if abstract:
        lines.extend(["## Abstract", "", abstract, ""])
    lines.extend(["## Paper card", ""])
    for key, item in card.items():
        lines.append("- **%s**: %s (anchor: %s)" %
                     (item.get("field", key), item.get("text") or "Not reported",
                      item.get("anchor") or "unavailable"))
    lines.append("")
    for sn in sections:
        lines.extend(["## " + sn["section"], "", sn.get("summary", ""), ""])
        for key in ("purpose", "method", "result", "conclusion", "limitations"):
            if sn.get(key):
                lines.append("- **%s**: %s" % (key, sn[key]))
        if sn.get("key_items"):
            lines.append("- **Key items**: " + ", ".join(sn["key_items"]))
        lines.append("- **Anchor**: %s" % (sn.get("anchor") or "unavailable"))
        lines.append("")
    if knowledge_points:
        lines.extend(["## Searchable knowledge points", ""])
        for kp in knowledge_points:
            lines.append("- **%s** — %s (anchor: %s)" %
                         (kp.get("concept", ""), kp.get("statement", ""),
                          kp.get("anchor") or "unavailable"))
    return "\n".join(lines).strip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--output", default="/app/output")
    args = ap.parse_args(argv)

    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)
    os.environ["WORK_TMP"] = args.work

    files = discover(args.input)
    case = _loadj(files.get("case.json", "")) or {}
    contract = contract_from(files, case)
    annotations = _loadj(os.path.join(args.work, "annotations.json")) or {}

    paras = load_paragraphs(files)
    sections = split_sections(paras)

    # Paper card: five fields, each anchored to a matching sentence (with a
    # section-based fallback so the card is never empty).
    all_paras = [p for sec in sections for p in sec["paragraphs"]]
    section_first = {}
    for sec in sections:
        name = sec["section"].lower()
        if "abstract" in name or "摘要" in name:
            section_first.setdefault("research_question", sec["paragraphs"][0] if sec["paragraphs"] else None)
        elif "method" in name or "方法" in name:
            section_first.setdefault("method", sec["paragraphs"][0] if sec["paragraphs"] else None)
        elif "result" in name or "结果" in name:
            section_first.setdefault("findings", sec["paragraphs"][0] if sec["paragraphs"] else None)
        elif "discussion" in name or "conclusion" in name or "结论" in name:
            section_first.setdefault("limitations", sec["paragraphs"][0] if sec["paragraphs"] else None)

    def field_note(fname, label):
        r = extract_field(all_paras, FIELD_PATTERNS.get(fname, []))
        if r["text"]:
            text = drop_heading(r["text"])
            return {"field": label, "text": text, "anchor": r["anchor"],
                    "quote": r["quote"], "uncertain": False}
        p = section_first.get(fname)
        if p:
            text = drop_heading(p["text"])
            return {"field": label, "text": text, "anchor": p["paragraph_id"],
                    "quote": text[:140], "uncertain": False}
        return {"field": label, "text": "", "anchor": None, "quote": "",
                "uncertain": True}

    card = {
        "research_question": field_note("research_question", "研究问题"),
        "data": field_note("data", "数据"),
        "method": field_note("method", "方法"),
        "findings": field_note("findings", "主要发现"),
        "limitations": field_note("limitations", "局限"),
    }

    title = extract_title(case, sections)
    abstract = ""
    for sec in sections:
        if "abstract" in sec["section"].lower() or "摘要" in sec["section"]:
            abstract = " ".join(drop_heading(p["text"]) for p in sec["paragraphs"]).strip()
            break

    section_notes = []
    for sec in sections:
        body = " ".join(drop_heading(p["text"]) for p in sec["paragraphs"]).strip()
        topic = " ".join(split_sent(body)[:2])[:300]
        anchor = next((p["paragraph_id"] for p in sec["paragraphs"]
                       if drop_heading(p["text"])), None)
        section_notes.append({
            "section": sec["section"],
            "summary": topic,
            "anchor": anchor,
            "key_items": key_items(body),
            "uncertain": False,
        })

    # Merge agent understanding by section name, not by list position.
    anno = annotations if isinstance(annotations, dict) else {}
    extras = anno.get("section_summaries", []) or []
    by_name = {str(x.get("section", "")).strip().lower(): x for x in extras
               if isinstance(x, dict) and x.get("section")}
    for i, sn in enumerate(section_notes):
        extra = by_name.get(sn["section"].strip().lower())
        if extra is None and i < len(extras) and isinstance(extras[i], dict):
            extra = extras[i]
        if not extra:
            continue
        for key in ("summary", "purpose", "method", "result", "conclusion", "limitations"):
            if extra.get(key):
                sn[key] = extra[key]
    for fname, extra in (anno.get("card") or {}).items():
        if fname in card and isinstance(extra, dict) and extra.get("text"):
            card[fname].update(extra)

    # Searchable, deduplicated knowledge points with source anchors.
    knowledge_points = []
    for kp in anno.get("knowledge_points", []) or []:
        if not isinstance(kp, dict):
            continue
        concept = kp.get("concept") or kp.get("term") or ""
        statement = kp.get("statement") or kp.get("note") or ""
        if concept and statement:
            knowledge_points.append({"concept": concept, "statement": statement,
                                     "section": kp.get("section", ""),
                                     "anchor": kp.get("paragraph_id", kp.get("anchor")),
                                     "quote": kp.get("quote", "")})
    if not knowledge_points:
        for sn in section_notes:
            for item in sn.get("key_items", []):
                knowledge_points.append({"concept": item, "statement": sn["summary"],
                                         "section": sn["section"], "anchor": sn["anchor"],
                                         "quote": sn["summary"][:140]})
    deduped_kp = []
    seen_kp = set()
    for kp in knowledge_points:
        key = (kp["concept"].lower(), kp["statement"].lower())
        if key not in seen_kp:
            seen_kp.add(key)
            deduped_kp.append(kp)
    knowledge_points = deduped_kp

    # Validate every evidence pointer against the real source paragraphs.
    for item in list(card.values()) + section_notes + knowledge_points:
        evidence = anchor_record(item.get("anchor"), item.get("quote", ""), all_paras)
        item.update(evidence)
        item["uncertain"] = not evidence["evidence_valid"]
    evidence_map = [{"kind": kind, "label": label, **anchor_record(anchor, quote, all_paras)}
                    for kind, label, anchor, quote in
                    [("paper_card", k, v.get("anchor"), v.get("quote")) for k, v in card.items()]
                    + [("section", s["section"], s.get("anchor"), s.get("quote")) for s in section_notes]
                    + [("knowledge_point", k["concept"], k.get("anchor"), k.get("quote"))
                       for k in knowledge_points]]

    with open(os.path.join(args.output, "notes.md"), "w", encoding="utf-8") as f:
        f.write(render_notes(title, abstract, card, section_notes, knowledge_points))

    notes = {
        "schema": "note-builder/v2",
        "title": title,
        "abstract": abstract,
        "paper_card": card,
        "sections": section_notes,
        "knowledge_points": knowledge_points,
        "evidence_map": evidence_map,
        "stats": {"paragraphs": len(paras), "sections": len(section_notes),
                  "knowledge_points": len(knowledge_points)},
    }
    with open(os.path.join(args.output, "notes.json"), "w", encoding="utf-8") as f:
        json.dump(notes, f, ensure_ascii=False, indent=2)

    result = contract_result(contract)
    result.update({
        "case_id": case.get("case_id"),
        "status": "complete" if (paras and knowledge_points and
                                  all(v.get("text") for v in card.values()) and
                                  all(e["evidence_valid"] for e in evidence_map)) else "partial",
        "sources": {"paragraphs": len(paras), "sections": len(section_notes)},
        "uncertainty": ([] if paras else ["no paper material detected under input"])
                       + (["%d evidence anchors could not be verified" %
                           sum(1 for e in evidence_map if not e["evidence_valid"])]
                          if any(not e["evidence_valid"] for e in evidence_map) else []),
        "change_log": ["built %d sections and a 5-field paper card from %d paragraphs"
                       % (len(section_notes), len(paras))],
        "title": title,
        "abstract": abstract,
        "paper_card": card,
        "sections": section_notes,
        "knowledge_points": knowledge_points,
        "evidence_map": evidence_map,
        "notes_file": "notes.md",
        "diagnostics": {
            "input_files": sorted(files.keys()),
            "case_json_keys": sorted(case.keys()) if isinstance(case, dict) else [],
        },
    })
    with open(os.path.join(args.output, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(json.dumps({"status": result["status"], "paragraphs": len(paras),
                      "sections": len(section_notes)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
