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
import copy
import hashlib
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
    """Return every input file keyed by its relative path without collapsing names.

    Basenames are not unique keys: two directories may legitimately contain
    different PDFs both named ``paper.pdf``.  Path case is retained as well, so
    case-sensitive filesystems cannot lose ``Paper.pdf`` beside ``paper.pdf``.
    """
    out = {}
    root = os.path.abspath(root)
    for dp, dirs, files in os.walk(root):
        dirs.sort(key=lambda value: (value.lower(), value))
        for fn in sorted(files, key=lambda value: (value.lower(), value)):
            path = os.path.join(dp, fn)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            out[rel] = path
    return out


def named_file(files, basename):
    """Find a root input file case-insensitively without discarding others."""
    for key, path in files.items():
        if "/" not in key and key.lower() == basename:
            return path
    return ""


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
    md = _read(named_file(files, "task.md"))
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


def _ocr_image_order(path):
    match = re.search(r"-(\d+)\.png$", path, re.I)
    return (0, int(match.group(1)), path) if match else (1, 0, path)


def ocr_pdf(pdf_path, out_dir):
    """OCR a PDF with no text layer using only actually available local tools."""
    renderer = shutil.which("pdftoppm")
    engine = shutil.which("tesseract")
    if not renderer or not engine:
        return "", "scanned PDF has no text layer; pdftoppm/tesseract OCR tools unavailable"
    # Isolate page images by full PDF path: same-named PDFs in different
    # directories must never reuse each other's OCR pages in the work directory.
    digest = hashlib.sha256(os.path.abspath(pdf_path).encode("utf-8")).hexdigest()[:12]
    image_prefix = "ocr-%s-page" % digest
    prefix = os.path.join(out_dir, image_prefix)
    try:
        subprocess.run([renderer, "-r", "200", "-png", pdf_path, prefix],
                       check=True, capture_output=True, timeout=240)
    except Exception as e:
        return "", "PDF rendering for OCR failed: %s" % e
    images = [os.path.join(out_dir, f) for f in os.listdir(out_dir)
              if f.startswith(image_prefix + "-") and f.lower().endswith(".png")]
    images.sort(key=_ocr_image_order)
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
    with open(os.path.join(out_dir, "ocr-%s.txt" % digest), "w", encoding="utf-8") as f:
        f.write(raw)
    return raw, None


def inferred_page_count(raw):
    """Infer physical pages from pdftotext form feeds, including blank pages."""
    if not raw:
        return None
    pages = raw.split("\f")
    if len(pages) > 1 and pages[-1] == "":
        pages.pop()
    return len(pages) if pages else None


def _ocr_source_matches(given, source):
    if not given:
        return True
    given = str(given).replace("\\", "/").lstrip("./").lower()
    source = str(source).replace("\\", "/").lstrip("./").lower()
    return given == source or ("/" not in given and given == source.rsplit("/", 1)[-1])


