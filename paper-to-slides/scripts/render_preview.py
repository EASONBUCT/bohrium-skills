#!/usr/bin/env python3
"""Render a PPTX to fresh, verified PDF/PNG previews and a persistent report.

No renderer available is a partial result, not a successful preview.  Existing
 previews are removed before conversion so a failed run cannot pass off stale
files as current output.
"""

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from contextlib import contextmanager


@contextmanager
def _temporary_directory(prefix):
    # Ordinary mkdir avoids restrictive ACLs produced by TemporaryDirectory in
    # some Windows sandboxes; behavior is equivalent on normal runtimes.
    path = os.path.join(tempfile.gettempdir(), prefix + uuid.uuid4().hex)
    os.mkdir(path)
    try:
        yield path
    finally:
        shutil.rmtree(path)


def _write_json(path, value):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(cmd, timeout=180):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                                timeout=timeout, check=False)
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return None, "", "tool not found"
    except subprocess.TimeoutExpired as exc:
        return 124, str(exc.stdout or ""), "timeout after %ss" % timeout
    except Exception as exc:
        return None, "", str(exc)


def _valid_file(path, magic):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < len(magic):
            return False
        with open(path, "rb") as f:
            return f.read(len(magic)) == magic
    except OSError:
        return False


def _remove_stale(out_dir, base):
    """Only remove this deck's known preview names directly inside out_dir."""
    root = os.path.abspath(out_dir)
    candidates = [os.path.join(root, base + ".pdf")]
    candidates.extend(os.path.join(root, name) for name in os.listdir(root)
                      if re.fullmatch(r"page(?:_|-)\d+\.png", name, flags=re.IGNORECASE))
    for path in candidates:
        resolved = os.path.abspath(path)
        if os.path.dirname(resolved) == root and os.path.isfile(resolved):
            os.unlink(resolved)


def _tool_version(executable, flag="--version"):
    if not executable:
        return None
    code, out, err = run([executable, flag], timeout=20)
    text = (out or err).strip().splitlines()
    return text[0][:300] if code == 0 and text else "unavailable (exit %s)" % code


def _pdf_info(pdf_path):
    executable = shutil.which("pdfinfo")
    if not executable:
        return {"status": "skipped", "reason": "pdfinfo not found"}
    code, out, err = run([executable, pdf_path], timeout=30)
    if code != 0:
        return {"status": "failed", "error": (err or out).strip()[:500]}
    match = re.search(r"^Pages:\s+(\d+)", out, flags=re.MULTILINE)
    return {"status": "ok", "pages": int(match.group(1)) if match else None,
            "version": _tool_version(executable, "-v")}


