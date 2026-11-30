#!/usr/bin/env python3
"""Build an editable PPTX while preserving evidence and any supplied master.

The python-pptx backend is mandatory when --template or --starting-deck is
supplied: silently replacing an organizer's master with a generic deck is not a
valid fallback.  The stdlib backend is only for standalone synthetic/simple
 decks and includes native speaker notes.
"""

import argparse
import copy
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile


class BuildError(Exception):
    def __init__(self, message, code="build_error"):
        super().__init__(message)
        self.code = code


def load_outline(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            value = json.load(f)
    except Exception as exc:
        raise BuildError("cannot read outline %s: %s" % (path, exc), "outline_unreadable")
    if not isinstance(value, dict):
        raise BuildError("outline root must be an object", "outline_invalid")
    return value


def _write_json(path, value):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _normal(text):
    return re.sub(r"[^\w]+", "", str(text or ""), flags=re.UNICODE).casefold()


def _duplicative_note(note, slide):
    note_n = _normal(note)
    if not note_n:
        return False
    units = [slide.get("claim", "")] + list(slide.get("bullets", []))
    page_n = _normal(" ".join(str(x) for x in units))
    if note_n == page_n or (len(note_n) >= 12 and note_n in page_n):
        return True
    covered = sum(1 for unit in units if len(_normal(unit)) >= 12 and _normal(unit) in note_n)
    if covered >= max(1, len(units) - 1) and len(units) > 1:
        return True
    return any(len(_normal(unit)) >= 12 and
               difflib.SequenceMatcher(None, note_n, _normal(unit)).ratio() >= 0.92
               for unit in units)


def _anchor(evidence):
    ref = str(evidence.get("ref", "")).strip()
    page = evidence.get("page")
    if ref and page:
        return "%s (paper p. %s)" % (ref, page)
    return ref


def evidence_anchor(slide):
    anchors = [_anchor(e) for e in slide.get("evidence", []) if _anchor(e)]
    return "Evidence: " + "; ".join(anchors) if anchors else ""


def _compose_note(slide):
    parts = []
    transition = str(slide.get("transition", "")).strip()
    note = str(slide.get("speaker_note", "")).strip()
    emphasis = str(slide.get("emphasis", "")).strip()
    if transition:
        parts.append("Transition: " + transition)
    if note and not _duplicative_note(note, slide):
        parts.append("Speaker prompt: " + note)
    if emphasis:
        parts.append("Emphasis: " + emphasis)
    else:
        parts.append("Emphasis: explain how the cited evidence supports the claim; do not read the bullets verbatim.")
    backups = slide.get("backup_evidence") or []
    if not backups:
        for item in slide.get("evidence", []):
            detail = str(item.get("quote") or item.get("caption") or "").strip()
            if detail:
                backups.append("%s: %s" % (_anchor(item), detail))
    for item in list(backups)[:2]:
        text = str(item).strip()
        if text and _normal(text) not in _normal(" ".join(parts)):
            parts.append("Backup: " + text)
    if not parts:
        parts.append("Emphasis: discuss the cited evidence and its limits; do not read the slide verbatim.")
    return "\n".join(parts)


_NUMBER = re.compile(r"(?<![\w.])[+-]?(?:\d+(?:,\d{3})+|\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?")
_UNIT = re.compile(r"[ \t]*(?:%|[A-Za-zµμΩ°][A-Za-zµμΩ°0-9_^+−⁻⁺¹²³⁰⁴⁵⁶⁷⁸⁹-]*(?:\s*[·/]\s*[A-Za-zµμΩ°0-9_^+−⁻⁺¹²³⁰⁴⁵⁶⁷⁸⁹-]+)*)")
_UNIT_STOPWORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "is", "of", "on",
                   "or", "than", "the", "then", "to", "under", "use", "used", "using", "was", "were", "with"}


def _single_space(text):
    return re.sub(r"\s+", " ", str(text)).strip()


def _fidelity_audit(slide):
    visible = "\n".join([str(slide.get("claim", ""))] + [str(x) for x in slide.get("bullets", [])])
    tokens = []
    measurements = []
    for match in _NUMBER.finditer(visible):
        token = match.group(0)
        if token not in tokens:
            tokens.append(token)
        unit_match = _UNIT.match(visible[match.end():])
        if unit_match:
            unit = unit_match.group(0).strip()
            if unit and unit.casefold() not in _UNIT_STOPWORDS:
                measurement = _single_space(token + unit_match.group(0))
                if measurement not in measurements:
                    measurements.append(measurement)
    source = "\n".join(str(e.get("quote") or e.get("caption") or "")
                       for e in slide.get("evidence", []))
    source_spaced = _single_space(source)
    return {
        "numeric_tokens": tokens,
        "measurement_tokens": measurements,
        "unanchored_numeric_tokens": [t for t in tokens if t not in source] if tokens else [],
        "unanchored_measurement_tokens": [t for t in measurements if t not in source_spaced],
        "source_excerpt_present": bool(source.strip()),
    }