def agent_ocr_pdf(work_dir, source, expected_pages=None, require_source=False):
    """Load real agent/tool OCR from WORK/ocr_pages.json.

    Returns ``(raw, error, audit)``.  ``raw is None`` with no error means the
    optional override is absent or belongs only to another PDF.  Page numbers
    are one-based, unique and checked against the pdftotext page count when it
    is available.  Missing pages remain blank so later text keeps its real page.
    """
    path = os.path.join(work_dir, "ocr_pages.json")
    if not os.path.isfile(path):
        return None, None, None
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            payload = json.load(f)
    except Exception as e:
        return None, "invalid %s: %s" % (path, e), None

    default_source = None
    if isinstance(payload, dict) and "pages" in payload:
        default_source = payload.get("source") or payload.get("file") or payload.get("pdf")
        records = payload.get("pages")
    elif isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        # A JSON object has string keys, so {"1": "page text"} is accepted;
        # digit-string page values are normalized, while booleans/floats fail.
        records = [{"page": k, "text": v} for k, v in payload.items()]
    else:
        return None, "ocr_pages.json must be a list or an object with a pages array", None

    if isinstance(records, dict):
        records = [{"page": k, "text": v} for k, v in records.items()]
    if not isinstance(records, list) or not records:
        return None, "ocr_pages.json pages must be a non-empty array or page/text object", None

    selected = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            return None, "OCR page record %d is not an object" % index, None
        record_source = (record.get("source") or record.get("file") or
                         record.get("pdf") or default_source)
        if record_source and not _ocr_source_matches(record_source, source):
            continue
        if require_source and not record_source:
            return None, ("ocr_pages.json needs a source/file field for each page when "
                          "multiple PDFs are present"), None
        if require_source:
            normalize = lambda value: str(value).replace("\\", "/").lstrip("./").lower()
            if normalize(record_source) != normalize(source):
                return None, ("OCR source must be the full input-relative PDF path; a basename "
                              "is ambiguous for duplicate PDF names"), None
        selected.append(record)
    if not selected:
        return None, None, None

    page_text = {}
    for index, record in enumerate(selected):
        page = record.get("page")
        if isinstance(page, str) and page.isdigit():
            page = int(page)
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            return None, "OCR page record %d has an invalid one-based integer page" % index, None
        text = record.get("text")
        if not isinstance(text, str) or not text.strip():
            return None, "OCR page %d has missing or empty text" % page, None
        if expected_pages is not None and page > expected_pages:
            return None, ("OCR page %d exceeds the PDF's inferred page count %d" %
                          (page, expected_pages)), None
        if page in page_text:
            return None, "OCR page %d is duplicated" % page, None
        page_text[page] = text

    pages = sorted(page_text)
    missing = ([p for p in range(1, expected_pages + 1) if p not in page_text]
               if expected_pages is not None else [])
    last_page = expected_pages if expected_pages is not None else max(pages)
    raw = "\f".join(page_text.get(p, "") for p in range(1, last_page + 1)) + "\f"
    audit = {
        "method": "agent/tool OCR",
        "path": path,
        "source": source,
        "pages": pages,
        "expected_pages": expected_pages,
        "missing_pages": missing,
        "coverage_verified": expected_pages is not None,
        "uncertainty": ("agent/tool OCR text requires character-level comparison with the "
                        "rendered PDF; OCR confidence is not independently verified"),
    }
    return raw, None, audit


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


def parse_raw_text(raw, source, layout=False):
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
                    if layout:
                        # Private working data for conservative header-span
                        # analysis; removed before JSON serialization.  Ordinary
                        # reading-order/OCR whitespace is not layout evidence.
                        block["_layout_lines"] = list(cur)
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


def _character_problem(char):
    """Explain why a Unicode code point needs source-glyph review."""
    codepoint = ord(char)
    if codepoint == 0xFFFD:
        return "Unicode replacement character; the source glyph was not decoded faithfully"
    if ((codepoint < 32 and char not in "\t\n\r") or
            0x7F <= codepoint <= 0x9F):
        return "unexpected control character in extracted text"
    if (0xE000 <= codepoint <= 0xF8FF or
            0xF0000 <= codepoint <= 0xFFFFD or
            0x100000 <= codepoint <= 0x10FFFD):
        return "private-use code point; the PDF font/glyph mapping requires visual verification"
    return None


