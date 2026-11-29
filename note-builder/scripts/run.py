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


def contract_from(files, case):
    c = dict(case.get("output_contract") or {}) if isinstance(case, dict) else {}
    md = _read(files.get("task.md", ""))
    for m in re.finditer(r'"output_contract"\s*:\s*(\{.*?\})', md, re.S):
        try:
            d = json.loads(m.group(1))
            if isinstance(d, dict):
                c.update(d)
        except Exception:
            pass
    for m in re.finditer(r'```json\s*(\{.*?\})\s*```', md, re.S):
        try:
            d = json.loads(m.group(1))
            if isinstance(d, dict):
                for k, v in d.items():
                    c.setdefault(k, v)
        except Exception:
            pass
    return c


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
    return items[:12]


def split_sent(text):
    return [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", text.strip()) if s.strip()]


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
            return {"field": label, "text": r["text"], "anchor": r["anchor"],
                    "quote": r["quote"], "uncertain": False}
        p = section_first.get(fname)
        if p:
            return {"field": label, "text": p["text"], "anchor": p["paragraph_id"],
                    "quote": p["text"][:140], "uncertain": False}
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
            abstract = " ".join(p["text"] for p in sec["paragraphs"])
            break

    section_notes = []
    for sec in sections:
        body = " ".join(p["text"] for p in sec["paragraphs"])
        topic = " ".join(split_sent(body)[:2])[:300]
        section_notes.append({
            "section": sec["section"],
            "summary": topic,
            "anchor": sec["paragraphs"][0]["paragraph_id"] if sec["paragraphs"] else None,
            "key_items": key_items(body),
            "uncertain": False,
        })

    # Merge agent summaries if provided.
    anno = annotations if isinstance(annotations, dict) else {}
    for sn, extra in zip(section_notes, anno.get("section_summaries", []) or []):
        if isinstance(extra, dict) and extra.get("summary"):
            sn["summary"] = extra["summary"]
    for fname, extra in (anno.get("card") or {}).items():
        if fname in card and isinstance(extra, dict) and extra.get("text"):
            card[fname].update(extra)

    notes = {
        "schema": "note-builder/v2",
        "title": title,
        "abstract": abstract,
        "paper_card": card,
        "sections": section_notes,
        "stats": {"paragraphs": len(paras), "sections": len(section_notes)},
    }
    with open(os.path.join(args.output, "notes.json"), "w", encoding="utf-8") as f:
        json.dump(notes, f, ensure_ascii=False, indent=2)

    result = dict(contract)
    result.update({
        "case_id": case.get("case_id"),
        "status": "complete" if paras else "partial",
        "sources": {"paragraphs": len(paras), "sections": len(section_notes)},
        "uncertainty": [] if paras else ["no paper material detected under input"],
        "change_log": ["built %d sections and a 5-field paper card from %d paragraphs"
                       % (len(section_notes), len(paras))],
        "title": title,
        "abstract": abstract,
        "paper_card": card,
        "sections": section_notes,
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