def prepare_outline(outline, max_slides=None):
    """Validate without rewriting scientific strings; return an internal copy."""
    if not isinstance(outline, dict) or not isinstance(outline.get("slides"), list):
        raise BuildError("outline.slides must be a non-empty array", "outline_invalid")
    if not outline.get("case_id") or not isinstance(outline.get("paper_title"), str):
        raise BuildError("outline case_id and paper_title are required", "outline_invalid")
    slides = outline["slides"]
    if not slides:
        raise BuildError("outline has no slides", "outline_invalid")
    cap = max_slides if max_slides is not None else outline.get("max_slides")
    if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or cap < 1):
        raise BuildError("max_slides must be a positive integer", "slide_count_invalid")
    if cap is not None and len(slides) > cap:
        raise BuildError(
            "outline has %d slides but cap is %d; revise the narrative instead of silently truncating it"
            % (len(slides), cap), "slide_count_exceeded")

    prepared = copy.deepcopy(outline)
    warnings = []
    seen = set()
    for pos, slide in enumerate(prepared["slides"], 1):
        if not isinstance(slide, dict):
            raise BuildError("slide %d must be an object" % pos, "outline_invalid")
        index = slide.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 1 or index in seen:
            raise BuildError("slide indices must be unique positive integers (position %d)" % pos,
                             "slide_index_invalid")
        seen.add(index)
        if not str(slide.get("claim", "")).strip():
            raise BuildError("slide %s has no claim/title" % index, "claim_missing")
        bullets = slide.get("bullets")
        if not isinstance(bullets, list) or not all(isinstance(x, str) for x in bullets):
            raise BuildError("slide %s bullets must be an array of strings" % index, "bullets_invalid")
        if len(bullets) > 6:
            raise BuildError("slide %s has %d bullets; hard maximum is 6" % (index, len(bullets)),
                             "density_exceeded")
        evidence = slide.get("evidence", [])
        if not isinstance(evidence, list):
            raise BuildError("slide %s evidence must be an array" % index, "evidence_invalid")
        for item in evidence:
            if (not isinstance(item, dict) or not str(item.get("ref", "")).strip()
                    or item.get("kind") not in ("figure", "table", "equation", "section", "data")
                    or not isinstance(item.get("page"), int) or isinstance(item.get("page"), bool)
                    or item.get("page") < 1):
                raise BuildError("slide %s has an invalid evidence locator; ref/kind/page are required" % index,
                                 "evidence_invalid")
            if item.get("data_or_illustration") not in (None, "experimental", "computed", "schematic"):
                raise BuildError("slide %s has invalid data_or_illustration" % index, "evidence_invalid")
        if not evidence and slide.get("layout") not in ("title", "section"):
            warnings.append("slide %s: missing per-slide evidence anchor" % index)
        note = str(slide.get("speaker_note", "")).strip()
        if not note:
            warnings.append("slide %s: speaker note absent; generated only from transition/emphasis/evidence fields" % index)
        elif _duplicative_note(note, slide):
            warnings.append("slide %s: duplicative speaker note omitted from notes; transition/backup evidence retained" % index)
        if slide.get("layout") not in ("title", "section"):
            if not str(slide.get("transition", "")).strip():
                warnings.append("slide %s: content-slide transition is missing" % index)
            if not slide.get("backup_evidence") and not any(
                    str(e.get("quote") or e.get("caption") or "").strip() for e in evidence):
                warnings.append("slide %s: notes have no structured backup evidence quote/caption" % index)
        fidelity = _fidelity_audit(slide)
        slide["_fidelity"] = fidelity
        if fidelity["unanchored_numeric_tokens"]:
            warnings.append("slide %s: numeric token(s) not found verbatim in evidence quote/caption: %s"
                            % (index, ", ".join(fidelity["unanchored_numeric_tokens"])))
        if fidelity["unanchored_measurement_tokens"]:
            warnings.append("slide %s: number+unit measurement(s) not found verbatim in evidence quote/caption: %s"
                            % (index, ", ".join(fidelity["unanchored_measurement_tokens"])))
        if fidelity["measurement_tokens"] and evidence and all(
                e.get("data_or_illustration") == "schematic" for e in evidence):
            warnings.append("slide %s: measured/numeric claim is anchored only to schematic evidence" % index)
        image_ref = slide.get("image_ref")
        if slide.get("image"):
            figure_refs = [e["ref"] for e in evidence if e.get("kind") == "figure"]
            if not image_ref and len(figure_refs) == 1:
                image_ref = figure_refs[0]
                slide["image_ref"] = image_ref
            if not image_ref or image_ref not in figure_refs:
                raise BuildError("slide %s image_ref must identify one figure evidence ref" % index,
                                 "figure_identity_unresolved")
        slide["_composed_note"] = _compose_note(slide)
    return prepared, warnings