def audit_character_fidelity(blocks, source=""):
    """Screen formulas and visibly suspect text without changing any glyphs.

    A clean code-point screen is not a claim that PDF font mapping or rendered
    glyph appearance was independently verified.  Suspect offsets are zero-based
    Unicode code-point offsets into ``extracted_text`` and retain page/block
    anchors so the original page can be inspected.
    """
    audits = []
    for block in blocks:
        text = block.get("text", "")
        suspects = []
        for offset, char in enumerate(text):
            reason = _character_problem(char)
            if reason:
                suspects.append({
                    "offset": offset,
                    "codepoint": "U+%04X" % ord(char),
                    "reason": reason,
                })
        if block.get("type") != "formula" and not suspects:
            continue
        entry = {
            "block_id": block.get("block_id"),
            "page": block.get("page"),
            "source": block.get("source") or source,
            "block_type": block.get("type"),
            "extracted_text": text,
            "status": "review_required" if suspects else "no_suspect_unicode_detected",
            "suspect_characters": suspects,
            "method": "Unicode code-point screen; extracted glyphs preserved without substitution",
            "uncertainty": ("a clean code-point screen does not independently verify the PDF "
                            "font mapping or rendered glyph appearance"),
        }
        if block.get("type") == "formula":
            number = re.search(
                r"\(\s*([A-Za-z]*\d+(?:[.-]\d+)*[A-Za-z]?)\s*\)\s*$", text)
            entry["formula_number"] = number.group(1) if number else None
        if suspects:
            codepoints = ", ".join(dict.fromkeys(s["codepoint"] for s in suspects))
            message = "character fidelity review required for " + codepoints
            prior = block.get("uncertainty")
            block["uncertainty"] = (prior + "; " + message) if prior else message
        audits.append(entry)
    return audits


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


def _caption_for_table(blocks, table_index):
    """Return the immediately governing table caption, if one is explicit."""
    table = blocks[table_index]
    j = table_index - 1
    while j >= 0 and blocks[j]["page"] == table["page"]:
        if blocks[j]["type"] == "header_footer":
            j -= 1
            continue
        if blocks[j]["type"] == "caption" and re.match(
                r"^(?:Table|Tab\.?|表)\s*", blocks[j]["text"], re.I):
            return j
        return None
    return None


def _caption_table_id(text):
    m = re.match(r"^(?:Table|Tab\.?|表)\s*([A-Za-z]*\d+(?:[.-]\d+)*)", text.strip(), re.I)
    return m.group(1).lower() if m else None


def _is_continued_caption(text):
    return bool(re.search(
        r"\(\s*(?:continued|cont(?:inued)?\.?|cont['’]d)\s*\)|"
        r"\bcontinued\b|\bcont['’]?d\.?\s*$|续表|接上表", text, re.I))


def _normalized_row(row):
    return [re.sub(r"\s+", " ", str(c).strip()).casefold() for c in row]


