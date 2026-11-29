#!/usr/bin/env python3
"""pdf-parser single entry point.

Deterministically parses the PDF(s) under the input directory into structured
blocks: title, authors/affiliations, abstract, section headings, paragraphs,
figure/table captions, tables, formulas, and references, each with its page
number, block id, and verbatim text. The script runs pdftotext itself so the
extracted text is genuinely derived from the real file, not from an answer
layer.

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

HEAD_RE = re.compile(
    r"^(?:Abstracts?|摘要|Introductions?|Related Work|Methods?|Experiments?|Results?|"
    r"Discussions?|Conclusions?|References|附录|致谢|参考文献|引言|相关工作|方法|实验|结果|讨论|结论)\b",
    re.I)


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


def pdf_to_text(pdf_path, out_dir, layout=False):
    """Return per-page text. Default mode preserves reading order; -layout is
    reserved for table geometry because it can interleave multi-column prose."""
    txt_path = os.path.join(out_dir, "layout.txt" if layout else "reading.txt")
    tool = shutil.which("pdftotext") or "/usr/bin/pdftotext"
    if not tool and os.name == "nt":
        tool = "pdftotext"
    cmd = [tool] + (["-layout"] if layout else []) + [pdf_path, txt_path]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    except Exception:
        try:
            # Last-resort raw stream extraction if the primary mode fails.
            subprocess.run([tool, "-raw", pdf_path, txt_path],
                           check=True, capture_output=True, timeout=120)
        except Exception as e:
            return "", str(e)
    return _read(txt_path), None


def ocr_pdf(pdf_path, out_dir):
    """OCR a PDF with no text layer using only actually available local tools."""
    renderer = shutil.which("pdftoppm")
    engine = shutil.which("tesseract")
    if not renderer or not engine:
        return "", "scanned PDF has no text layer; pdftoppm/tesseract OCR tools unavailable"
    prefix = os.path.join(out_dir, "ocr-page")
    try:
        subprocess.run([renderer, "-r", "200", "-png", pdf_path, prefix],
                       check=True, capture_output=True, timeout=240)
    except Exception as e:
        return "", "PDF rendering for OCR failed: %s" % e
    images = sorted(os.path.join(out_dir, f) for f in os.listdir(out_dir)
                    if f.startswith("ocr-page-") and f.lower().endswith(".png"))
    if not images:
        return "", "PDF rendering for OCR produced no page images"
    lang = "eng"
    try:
        listed = subprocess.run([engine, "--list-langs"], capture_output=True,
                                text=True, timeout=20)
        langs = set((listed.stdout or "").splitlines())
        if "eng" in langs and "chi_sim" in langs:
            lang = "eng+chi_sim"
    except Exception:
        pass
    pages = []
    for image in images:
        try:
            p = subprocess.run([engine, image, "stdout", "-l", lang, "--psm", "3"],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=120)
        except Exception as e:
            return "", "OCR failed for %s: %s" % (os.path.basename(image), e)
        if p.returncode != 0:
            return "", "OCR failed for %s: %s" % (os.path.basename(image), p.stderr[-300:])
        pages.append(p.stdout)
    raw = "\f".join(pages)
    if not raw.strip():
        return "", "OCR completed but produced no text"
    with open(os.path.join(out_dir, "ocr.txt"), "w", encoding="utf-8") as f:
        f.write(raw)
    return raw, None


def split_pages(raw):
    pages = re.split(r"\f", raw)
    return pages


def classify_block(text):
    t = text.strip()
    if not t:
        return "empty"
    if re.match(r"^(Fig(ure)?\.?|Table|Tab\.)\s", t, re.I):
        return "caption"
    named = re.match(r"^(Abstracts?|摘要|Introductions?|Related Work|Methods?|Experiments?|Results?|Discussions?|Conclusions?|References|附录|致谢|参考文献|引言|相关工作|方法|实验|结果|讨论|结论)\b", t, re.I)
    if named:
        rest = t[named.end():].strip()
        if not rest or rest.startswith(":") or rest[0].islower():
            return "heading"
    if re.match(r"^[\*†‡§]\s*\S", t) and len(t) <= 300:
        return "footnote"
    if re.match(r"^\[\s*\d+\s*\]", t):
        return "reference"
    if re.match(r"^[1-9]\d*(?:\.\d+)*\.?\s+(?=[A-Za-z\u4e00-\u9fff])", t):
        if re.search(r"\b(1[89]|20)\d{2}\b|et al\.|\(\d{4}\)|doi:", t):
            return "reference"
        return "heading" if len(t) <= 80 else "paragraph"
    if len(t) <= 160 and (re.search(r"[=≥≤≈×±→∂∑∫√]", t) or re.search(r"\(\s*\d+\s*\)\s*$", t)):
        return "formula"
    return "paragraph"


def table_cells(line):
    """Split layout rows using wide gaps and numeric cell boundaries."""
    parts = re.split(r"\s{2,}", line.strip())
    cells = []
    for part in parts:
        if re.search(r"\S\s+[-+]?\d", part):
            cells.extend(re.split(r"\s+(?=[-+]?\d)", part))
        else:
            cells.append(part)
    return [c.strip() for c in cells if c.strip()]


def is_table(lines, allow_text=False):
    """Detect tables without mistaking multi-column prose for tabular data."""
    if len(lines) < 3:
        return False
    cells = [len(table_cells(ln)) for ln in lines if ln.strip()]
    numeric_rows = sum(bool(re.search(
        r"\b\d+\.\d+\b|\b\d+(?:%|s|ms|nm|mm|kg|Hz|GHz)\b", ln, re.I))
        for ln in lines if ln.strip())
    return (len(cells) >= 3 and all(c >= 2 for c in cells)
            and (allow_text or numeric_rows >= 2))


def parse_raw_text(raw, source):
    blocks = []
    bid = 0

    def structural_kind(t):
        if len(t) <= 100 and not re.search(r"\s{2,}", t):
            named = HEAD_RE.match(t)
            if named:
                rest = t[named.end():].strip()
                if not rest or rest.startswith(":") or rest[0].islower():
                    return "heading"
            if (re.match(r"^[1-9]\d*(?:\.\d+)*\.?\s+(?=[A-Za-z\u4e00-\u9fff])", t)
                    and not re.search(r"\b(?:18|19|20)\d{2}\b|et al\.|doi:", t, re.I)):
                return "heading"
        if re.match(r"^(Fig(ure)?\.?|Table|Tab\.)\s", t, re.I):
            return "caption"
        if re.match(r"^\[\s*\d+\s*\]", t):
            return "reference"
        if re.match(r"^[\*†‡§]\s*\S", t) and len(t) <= 300:
            return "footnote"
        if classify_block(t) == "formula":
            return "formula"
        return None

    for pno, page in enumerate(split_pages(raw), start=1):
        lines = [ln.rstrip() for ln in page.splitlines()]
        cur, mode = [], None

        def flush():
            nonlocal bid
            if not cur:
                return
            table_caption = bool(blocks and blocks[-1]["page"] == pno and
                                 blocks[-1]["type"] == "caption" and
                                 re.match(r"^(Table|Tab\.)", blocks[-1]["text"], re.I))
            if is_table(cur, allow_text=table_caption):
                text = " | ".join(ln.strip() for ln in cur)
                btype = "table"
                rows = [table_cells(ln) for ln in cur if ln.strip()]
                width = max((len(r) for r in rows), default=0)
                for i, ln in enumerate(cur):
                    if i < len(rows) and len(rows[i]) < width and len(ln.split()) == width:
                        rows[i] = ln.split()
            else:
                text = " ".join(ln.strip() for ln in cur).strip()
                btype = classify_block(text)
                rows = None
            if text:
                block = {"block_id": "b%d" % bid, "page": pno, "type": btype, "text": text}
                if rows:
                    block["rows"] = rows
                blocks.append(block)
                bid += 1
            cur.clear()

        for ln in lines:
            t = ln.strip()
            if not t:
                flush()
                mode = None
                continue
            kind = structural_kind(t)
            if kind:
                flush()
                cur.append(ln)
                mode = kind
                if kind in ("heading", "formula"):
                    flush()
                    mode = None
                continue
            # A caption may wrap, but a multi-column line after it starts the
            # table body and must not be swallowed by the caption block.
            if mode == "caption" and len(re.split(r"\s{2,}", t)) >= 2:
                flush()
                mode = None
            cur.append(ln)
        flush()
    return blocks


def first_blocks(blocks, n=8):
    return blocks[:n]


def mark_running_headers(blocks):
    """Mark short text repeated on multiple pages as header/footer candidates."""
    pages_by_text = {}
    for b in blocks:
        if b["type"] == "paragraph" and 0 < len(b["text"]) < 140:
            key = re.sub(r"\d+", "#", b["text"].strip().lower())
            pages_by_text.setdefault(key, set()).add(b["page"])
    for b in blocks:
        key = re.sub(r"\d+", "#", b["text"].strip().lower())
        if b["type"] == "paragraph" and len(pages_by_text.get(key, ())) >= 2:
            b["type"] = "header_footer"
    return blocks


def document_markdown(blocks):
    """Editable reading-order document with real table rows."""
    lines = []
    for b in blocks:
        if b["type"] == "header_footer":
            continue
        text = b["text"].strip()
        if not text:
            continue
        if b["type"] == "heading":
            lines.extend(["## " + text, ""])
        elif b["type"] == "table" and b.get("rows"):
            rows = [[c.replace("|", "\\|") for c in row] for row in b["rows"]]
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            lines.append("| " + " | ".join(rows[0]) + " |")
            lines.append("| " + " | ".join(["---"] * width) + " |")
            for row in rows[1:]:
                lines.append("| " + " | ".join(row) + " |")
            lines.append("")
        else:
            lines.extend([text, ""])
    return "\n".join(lines)


def section_level(text):
    m = re.match(r"^(\d+(?:\.\d+)*)\.?\s", text.strip())
    if m:
        return len(m.group(1).split("."))
    return 1


def extract_metadata(blocks, case=None):
    """Derive title, authors, abstract, section tree, figures/tables/formulas/references."""
    case = case if isinstance(case, dict) else {}
    case_meta = case.get("metadata") if isinstance(case.get("metadata"), dict) else {}
    authors = case.get("authors") or case_meta.get("authors") or ""
    if isinstance(authors, list):
        authors = "; ".join(str(x) for x in authors)
    meta = {"title": case.get("title") or case_meta.get("title") or "",
            "authors": authors,
            "affiliations": case.get("affiliations") or case_meta.get("affiliations") or "",
            "abstract": "", "sections": [], "figures": [], "tables": [],
            "formulas": [], "references": [], "footnotes": []}
    p1 = [b for b in blocks if b["page"] == 1]
    if not meta["title"]:
        for b in p1[:6]:
            t = b["text"].strip()
            if t and b["type"] not in ("caption", "reference", "formula", "table") and len(t) < 250:
                meta["title"] = t
                break
    if not meta["authors"]:
        for b in p1[1:8]:
            t = b["text"].strip()
            if t and len(t) < 300 and re.search(
                    r"@|university|institute|department|school|college|equal contribution|"
                    r"co-first|^[A-Z][a-zA-Z'\-]+(?:,|\s[A-Z][a-zA-Z'\-]+)", t, re.I):
                meta["authors"] = t
                break
    in_abs = False
    for b in blocks:
        if b["type"] == "heading" and re.match(r"^(Abstracts?|摘要)", b["text"], re.I):
            in_abs = True
            continue
        if in_abs:
            if b["type"] == "heading":
                break
            meta["abstract"] += " " + b["text"]
    meta["abstract"] = meta["abstract"].strip()
    for b in blocks:
        if b["type"] == "caption":
            target = meta["figures"] if re.match(r"^(Fig)", b["text"], re.I) else meta["tables"]
            target.append({"text": b["text"], "page": b["page"], "block_id": b["block_id"]})
        elif b["type"] == "formula":
            meta["formulas"].append({"text": b["text"], "page": b["page"], "block_id": b["block_id"]})
        elif b["type"] == "reference":
            meta["references"].append({"text": b["text"], "page": b["page"], "block_id": b["block_id"]})
        elif b["type"] == "footnote":
            meta["footnotes"].append({"text": b["text"], "page": b["page"], "block_id": b["block_id"]})
    for b in blocks:
        if b["type"] == "heading":
            meta["sections"].append({"heading": b["text"], "level": section_level(b["text"]),
                                     "page": b["page"], "block_id": b["block_id"]})
    return meta


def merge_table_blocks(primary, layout_tables):
    """Replace same-page primary tables with layout cells; never duplicate them."""
    result = list(primary)
    available_tables = {i for i, b in enumerate(primary) if b["type"] == "table"}
    for table in layout_tables:
        rows = table.get("rows") or []
        if rows:
            header = " ".join(rows[0]).strip()
            for b in result:
                if b["page"] == table["page"] and b["type"] == "caption" and header:
                    pos = b["text"].find(header)
                    if pos > 0:
                        b["text"] = b["text"][:pos].strip()
        existing = next((i for i in sorted(available_tables)
                         if result[i]["page"] == table["page"]), None)
        if existing is not None:
            result[existing] = table
            available_tables.remove(existing)
            continue
        same_page = [i for i, b in enumerate(result) if b["page"] == table["page"]]
        captions = [i for i in same_page if result[i]["type"] == "caption"]
        insert_at = (max(captions) + 1 if captions else
                     (max(same_page) + 1 if same_page else len(result)))
        result.insert(insert_at, table)
    for i, block in enumerate(result):
        block["block_id"] = "b%d" % i
    return result


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--output", default="/app/output")
    args = ap.parse_args(argv)

    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)

    files = discover(args.input)
    case = _loadj(files.get("case.json", "")) or {}
    contract = contract_from(files, case)

    pdfs = [p for f, p in files.items() if f.endswith(".pdf")]
    all_blocks = []
    errors = []
    notes = []
    used_ocr = False
    for pdf in pdfs:
        ocr_current = False
        raw, err = pdf_to_text(pdf, args.work, layout=False)
        if err or not re.sub(r"[\s\f]", "", raw):
            ocr_raw, ocr_err = ocr_pdf(pdf, args.work)
            if ocr_raw:
                raw = ocr_raw
                used_ocr = True
                ocr_current = True
                notes.append("%s: no usable text layer; OCR text requires character-level review" %
                             os.path.basename(pdf))
                err = None
            else:
                errors.append({"file": os.path.basename(pdf),
                               "error": err or "no usable text layer", "ocr": ocr_err})
                continue
        pdf_blocks = parse_raw_text(raw, os.path.basename(pdf))
        # A separate layout pass supplies table cells only. Replace a same-page
        # primary table or insert beside its caption instead of appending duplicates.
        layout_tables = []
        if not ocr_current:
            layout_raw, layout_err = pdf_to_text(pdf, args.work, layout=True)
            if not layout_err:
                layout_tables = [b for b in parse_raw_text(layout_raw, os.path.basename(pdf))
                                 if b["type"] == "table"]
        all_blocks.extend(merge_table_blocks(pdf_blocks, layout_tables))

    # Text fallback is only for genuinely text-based cases, never a substitute
    # for a failed/scanned PDF and never the task instructions themselves.
    if not all_blocks and not pdfs:
        for f, p in files.items():
            if f.endswith((".txt", ".md")) and f != "task.md":
                all_blocks.extend(parse_raw_text(_read(p), f))
                break

    all_blocks = mark_running_headers(all_blocks)
    meta = extract_metadata(all_blocks, case)
    table_data = [{"block_id": b["block_id"], "page": b["page"], "rows": b.get("rows", [])}
                  for b in all_blocks if b["type"] == "table"]
    with open(os.path.join(args.output, "document.md"), "w", encoding="utf-8") as f:
        f.write(document_markdown(all_blocks))
    parsed = {
        "schema": "pdf-parser/v2",
        "source": [os.path.basename(p) for p in pdfs] or ["text-input"],
        "title": meta["title"],
        "authors": meta["authors"],
        "affiliations": meta["affiliations"],
        "abstract": meta["abstract"],
        "sections": meta["sections"],
        "figures": meta["figures"],
        "tables": meta["tables"],
        "table_data": table_data,
        "formulas": meta["formulas"],
        "references": meta["references"],
        "footnotes": meta["footnotes"],
        "blocks": all_blocks,
        "stats": {
            "pages": len(set(b["page"] for b in all_blocks)),
            "blocks": len(all_blocks),
            "by_type": {t: sum(1 for b in all_blocks if b["type"] == t)
                        for t in sorted({b["type"] for b in all_blocks})},
        },
        "errors": errors,
        "notes": notes,
    }
    with open(os.path.join(args.output, "parsed.json"), "w", encoding="utf-8") as f:
        json.dump(parsed, f, ensure_ascii=False, indent=2)

    result = contract_result(contract)
    result.update({
        "case_id": case.get("case_id"),
        "extraction_method": ("pdftoppm + tesseract OCR" if used_ocr else
                              "pdftotext reading-order pass; separate layout pass for table cells"),
        "status": "complete" if all_blocks and not errors else "partial",
        "sources": {"pdfs": [os.path.basename(p) for p in pdfs],
                    "blocks": len(all_blocks)},
        "uncertainty": (errors + notes) if (errors or notes) else ([] if all_blocks else
                                              ["no PDF or eligible text input found"]),
        "change_log": ["extracted %d blocks across %d pages" %
                       (len(all_blocks), parsed["stats"]["pages"]),
                       "derived title, authors, abstract, section tree, and %d references"
                       % len(meta["references"])],
        "title": meta["title"],
        "authors": meta["authors"],
        "affiliations": meta["affiliations"],
        "abstract": meta["abstract"],
        "sections": meta["sections"],
        "figures": meta["figures"],
        "tables": meta["tables"],
        "table_data": table_data,
        "formulas": meta["formulas"],
        "references": meta["references"],
        "footnotes": meta["footnotes"],
        "blocks": all_blocks,
    })
    with open(os.path.join(args.output, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(json.dumps({"status": result["status"],
                      "blocks": len(all_blocks),
                      "pages": parsed["stats"]["pages"],
                      "by_type": parsed["stats"]["by_type"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