def derive_evidence_map(outline):
    slides = []
    for slide in outline.get("slides", []):
        item = {
            "index": slide.get("index"),
            "claim": slide.get("claim", ""),
            "evidence": copy.deepcopy(slide.get("evidence", [])),
            "speaker_note": slide.get("_composed_note", slide.get("speaker_note", "")),
            "transition": slide.get("transition", ""),
            "fidelity": copy.deepcopy(slide.get("_fidelity", _fidelity_audit(slide))),
        }
        if slide.get("target_slide") is not None:
            item["target_slide"] = slide["target_slide"]
        if slide.get("image_ref"):
            item["image_ref"] = slide["image_ref"]
        slides.append(item)
    return {"case_id": outline.get("case_id"), "paper_title": outline.get("paper_title"), "slides": slides}


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _part_hashes(path, prefix):
    result = {}
    with zipfile.ZipFile(path) as zf:
        for name in sorted(zf.namelist()):
            if name.startswith(prefix) and not name.endswith("/"):
                result[name] = hashlib.sha256(zf.read(name)).hexdigest()
    return result


def _parts_preserved(source_path, out_path, prefix):
    source = _part_hashes(source_path, prefix)
    output = _part_hashes(out_path, prefix)
    return {
        "preserved": all(output.get(name) == digest for name, digest in source.items()),
        "added_parts": sorted(set(output) - set(source)),
        "missing_or_changed_parts": sorted(name for name, digest in source.items()
                                             if output.get(name) != digest),
    }


def _typefaces(path):
    faces = set()
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.startswith("ppt/") and name.endswith(".xml"):
                text = zf.read(name).decode("utf-8", errors="replace")
                faces.update(x for x in re.findall(r'typeface="([^"]*)"', text) if x)
    return faces


def _font_availability(faces):
    executable = shutil.which("fc-list")
    concrete = sorted(f for f in faces if not f.startswith("+"))
    if not executable:
        return {"status": "skipped", "reason": "fc-list not found", "fonts": concrete}
    try:
        proc = subprocess.run([executable, "--format=%{family}\n"], capture_output=True,
                              text=True, timeout=20, check=False)
        if proc.returncode != 0:
            return {"status": "skipped", "reason": proc.stderr.strip()[:300], "fonts": concrete}
        installed = set()
        for line in proc.stdout.splitlines():
            installed.update(x.strip().casefold() for x in line.split(",") if x.strip())
        missing = [face for face in concrete if face.casefold() not in installed]
        return {"status": "ok" if not missing else "missing", "missing": missing, "fonts": concrete}
    except Exception as exc:
        return {"status": "skipped", "reason": str(exc)[:300], "fonts": concrete}