def merge_continued_tables(blocks, source=""):
    """Merge only adjacent-page fragments with caption and continuation evidence.

    A merge needs the same explicit table number on both pages, compatible
    column counts, and either a continued caption on the later page or an
    identical repeated header.  Different table numbers never merge merely
    because their headers look alike.  Original fragment IDs/pages and caption
    evidence are retained in ``continuation_provenance``.
    """
    result = list(blocks)
    removed = set()
    previous = None
    for index, current in enumerate(blocks):
        if current.get("type") != "table" or not current.get("rows"):
            continue
        if previous is None:
            previous = index
            continue
        prior = blocks[previous]
        prior_pages = prior.get("pages") or [prior["page"]]
        if current["page"] != prior_pages[-1] + 1:
            previous = index
            continue
        prior_caption_index = _caption_for_table(blocks, previous)
        current_caption_index = _caption_for_table(blocks, index)
        if prior_caption_index is None or current_caption_index is None:
            previous = index
            continue
        prior_caption = blocks[prior_caption_index]
        current_caption = blocks[current_caption_index]
        prior_id = _caption_table_id(prior_caption["text"])
        current_id = _caption_table_id(current_caption["text"])
        prior_rows = prior.get("rows") or []
        current_rows = current.get("rows") or []
        prior_width = max((len(r) for r in prior_rows), default=0)
        current_width = max((len(r) for r in current_rows), default=0)
        same_header = bool(prior_rows and current_rows and
                           _normalized_row(prior_rows[0]) == _normalized_row(current_rows[0]))
        continued = _is_continued_caption(current_caption["text"])
        if not (prior_id and prior_id == current_id and prior_width and
                prior_width == current_width and (continued or same_header)):
            previous = index
            continue

        provenance = prior.get("continuation_provenance")
        if provenance is None:
            provenance = {
                "source": source,
                "block_id_scope": "original pre-merge IDs within this PDF",
                "pages": list(prior_pages),
                "fragments": [{
                    "original_block_id": prior.get("block_id"),
                    "page": prior["page"],
                    "row_start": 0,
                    "row_end": len(prior_rows) - 1,
                    "caption_block_id": prior_caption.get("block_id"),
                    "caption_page": prior_caption["page"],
                    "caption": prior_caption["text"],
                }],
                "evidence": [],
                "repeated_headers_removed": 0,
            }
            prior["continuation_provenance"] = provenance
        row_start = len(prior_rows)
        rows_to_add = current_rows[1:] if same_header else current_rows
        prior_rows.extend(copy.deepcopy(rows_to_add))
        provenance["repeated_headers_removed"] += 1 if same_header else 0
        if same_header:
            provenance["evidence"].append({
                "type": "repeated_header",
                "page": current["page"],
                "block_id": current.get("block_id"),
                "header": copy.deepcopy(current_rows[0]),
            })
        if continued:
            provenance["evidence"].append({
                "type": "continued_caption",
                "page": current_caption["page"],
                "block_id": current_caption.get("block_id"),
                "text": current_caption["text"],
            })
        provenance["evidence"].append({
            "type": "matching_table_caption",
            "table_id": current_id,
            "page": current_caption["page"],
            "block_id": current_caption.get("block_id"),
        })
        provenance["pages"].append(current["page"])
        provenance["fragments"].append({
            "original_block_id": current.get("block_id"),
            "page": current["page"],
            "row_start": row_start,
            "row_end": len(prior_rows) - 1,
            "caption_block_id": current_caption.get("block_id"),
            "caption_page": current_caption["page"],
            "caption": current_caption["text"],
            "repeated_header_removed": same_header,
        })
        prior["pages"] = list(provenance["pages"])
        prior["text"] = (prior.get("text", "") + " | " + current.get("text", "")).strip(" |")
        # Header analysis applies to the first fragment's original lines only.
        removed.add(index)
        # Keep pointing at the surviving first block for a possible third page.
    result = [b for i, b in enumerate(result) if i not in removed]
    return result


def _positioned_cells(line):
    """Locate the cells produced by table_cells without guessing blank cells."""
    cells = table_cells(line)
    positioned = []
    cursor = 0
    for cell in cells:
        match = re.search(re.escape(cell), line[cursor:])
        if not match:
            return None
        start = cursor + match.start()
        end = cursor + match.end()
        positioned.append({"text": cell, "start": start, "end": end})
        cursor = end
    return positioned