def _pdf_fonts(pdf_path):
    executable = shutil.which("pdffonts")
    if not executable:
        return {"status": "skipped", "reason": "pdffonts not found"}
    code, out, err = run([executable, pdf_path], timeout=30)
    if code != 0:
        return {"status": "failed", "error": (err or out).strip()[:500]}
    fonts = []
    for line in out.splitlines()[2:]:
        if not line.strip():
            continue
        match = re.search(r"\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line)
        fonts.append({"name": line.split()[0],
                      "embedded": match.group(1) if match else "unknown",
                      "subset": match.group(2) if match else "unknown",
                      "unicode": match.group(3) if match else "unknown"})
    return {"status": "ok", "fonts": fonts,
            "not_embedded": [f["name"] for f in fonts if f["embedded"] == "no"]}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--deck", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--report", default=None, help="Default: OUT/render_report.json")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--require-render", action="store_true",
                        help="Exit 2 unless both a fresh PDF and at least one fresh PNG exist")
    args = parser.parse_args(argv)
    out_dir = os.path.abspath(args.out)
    report_path = args.report or os.path.join(out_dir, "render_report.json")
    os.makedirs(out_dir, exist_ok=True)
    report = {"deck": os.path.abspath(args.deck), "status": "failed",
              "pdf": None, "pages": [], "warnings": []}
    _write_json(report_path, report)
    if not os.path.isfile(args.deck):
        report.update({"error": "deck missing", "pdf_status": "failed", "png_status": "skipped"})
        _write_json(report_path, report)
        print(json.dumps(report, ensure_ascii=True), file=sys.stderr)
        return 1
    if not zipfile.is_zipfile(args.deck):
        report.update({"error": "deck is not a PPTX zip package", "pdf_status": "failed", "png_status": "skipped"})
        _write_json(report_path, report)
        print(json.dumps(report, ensure_ascii=True), file=sys.stderr)
        return 1

    deck = os.path.abspath(args.deck)
    base = os.path.splitext(os.path.basename(deck))[0]
    pdf_path = os.path.join(out_dir, base + ".pdf")
    _remove_stale(out_dir, base)
    report.update({"status": "partial", "deck_sha256": _sha256(deck),
                   "pdf_status": "pending", "png_status": "pending"})

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    pdftoppm = shutil.which("pdftoppm")
    report["tools"] = {
        "soffice": {"path": soffice, "version": _tool_version(soffice)},
        "pdftoppm": {"path": pdftoppm, "version": _tool_version(pdftoppm, "-v")},
    }
    _write_json(report_path, report)

    with _temporary_directory("pts-render-") as temp:
        if soffice:
            convert_dir = os.path.join(temp, "pdf")
            profile = os.path.join(temp, "lo-profile")
            os.makedirs(convert_dir, exist_ok=True)
            command = [soffice, "--headless", "--nologo", "--nodefault", "--norestore",
                       "-env:UserInstallation=" + pathlib.Path(profile).as_uri(),
                       "--convert-to", "pdf", "--outdir", convert_dir, deck]
            code, stdout, stderr = run(command, timeout=args.timeout)
            generated = os.path.join(convert_dir, base + ".pdf")
            if code == 0 and _valid_file(generated, b"%PDF"):
                os.replace(generated, pdf_path)
                report.update({"pdf_status": "ok", "pdf": pdf_path,
                               "pdf_sha256": _sha256(pdf_path), "pdf_bytes": os.path.getsize(pdf_path)})
            else:
                report.update({"pdf_status": "failed",
                               "pdf_error": (stderr or stdout or "renderer returned no valid PDF").strip()[:1000],
                               "renderer_exit_code": code})
        else:
            report.update({"pdf_status": "skipped", "pdf_error": "soffice/libreoffice not found"})
        _write_json(report_path, report)

        if report.get("pdf"):
            report["pdf_info"] = _pdf_info(pdf_path)
            report["font_check"] = _pdf_fonts(pdf_path)
            if report["font_check"].get("not_embedded"):
                report["warnings"].append("PDF fonts not embedded: " + ", ".join(report["font_check"]["not_embedded"]))

        if pdftoppm and report.get("pdf"):
            raster_dir = os.path.join(temp, "png")
            os.makedirs(raster_dir, exist_ok=True)
            prefix = os.path.join(raster_dir, "page")
            code, stdout, stderr = run([pdftoppm, "-png", "-r", "120", pdf_path, prefix],
                                       timeout=args.timeout)
            generated_pages = []
            if code == 0:
                generated_pages = [os.path.join(raster_dir, name) for name in os.listdir(raster_dir)
                                   if re.fullmatch(r"page-\d+\.png", name) and
                                   _valid_file(os.path.join(raster_dir, name), b"\x89PNG\r\n\x1a\n")]
                generated_pages.sort(key=lambda p: int(re.search(r"(\d+)\.png$", p).group(1)))
            if code == 0 and generated_pages:
                for index, source in enumerate(generated_pages, 1):
                    target = os.path.join(out_dir, "page_%02d.png" % index)
                    os.replace(source, target)
                    report["pages"].append({"path": target, "bytes": os.path.getsize(target),
                                            "sha256": _sha256(target)})
                report["png_status"] = "ok"
            else:
                report.update({"png_status": "failed",
                               "png_error": (stderr or stdout or "rasterizer returned no valid PNG pages").strip()[:1000],
                               "rasterizer_exit_code": code})
        else:
            report["png_status"] = "skipped"
            report["png_error"] = "pdftoppm not found" if not pdftoppm else "no current PDF to rasterize"

    expected_pages = report.get("pdf_info", {}).get("pages")
    if expected_pages is not None and report["pages"] and expected_pages != len(report["pages"]):
        report["warnings"].append("PDF has %s pages but %d PNG previews were generated" %
                                  (expected_pages, len(report["pages"])))
    if report.get("pdf_status") == "ok" and report.get("png_status") == "ok" and not report["warnings"]:
        report["status"] = "complete"
    else:
        report["status"] = "partial"
    report["report"] = os.path.abspath(report_path)
    _write_json(report_path, report)
    print(json.dumps(report, ensure_ascii=True))
    if args.require_render and report["status"] != "complete":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