def build_with_python_pptx(outline, source_path, out_path, max_slides, warnings,
                           base_dir=None, starting_deck=False):
    from pptx import Presentation
    from pptx.enum.shapes import PP_PLACEHOLDER
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt

    prs = Presentation(source_path) if source_path else Presentation()
    original_count = len(prs.slides)
    original_size = (prs.slide_width, prs.slide_height)
    cap = max_slides if max_slides is not None else outline.get("max_slides")

    def score_layout(layout, page_type):
        name = (layout.name or "").casefold().replace("_", " ")
        types = [ph.placeholder_format.type for ph in layout.placeholders]
        has_title = any(t in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE) for t in types)
        has_body = any(t in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT) for t in types)
        has_picture = PP_PLACEHOLDER.PICTURE in types
        keywords = {
            "title": ["title slide", "title"],
            "section": ["section header", "section"],
            "bullets_figure": ["picture with caption", "content with caption", "two content", "picture"],
            "figure": ["picture with caption", "picture", "content with caption"],
            "table": ["table", "title and content", "content"],
            "bullets": ["title and content", "title + content", "content"],
        }
        score = 0
        for rank, word in enumerate(keywords.get(page_type, keywords["bullets"])):
            if word in name:
                score = max(score, 100 - rank * 5)
        if has_title:
            score += 20
        if has_body and page_type not in ("title", "section"):
            score += 15
        if has_picture and page_type in ("figure", "bullets_figure"):
            score += 25
        if page_type == "title" and PP_PLACEHOLDER.CENTER_TITLE in types:
            score += 30
        return score

    def choose_layout(page_type):
        candidates = list(prs.slide_layouts)
        if not candidates:
            raise BuildError("supplied master has no slide layouts", "layout_missing")
        return max(candidates, key=lambda item: score_layout(item, page_type))

    def title_shape(slide):
        if slide.shapes.title is not None:
            return slide.shapes.title
        box = slide.shapes.add_textbox(Inches(0.5), Inches(0.25),
                                       prs.slide_width - Inches(1.0), Inches(0.85))
        box.name = "PTS Title"
        for run in box.text_frame.paragraphs[0].runs:
            run.font.size = Pt(28)
        return box

    def body_shape(slide):
        for ph in slide.placeholders:
            if ph == slide.shapes.title:
                continue
            try:
                pht = ph.placeholder_format.type
                if pht in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT):
                    return ph
            except ValueError:
                continue
        for shape in slide.shapes:
            if shape.name == "PTS Body":
                return shape
        box = slide.shapes.add_textbox(Inches(0.55), Inches(1.35),
                                       prs.slide_width - Inches(1.1), prs.slide_height - Inches(2.2))
        box.name = "PTS Body"
        for paragraph in box.text_frame.paragraphs:
            for run in paragraph.runs:
                run.font.size = Pt(18)
        return box

    def set_text(shape, lines, is_title=False):
        tf = shape.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
        for i, line in enumerate(lines):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.text = line
            if not is_title:
                p.level = 0
        if shape.name.startswith("PTS "):
            size = 28 if is_title else 18
            for p in tf.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(size)

    def set_box(shape, left, top, width, height):
        # Placeholder geometry may be inherited. Setting only width/height can
        # materialize a new xfrm whose other extents default to zero.
        shape.left = int(left)
        shape.top = int(top)
        shape.width = int(width)
        shape.height = int(height)

    def remove_generated(slide):
        for shape in list(slide.shapes):
            if shape.name.startswith("PTS Evidence") or shape.name.startswith("PTS Figure"):
                shape._element.getparent().remove(shape._element)

    def add_textbox(slide, name, left, top, width, height, text, size=12):
        shape = slide.shapes.add_textbox(int(left), int(top), int(width), int(height))
        shape.name = name
        tf = shape.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
        tf.margin_left = tf.margin_right = Inches(0.04)
        tf.margin_top = tf.margin_bottom = Inches(0.02)
        p = tf.paragraphs[0]
        p.text = text
        for run in p.runs:
            run.font.size = Pt(size)
        return shape

    def add_picture_contain(slide, path, box, image_ref):
        left, top, width, height = box
        pic = slide.shapes.add_picture(path, int(left), int(top))
        if not pic.width or not pic.height:
            raise BuildError("image has no usable dimensions: %s" % path, "image_invalid")
        ratio = float(pic.width) / float(pic.height)
        box_ratio = float(width) / float(height)
        if ratio >= box_ratio:
            pic.width = int(width)
            pic.height = int(width / ratio)
        else:
            pic.height = int(height)
            pic.width = int(height * ratio)
        pic.left = int(left + (width - pic.width) / 2)
        pic.top = int(top + (height - pic.height) / 2)
        pic.name = "PTS Figure " + str(image_ref)
        return pic

    changed = []
    for slide_spec in outline["slides"]:
        target = slide_spec.get("target_slide")
        if target is not None:
            if not starting_deck:
                raise BuildError("target_slide requires --starting-deck", "starting_deck_required")
            if not isinstance(target, int) or isinstance(target, bool) or not 1 <= target <= original_count:
                raise BuildError("slide %s target_slide is outside the starting deck" % slide_spec["index"],
                                 "target_slide_invalid")
            slide = prs.slides[target - 1]
            remove_generated(slide)
            action = "adapted"
        else:
            slide = prs.slides.add_slide(choose_layout(slide_spec.get("layout", "bullets")))
            action = "appended"
        title = title_shape(slide)
        set_text(title, [slide_spec["claim"]], is_title=True)
        body = body_shape(slide)
        set_text(body, slide_spec.get("bullets", []))

        evidence_top = prs.slide_height - Inches(0.72)
        evidence_height = Inches(0.46)
        for shape in (body,):
            left, top, width, height = shape.left, shape.top, shape.width, shape.height
            if top + height > evidence_top:
                set_box(shape, left, top, width, max(Inches(0.4), evidence_top - top - Inches(0.06)))

        image = slide_spec.get("image")
        if image:
            image_path = image if os.path.isabs(image) else os.path.join(base_dir or os.getcwd(), image)
            if not os.path.isfile(image_path):
                warnings.append("slide %s: image missing, not inserted: %s" % (slide_spec["index"], image_path))
            else:
                caption = next((e for e in slide_spec["evidence"]
                                if e.get("ref") == slide_spec.get("image_ref")), {})
                caption_text = str(caption.get("caption") or caption.get("ref") or "").strip()
                caption_height = Inches(0.48) if caption_text else 0
                if body.text.strip():
                    body_left, body_top, body_width, body_height = body.left, body.top, body.width, body.height
                    image_left = body_left + int(body_width * 0.52)
                    image_width = body_left + body_width - image_left
                    set_box(body, body_left, body_top, int(body_width * 0.46), body_height)
                else:
                    image_left = body.left
                    image_width = body.width
                image_top = body.top
                image_height = max(Inches(0.4), body.height - caption_height)
                try:
                    add_picture_contain(slide, image_path,
                                        (image_left, image_top, image_width, image_height),
                                        slide_spec.get("image_ref"))
                    if caption_text:
                        add_textbox(slide, "PTS Figure Caption " + str(slide_spec.get("image_ref")),
                                    image_left, image_top + image_height, image_width,
                                    caption_height, caption_text, 12)
                except Exception as exc:
                    warnings.append("slide %s: image insert failed: %s" % (slide_spec["index"], exc))
        anchor = evidence_anchor(slide_spec)
        if anchor:
            add_textbox(slide, "PTS Evidence " + str(slide_spec["index"]),
                        Inches(0.5), evidence_top, prs.slide_width - Inches(1.0),
                        evidence_height, anchor, 12)
        # Accessing notes_slide creates the part; has_notes_slide is False before this.
        slide.notes_slide.notes_text_frame.text = slide_spec["_composed_note"]
        changed.append((slide_spec, slide, action))

    if cap is not None and len(prs.slides) > cap:
        raise BuildError("starting deck plus appended slides exceeds max_slides=%d" % cap,
                         "slide_count_exceeded")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    prs.save(out_path)

    # Heuristic density audit: it flags risk, never claims renderer-level overflow proof.
    density = []
    for spec, slide, action in changed:
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False) or not shape.text.strip():
                continue
            is_title = shape == slide.shapes.title
            sizes = [run.font.size.pt for p in shape.text_frame.paragraphs for run in p.runs
                     if run.font.size is not None]
            font_size = min(sizes) if sizes else (28.0 if is_title else 18.0)
            minimum = 18.0 if is_title else 12.0
            if font_size < minimum:
                warnings.append("slide %s: explicit font below minimum in %s" % (spec["index"], shape.name))
            width_pt = shape.width / 12700.0
            height_pt = shape.height / 12700.0
            estimated_lines = 0
            for paragraph in shape.text_frame.paragraphs:
                weighted = sum(1.0 if ord(ch) > 255 else 0.55 for ch in paragraph.text)
                estimated_lines += max(1, int((weighted * font_size) / max(width_pt - 12, 1)) + 1)
            needed = estimated_lines * font_size * 1.18 + 8
            density.append({"slide": spec["index"], "shape": shape.name,
                            "estimated_lines": estimated_lines,
                            "estimated_height_pt": round(needed, 1),
                            "available_height_pt": round(height_pt, 1)})
            if needed > height_pt * 1.08:
                warnings.append("slide %s: possible text overflow in %s (heuristic; inspect render)"
                                % (spec["index"], shape.name))
            if shape.left < 0 or shape.top < 0 or shape.left + shape.width > prs.slide_width or shape.top + shape.height > prs.slide_height:
                warnings.append("slide %s: shape outside slide bounds: %s" % (spec["index"], shape.name))

    metadata = {
        "source_slide_count": original_count,
        "output_slide_count": len(prs.slides),
        "changed_slides": [{"index": s["index"], "action": a,
                            **({"target_slide": s["target_slide"]} if s.get("target_slide") is not None else {})}
                           for s, _, a in changed],
        "density_status": "heuristic_requires_render_inspection",
        "density": density,
    }
    if source_path:
        output_faces = _typefaces(out_path)
        source_faces = _typefaces(source_path)
        new_faces = sorted(output_faces - source_faces)
        theme_check = _parts_preserved(source_path, out_path, "ppt/theme/")
        master_check = _parts_preserved(source_path, out_path, "ppt/slideMasters/")
        layout_check = _parts_preserved(source_path, out_path, "ppt/slideLayouts/")
        metadata["template_checks"] = {
            "mode": "starting_deck" if starting_deck else "template",
            "source": source_path,
            "slide_size_preserved": original_size == (prs.slide_width, prs.slide_height),
            "theme_parts_preserved": theme_check["preserved"],
            "master_parts_preserved": master_check["preserved"],
            "layout_parts_preserved": layout_check["preserved"],
            "added_theme_parts": theme_check["added_parts"],
            "added_master_parts": master_check["added_parts"],
            "added_layout_parts": layout_check["added_parts"],
            "changed_template_parts": (theme_check["missing_or_changed_parts"]
                                       + master_check["missing_or_changed_parts"]
                                       + layout_check["missing_or_changed_parts"]),
            "new_explicit_typefaces": new_faces,
        }
        metadata["font_check"] = _font_availability(output_faces)
        for key in ("slide_size_preserved", "theme_parts_preserved", "master_parts_preserved", "layout_parts_preserved"):
            if not metadata["template_checks"][key]:
                warnings.append("template check failed: " + key)
        if new_faces:
            warnings.append("new explicit typefaces introduced: " + ", ".join(new_faces))
        if metadata["font_check"].get("missing"):
            warnings.append("fonts not found by fc-list: " + ", ".join(metadata["font_check"]["missing"]))
    return "python-pptx", metadata