def detect_merged_header(block):
    """Return aligned two-tier header paths only when geometry supports them."""
    rows = block.get("rows") or []
    lines = block.get("_layout_lines") or []
    provenance = block.get("continuation_provenance") or {}
    fragments = provenance.get("fragments") or []
    if fragments:
        first_count = fragments[0].get("row_end", -1) + 1
        rows = rows[:first_count]
    if len(rows) < 4 or len(lines) < len(rows) or len(rows[0]) >= len(rows[1]):
        return None
    if len(rows[1]) < 2:
        return None
    data_widths = [len(r) for r in rows[2:]]
    if (data_widths.count(len(rows[1])) < 2 or
            any(not re.search(r"[A-Za-z\u4e00-\u9fff]", str(c))
                for c in rows[0] + rows[1])):
        return None
    top = _positioned_cells(lines[0])
    leaves = _positioned_cells(lines[1])
    if not top or not leaves or len(top) != len(rows[0]) or len(leaves) != len(rows[1]):
        return None
    top_centers = [(c["start"] + c["end"]) / 2.0 for c in top]
    groups = [[] for _ in top]
    for leaf_index, leaf in enumerate(leaves):
        center = (leaf["start"] + leaf["end"]) / 2.0
        parent = min(range(len(top_centers)), key=lambda i: abs(top_centers[i] - center))
        groups[parent].append(leaf_index)
    if any(not group for group in groups) or not any(len(group) > 1 for group in groups):
        return None
    for parent, group in enumerate(groups):
        center = top_centers[parent]
        first, last = leaves[group[0]], leaves[group[-1]]
        group_center = (first["start"] + last["end"]) / 2.0
        tolerance = max(5.0, (last["end"] - first["start"]) * 0.35)
        if len(group) == 1:
            leaf_center = (first["start"] + first["end"]) / 2.0
            if abs(center - leaf_center) > max(6.0, (first["end"] - first["start"])):
                return None
        elif not (first["start"] <= center <= last["end"] and
                  abs(center - group_center) <= tolerance):
            return None
    merged = []
    paths = [None] * len(leaves)
    for parent, group in enumerate(groups):
        if len(group) > 1:
            merged.append({
                "header_row": 0,
                "text": top[parent]["text"],
                "start_column": group[0],
                "end_column": group[-1],
                "colspan": len(group),
            })
        for leaf_index in group:
            path = [top[parent]["text"], leaves[leaf_index]["text"]]
            paths[leaf_index] = path if _normalized_row(path)[0] != _normalized_row(path)[1] else path[1:]
    return {
        "header_rows": 2,
        "header_confidence": "high",
        "header_method": "aligned two-row layout geometry",
        "merged_headers": merged,
        "column_paths": paths,
    }


def possible_merged_header(block):
    rows = block.get("rows") or []
    if len(rows) < 3 or len(rows[0]) >= len(rows[1]):
        return False
    text_rows = rows[0] + rows[1]
    return bool(text_rows and sum(bool(re.search(r"[A-Za-z\u4e00-\u9fff]", str(c)))
                                for c in text_rows) >= max(2, len(text_rows) // 2))


def table_data_entry(block):
    entry = {"block_id": block["block_id"], "page": block["page"],
             "rows": block.get("rows", [])}
    if block.get("source"):
        entry["source"] = block["source"]
    if block.get("pages"):
        entry["pages"] = list(block["pages"])
    if block.get("continuation_provenance"):
        entry["continuation_provenance"] = copy.deepcopy(block["continuation_provenance"])
    header = detect_merged_header(block)
    if header:
        entry.update(header)
    elif possible_merged_header(block):
        entry["header_confidence"] = "unresolved"
        entry["uncertainty"] = [
            "possible merged or multi-row header could not be aligned confidently; "
            "original rows are preserved and no spanning cells were invented"
        ]
    return entry


def _prose_column_segment(text):
    words = re.findall(r"[A-Za-z\u4e00-\u9fff]{2,}", text)
    nonspace = re.sub(r"\s", "", text)
    return (len(text.strip()) >= 10 and len(words) >= 2 and
            (not nonspace or sum(ch.isdigit() for ch in nonspace) / len(nonspace) < 0.35))


def audit_reading_order(layout_raw, source):
    """Audit likely multi-column pages using independent -layout line evidence."""
    audits = []
    for page_number, page in enumerate(split_pages(layout_raw), start=1):
        hits = {}
        for line_number, line in enumerate(page.splitlines(), start=1):
            for gap in re.finditer(r" {6,}", line):
                left = line[:gap.start()].rstrip()
                right = line[gap.end():].strip()
                if not (_prose_column_segment(left) and _prose_column_segment(right)):
                    continue
                boundary = (gap.start() + gap.end()) // 2
                bucket = int(round(boundary / 4.0))
                hits.setdefault(bucket, []).append({
                    "line": line_number,
                    "boundary_character": boundary,
                    "left": left[-100:],
                    "right": right[:100],
                })
        evidence = []
        for _bucket, group in sorted(hits.items()):
            if len(group) >= 2:
                evidence.extend(group[:3])
        if evidence:
            audits.append({
                "source": source,
                "page": page_number,
                "multi_column_detected": True,
                "reading_order": "pdftotext order retained; independent visual/coordinate verification required",
                "evidence": evidence[:6],
                "uncertainty": ("likely multi-column prose page; the -layout pass detects parallel "
                                "columns but does not prove that the reading-order pass is correct"),
            })
    return audits


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--output", default="/app/output")
    args = ap.parse_args(argv)

    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)

    files = discover(args.input)
    case = _loadj(named_file(files, "case.json")) or {}
    contract = contract_from(files, case)

    pdf_items = [(f, p) for f, p in files.items() if f.lower().endswith(".pdf")]
    all_blocks = []
    errors = []
    notes = []
    changes = []
    ocr_audits = []
    layout_audits = []
    extraction_methods = []
    extracted_pages = 0
    for source, pdf in pdf_items:
        ocr_current = None
        raw, err = pdf_to_text(pdf, args.work, layout=False)
        expected_pages = inferred_page_count(raw)
        if err or not re.sub(r"[\s\f]", "", raw):
            override_raw, override_err, override_audit = agent_ocr_pdf(
                args.work, source, expected_pages, require_source=len(pdf_items) > 1)
            if override_raw is not None:
                raw = override_raw
                ocr_current = "agent/tool OCR from ocr_pages.json"
                extraction_methods.append(ocr_current)
                ocr_audits.append(override_audit)
                notes.append("%s: %s" % (source, override_audit["uncertainty"]))
                if override_audit["missing_pages"]:
                    errors.append({
                        "file": source,
                        "error": "agent/tool OCR did not supply every PDF page",
                        "missing_pages": override_audit["missing_pages"],
                    })
                if not override_audit["coverage_verified"]:
                    errors.append({
                        "file": source,
                        "error": ("agent/tool OCR page coverage is unverified because the PDF "
                                  "page count could not be inferred"),
                    })
                err = None
            else:
                ocr_raw, ocr_err = ocr_pdf(pdf, args.work)
                if ocr_raw:
                    raw = ocr_raw
                    ocr_current = "pdftoppm + tesseract OCR"
                    extraction_methods.append(ocr_current)
                    ocr_audit = {
                        "method": "tesseract", "source": source,
                        "pages": list(range(1, (inferred_page_count(raw) or 0) + 1)),
                        "expected_pages": expected_pages,
                        "coverage_verified": True,
                        "uncertainty": ("tesseract OCR text requires character-level comparison "
                                        "with the rendered PDF"),
                    }
                    ocr_audits.append(ocr_audit)
                    notes.append("%s: %s" % (source, ocr_audit["uncertainty"]))
                    if override_err:
                        notes.append("%s: OCR override ignored; %s" % (source, override_err))
                    err = None
                else:
                    if override_err:
                        ocr_err = "%s; %s" % (override_err, ocr_err)
                    errors.append({"file": source,
                                   "error": err or "no usable text layer", "ocr": ocr_err})
                    continue
        else:
            extraction_methods.append(
                "pdftotext reading-order pass; separate layout pass for table cells")
        pdf_blocks = parse_raw_text(raw, source)
        if ocr_current:
            for block in pdf_blocks:
                block["extraction"] = ocr_current
                block["uncertainty"] = "OCR text requires character-level review"
        # A separate layout pass supplies table cells only. Replace a same-page
        # primary table or insert beside its caption instead of appending duplicates.
        layout_tables = []
        if not ocr_current:
            layout_raw, layout_err = pdf_to_text(pdf, args.work, layout=True)
            if not layout_err:
                layout_audits.extend(audit_reading_order(layout_raw, source))
                layout_tables = [b for b in parse_raw_text(layout_raw, source, layout=True)
                                 if b["type"] == "table"]
            else:
                notes.append("%s: layout/table audit unavailable: %s" % (source, layout_err))
        merged = merge_table_blocks(pdf_blocks, layout_tables)
        before_tables = sum(b["type"] == "table" for b in merged)
        merged = merge_continued_tables(merged, source)
        after_tables = sum(b["type"] == "table" for b in merged)
        if after_tables < before_tables:
            changes.append("%s: merged %d cross-page table fragment(s) with caption/header evidence" %
                           (source, before_tables - after_tables))
        if len(pdf_items) > 1:
            for block in merged:
                block["source"] = source
        extracted_pages += len({b["page"] for b in merged})
        all_blocks.extend(mark_running_headers(merged))

    # Text fallback is only for genuinely text-based cases, never a substitute
    # for a failed/scanned PDF and never any task.md instructions themselves.
    if not all_blocks and not pdf_items:
        for f, p in files.items():
            if (f.lower().endswith((".txt", ".md")) and
                    os.path.basename(f).lower() != "task.md"):
                text_blocks = parse_raw_text(_read(p), f)
                all_blocks.extend(mark_running_headers(text_blocks))
                extraction_methods.append("eligible text input fallback")
                extracted_pages = len({b["page"] for b in all_blocks})
                break

    # Layout replacement and continuation removal can leave stale or duplicate
    # IDs, especially with multiple PDFs.  Renumber once after all merges.
    for index, block in enumerate(all_blocks):
        block["block_id"] = "b%d" % index
    default_source = pdf_items[0][0] if len(pdf_items) == 1 else ""
    character_audits = audit_character_fidelity(all_blocks, default_source)
    for audit in character_audits:
        if audit["status"] == "review_required":
            errors.append({
                "file": audit["source"],
                "block_id": audit["block_id"],
                "page": audit["page"],
                "error": ("extracted text contains Unicode glyphs requiring "
                          "character-fidelity review"),
                "codepoints": list(dict.fromkeys(
                    item["codepoint"] for item in audit["suspect_characters"])),
            })
    meta = extract_metadata(all_blocks, case)
    table_data = [table_data_entry(b) for b in all_blocks if b["type"] == "table"]
    for table in table_data:
        for uncertainty in table.get("uncertainty", []):
            notes.append("%s: %s" % (table["block_id"], uncertainty))
    for block in all_blocks:
        block.pop("_layout_lines", None)
    with open(os.path.join(args.output, "document.md"), "w", encoding="utf-8") as f:
        f.write(document_markdown(all_blocks))
    parsed = {
        "schema": "pdf-parser/v2",
        "source": [f for f, _p in pdf_items] or ["text-input"],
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
            "pages": extracted_pages,
            "blocks": len(all_blocks),
            "by_type": {t: sum(1 for b in all_blocks if b["type"] == t)
                        for t in sorted({b["type"] for b in all_blocks})},
        },
        "reading_order_audit": layout_audits,
        "ocr_audit": ocr_audits,
        "character_fidelity_audit": character_audits,
        "errors": errors,
        "notes": notes,
    }
    with open(os.path.join(args.output, "parsed.json"), "w", encoding="utf-8") as f:
        json.dump(parsed, f, ensure_ascii=False, indent=2)

    source_info = {"pdfs": [f for f, _p in pdf_items], "blocks": len(all_blocks)}
    ocr_paths = [a["path"] for a in ocr_audits if a.get("path")]
    if ocr_paths:
        source_info["ocr_pages"] = ocr_paths
    result = contract_result(contract)
    result.update({
        "case_id": case.get("case_id"),
        "extraction_method": "; ".join(dict.fromkeys(extraction_methods)) or "no successful extraction",
        "status": "complete" if all_blocks and not errors else "partial",
        "sources": source_info,
        "uncertainty": (errors + notes) if (errors or notes) else ([] if all_blocks else
                                              ["no PDF or eligible text input found"]),
        "change_log": (["extracted %d blocks across %d pages" %
                        (len(all_blocks), parsed["stats"]["pages"]),
                        "derived title, authors, abstract, section tree, and %d references"
                        % len(meta["references"])] + changes),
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
        "reading_order_audit": layout_audits,
        "ocr_audit": ocr_audits,
        "character_fidelity_audit": character_audits,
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