def _esc(value):
    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_minimal_pptx(outline, out_path, max_slides, warnings):
    """Standalone stdlib PPTX with unique relationships and native notes.

    This intentionally never accepts a template: it cannot preserve one.
    Images are not silently substituted; their omission is reported.
    """
    slides = outline["slides"]
    cap = max_slides if max_slides is not None else outline.get("max_slides")
    if cap is not None and len(slides) > cap:
        raise BuildError("slide cap exceeded", "slide_count_exceeded")
    for slide in slides:
        if slide.get("image"):
            warnings.append("slide %s: stdlib backend cannot insert image; file omitted: %s"
                            % (slide["index"], slide["image"]))

    overrides = [
        ("/ppt/presentation.xml", "officedocument.presentationml.presentation.main+xml"),
        ("/ppt/slideMasters/slideMaster1.xml", "officedocument.presentationml.slideMaster+xml"),
        ("/ppt/slideLayouts/slideLayout1.xml", "officedocument.presentationml.slideLayout+xml"),
        ("/ppt/notesMasters/notesMaster1.xml", "officedocument.presentationml.notesMaster+xml"),
        ("/ppt/theme/theme1.xml", "officedocument.theme+xml"),
    ]
    for i in range(len(slides)):
        overrides.append(("/ppt/slides/slide%d.xml" % (i + 1), "officedocument.presentationml.slide+xml"))
        overrides.append(("/ppt/notesSlides/notesSlide%d.xml" % (i + 1), "officedocument.presentationml.notesSlide+xml"))
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     + "".join('<Override PartName="%s" ContentType="application/vnd.openxmlformats-%s"/>' % x
                               for x in overrides)
                     + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                       '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
                       '</Types>')
    root_rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
                 '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                 '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
                 '</Relationships>')
    slide_refs = "".join('<p:sldId id="%d" r:id="rId%d"/>' % (256 + i, i + 3)
                         for i in range(len(slides)))
    pres = ('<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" saveSubsetFonts="1">'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            '<p:notesMasterIdLst><p:notesMasterId id="2147483649" r:id="rId2"/></p:notesMasterIdLst>'
            '<p:sldIdLst>' + slide_refs + '</p:sldIdLst>'
            '<p:sldSz cx="12192000" cy="6858000" type="screen16x9"/><p:notesSz cx="6858000" cy="9144000"/>'
            '</p:presentation>')
    pres_rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
                 '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="notesMasters/notesMaster1.xml"/>'
                 + "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide%d.xml"/>'
                           % (i + 3, i + 1) for i in range(len(slides))) + '</Relationships>')

    group = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
             '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>')
    clr_map = '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
    master = ('<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
              'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree>'
              + group + '</p:spTree></p:cSld>' + clr_map +
              '<p:sldLayoutIdLst><p:sldLayoutId id="2147483650" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>')
    master_rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/></Relationships>')
    empty_shape = ('<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                   '<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>')
    layout = ('<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
              'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="titleAndContent" preserve="1">'
              '<p:cSld name="Title and Content"><p:spTree>' + group + empty_shape +
              '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')
    layout_rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>')
    notes_master = ('<p:notesMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree>'
                    + group + '</p:spTree></p:cSld>' + clr_map +
                    '<p:notesStyle><a:lvl1pPr><a:defRPr sz="1200"/></a:lvl1pPr></p:notesStyle></p:notesMaster>')
    notes_master_rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/></Relationships>')
    theme = ('<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office"><a:themeElements>'
             '<a:clrScheme name="Office"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
             '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="1F497D"/></a:dk2>'
             '<a:lt2><a:srgbClr val="EEECE1"/></a:lt2><a:accent1><a:srgbClr val="4F81BD"/></a:accent1>'
             '<a:accent2><a:srgbClr val="C0504D"/></a:accent2><a:accent3><a:srgbClr val="9BBB59"/></a:accent3>'
             '<a:accent4><a:srgbClr val="8064A2"/></a:accent4><a:accent5><a:srgbClr val="4BACC6"/></a:accent5>'
             '<a:accent6><a:srgbClr val="F79646"/></a:accent6><a:hlink><a:srgbClr val="0000FF"/></a:hlink>'
             '<a:folHlink><a:srgbClr val="800080"/></a:folHlink></a:clrScheme>'
             '<a:fontScheme name="Office"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
             '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme>'
             '<a:fmtScheme name="Office"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
             '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln></a:lnStyleLst>'
             '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
             '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
             '</a:fmtScheme></a:themeElements></a:theme>')

    def text_shape(shape_id, name, ph, box, paragraphs, size, bold=False):
        x, y, cx, cy = box
        para_xml = []
        for text in paragraphs:
            para_xml.append('<a:p><a:r><a:rPr lang="en-US" sz="%d"%s/><a:t>%s</a:t></a:r></a:p>'
                            % (size, ' b="1"' if bold else "", _esc(text)))
        if not para_xml:
            para_xml = ['<a:p/>']
        ph_xml = ('<p:ph type="title"/>' if ph == "title" else
                  ('<p:ph type="body" idx="1"/>' if ph == "notes" else
                   ('<p:ph idx="1"/>' if ph == "body" else "")))
        return ('<p:sp><p:nvSpPr><p:cNvPr id="%d" name="%s"/><p:cNvSpPr/><p:nvPr>%s</p:nvPr></p:nvSpPr>'
                '<p:spPr><a:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></a:xfrm>'
                '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
                '<p:txBody><a:bodyPr wrap="square"/><a:lstStyle/>%s</p:txBody></p:sp>'
                % (shape_id, _esc(name), ph_xml, x, y, cx, cy, "".join(para_xml)))

    def slide_xml(slide):
        anchor = evidence_anchor(slide)
        shapes = [text_shape(2, "Title", "title", (457200, 274638, 11277600, 914400), [slide["claim"]], 2400, True),
                  text_shape(3, "Content", "body", (457200, 1371600, 11277600, 4318000), slide["bullets"], 1800)]
        if anchor:
            shapes.append(text_shape(4, "PTS Evidence", "", (457200, 5943600, 11277600, 457200), [anchor], 1200))
        return ('<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree>'
                + group + "".join(shapes) + '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')

    def notes_xml(slide):
        note_shape = text_shape(2, "Notes", "notes", (457200, 914400, 5943600, 7315200),
                                slide["_composed_note"].splitlines(), 1200)
        return ('<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree>'
                + group + note_shape + '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>')

    core = ('<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>%s</dc:title>'
            '<cp:lastModifiedBy>paper-to-slides</cp:lastModifiedBy></cp:coreProperties>' % _esc(outline["paper_title"]))
    app = ('<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
           '<Application>paper-to-slides</Application><Slides>%d</Slides></Properties>' % len(slides))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in {
            "[Content_Types].xml": content_types, "_rels/.rels": root_rels,
            "ppt/presentation.xml": pres, "ppt/_rels/presentation.xml.rels": pres_rels,
            "ppt/slideMasters/slideMaster1.xml": master,
            "ppt/slideMasters/_rels/slideMaster1.xml.rels": master_rels,
            "ppt/slideLayouts/slideLayout1.xml": layout,
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels": layout_rels,
            "ppt/notesMasters/notesMaster1.xml": notes_master,
            "ppt/notesMasters/_rels/notesMaster1.xml.rels": notes_master_rels,
            "ppt/theme/theme1.xml": theme, "docProps/core.xml": core, "docProps/app.xml": app,
        }.items():
            zf.writestr(name, data)
        for i, slide in enumerate(slides, 1):
            zf.writestr("ppt/slides/slide%d.xml" % i, slide_xml(slide))
            zf.writestr("ppt/slides/_rels/slide%d.xml.rels" % i,
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
                        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide%d.xml"/></Relationships>' % i)
            zf.writestr("ppt/notesSlides/notesSlide%d.xml" % i, notes_xml(slide))
            zf.writestr("ppt/notesSlides/_rels/notesSlide%d.xml.rels" % i,
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
                        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide%d.xml"/></Relationships>' % i)
    return "stdlib-pptx", {"source_slide_count": 0, "output_slide_count": len(slides),
                           "density_status": "not_checked_by_stdlib_backend",
                           "template_checks": {"mode": "none", "status": "not_applicable"}}


def build_prepared_deck(outline, out_path, template_path=None, starting_deck_path=None,
                        max_slides=None, warnings=None, base_dir=None):
    warnings = warnings if warnings is not None else []
    if template_path and starting_deck_path:
        raise BuildError("use only one of --template and --starting-deck", "source_conflict")
    source_path = starting_deck_path or template_path
    if source_path:
        if not os.path.isfile(source_path) or not zipfile.is_zipfile(source_path):
            raise BuildError("supplied template/starting deck is absent or not a valid PPTX/POTX zip: %s" % source_path,
                             "template_unreadable")
    try:
        return build_with_python_pptx(outline, source_path, out_path, max_slides, warnings,
                                      base_dir=base_dir, starting_deck=bool(starting_deck_path))
    except ImportError as exc:
        if source_path:
            raise BuildError("python-pptx is required to preserve the supplied master/starting deck; no generic fallback was written: %s" % exc,
                             "template_backend_unavailable")
        warnings.append("python-pptx unavailable; standalone stdlib backend used: %s" % exc)
        return build_minimal_pptx(outline, out_path, max_slides, warnings)
    except BuildError:
        raise
    except Exception as exc:
        if source_path:
            raise BuildError("failed to edit supplied master/starting deck; no generic fallback was written: %s" % exc,
                             "template_build_failed")
        raise BuildError("python-pptx build failed: %s" % exc, "build_failed")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--outline", required=True)
    parser.add_argument("--template", default=None, help="Master/layout PPTX or POTX; never replaced by fallback")
    parser.add_argument("--starting-deck", default=None, help="Existing PPTX to adapt; target_slide edits in place")
    parser.add_argument("--out", required=True)
    parser.add_argument("--max-slides", type=int, default=None)
    parser.add_argument("--evidence-map", default=None)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    out_dir = os.path.dirname(os.path.abspath(args.out))
    evidence_path = args.evidence_map or os.path.join(out_dir, "evidence_map.json")
    report_path = args.report or os.path.join(out_dir, "build_report.json")
    report = {"case_id": None, "status": "failed", "out": args.out,
              "evidence_map": evidence_path, "warnings": []}
    try:
        outline = load_outline(args.outline)
        prepared, warnings = prepare_outline(outline, args.max_slides)
        report.update({"case_id": prepared.get("case_id"), "warnings": warnings})
        _write_json(evidence_path, derive_evidence_map(prepared))  # cheap partial artifact, saved first
        _write_json(report_path, report)
        backend, metadata = build_prepared_deck(
            prepared, args.out, template_path=args.template,
            starting_deck_path=args.starting_deck, max_slides=args.max_slides,
            warnings=warnings, base_dir=os.path.dirname(os.path.abspath(args.outline)))
        report.update({"status": "partial" if warnings else "built", "backend": backend,
                       "slides": len(prepared["slides"]), "sha256": _sha256(args.out),
                       **metadata})
        _write_json(report_path, report)
        print(json.dumps(report, ensure_ascii=True))
        return 0
    except BuildError as exc:
        report.update({"status": "failed", "error": str(exc), "error_code": exc.code})
        _write_json(report_path, report)
        print(json.dumps(report, ensure_ascii=True), file=sys.stderr)
        return 2
    except Exception as exc:
        report.update({"status": "failed", "error": str(exc), "error_code": "internal_error"})
        _write_json(report_path, report)
        print(json.dumps(report, ensure_ascii=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
