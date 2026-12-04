"""PANTONE colours named in the artwork (a legend, an ink list, a swatch label) checked
against the inks the file really prints with.

Designers often write "PANTONE 2746 C" beside a swatch but build the colour in CMYK, so
the file has no PANTONE plate while the customer expects one. This finds those call-outs,
says which are not a spot ink in the file, and reports what the swatch next to each one
is built in and how much of the artwork uses that colour.

Words come from the PDF's live text, or from OCR (MuPDF's built-in Tesseract with the
English model in artwork_dims/tessdata) when the text is outlined.
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path

import pymupdf

from .classify import Classified
from .colors import describe_colour, is_white, spot_names
from .geometry import PageGeometry, PathRec, Rect

TESSDATA = Path(__file__).with_name("tessdata")
OCR_DPI = 150
OCR_MAX_LONG_SIDE_PX = 4000

ANCHOR = re.compile(r"\b(?:P\s?A\s?N\s?T\s?[O0]\s?N\s?E|PMS)(?:®|\(R\))?", re.I)
SUFFIX = r"(?:C|U|M|CP|UP|CV|CVC|TCX|TPX|XGC)"
NAMED = (r"(?:(?:Cool|Warm)\s+Gr[ae]y\s+\d{1,2}|(?:Black|Blue|Red|Orange|Green|Yellow|Purple|Violet|Pink)\s+\d{1,3}"
         r"|Reflex\s+Blue|Process\s+(?:Blue|Black|Cyan|Magenta|Yellow)|Warm\s+Red|Rubine\s+Red|Rhodamine\s+Red"
         r"|Medium\s+(?:Purple|Yellow)|Dark\s+Blue|Bright\s+(?:Red|Orange|Green)|Purple|Violet|Green|Yellow|Black|Orange)")
CODE = re.compile(rf"^[\s:#.\-–]*(?:(\d{{3,5}})|({NAMED}))(?:\s*-?\s*({SUFFIX}))?(?![A-Za-z0-9])", re.I)
SUFFIX_RE = re.compile(rf"^{SUFFIX}$", re.I)


def _parse(s: str) -> tuple[str, str] | None:
    m = CODE.match(s)
    if not m:
        return None
    base = m.group(1) or re.sub(r"\s+", " ", m.group(2)).title()
    suf = (m.group(3) or "").upper()
    return f"PANTONE {base}{' ' + suf if suf else ''}", m.group(0)


def pantone_key(name: str) -> str:
    """"PANTONE 2746 C", "PMS 2746", "2746C", "Pantone 2746 CVC" all give "2746"."""
    s = re.sub(r"[_\-.]+", " ", re.sub(r"pantone|®|\bpms\b", " ", name, flags=re.I)).strip().lower()
    glued = re.match(r"^(\d{3,5})([a-z]{1,3})$", re.sub(r"\s+", "", s))
    if glued:
        return glued.group(1)
    parts = s.split()
    if len(parts) > 1 and SUFFIX_RE.match(parts[-1]):
        parts.pop()
    return "".join(parts)


def _h(r: Rect) -> float:
    return max(1.0, r[3] - r[1])


def _overlap_y(a: Rect, b: Rect) -> float:
    return max(0.0, min(a[3], b[3]) - max(a[1], b[1])) / min(_h(a), _h(b))


def _overlap_x(a: Rect, b: Rect) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0]))


def _union(a: Rect, b: Rect) -> Rect:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def find_pantone_callouts(words: list[dict]) -> list[dict]:
    """words: [{"text", "rect"}] with rects from the TOP-LEFT (y down). The number may sit
    after the word on the same line or on the line below (a label stacked in a swatch)."""
    out: dict[str, dict] = {}

    def keep(name: str, text: str, rect: Rect):
        key = pantone_key(name)
        prev = out.get(key)
        if not prev or len(prev["name"].split()) < len(name.split()):
            out[key] = {"name": name, "text": re.sub(r"\s+", " ", text).strip(), "rect": rect}

    for i, w in enumerate(words):
        anchors = list(ANCHOR.finditer(w["text"]))
        for k, a in enumerate(anchors):
            end = anchors[k + 1].start() if k + 1 < len(anchors) else len(w["text"])
            rest = w["text"][a.end():end]
            hit = _parse(rest)
            if hit:
                keep(hit[0], w["text"][a.start():a.end() + len(hit[1])], w["rect"])
                continue
            if k < len(anchors) - 1 or re.search(r"\d", rest):
                continue
            r, h = w["rect"], _h(w["rect"])
            right = sorted((o for j, o in enumerate(words) if j != i and _overlap_y(o["rect"], r) > 0.5
                            and o["rect"][0] >= r[2] - h * 0.3 and o["rect"][0] - r[2] < h * 3), key=lambda o: o["rect"][0])
            below = sorted((o for j, o in enumerate(words) if j != i and o["rect"][1] >= r[1] + h * 0.5
                            and o["rect"][1] - r[3] < h * 1.6 and _overlap_x(o["rect"], r) > 0), key=lambda o: o["rect"][1])
            row = sorted((o for o in below if _overlap_y(o["rect"], below[0]["rect"]) > 0.5), key=lambda o: o["rect"][0]) if below else []
            for group in (right[:3], row[:3]):
                if not group:
                    continue
                joined = " ".join(o["text"] for o in group)
                found = _parse(f"{rest} {joined}")
                if found:
                    rect = r
                    for o in group:
                        rect = _union(rect, o["rect"])
                    keep(found[0], f"{w['text'][a.start():]} {joined}", rect)
                    break
    return list(out.values())


# ---------------------------------------------------------------- reading the words

def live_words(spans: list[dict], media: Rect) -> list[dict]:
    """Text spans (PDF points, y up) as top-left words."""
    return [{"text": s["text"], "rect": (s["rect"][0] - media[0], media[3] - s["rect"][3], s["rect"][2] - media[0], media[3] - s["rect"][1])}
            for s in spans]


def ocr_enabled() -> bool:
    return os.environ.get("ARTWORK_DIMS_OCR", "1") != "0" and (TESSDATA / "eng.traineddata").exists()


def ocr_words(data: bytes, index: int) -> list[dict] | None:
    """Words read off a render of the page, top-left page points of the MediaBox. None on failure."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            page = doc[index]
            page.set_rotation(0)
            try:
                page.set_cropbox(page.mediabox)
            except Exception:
                pass
            long_side = max(page.rect.width, page.rect.height)
            dpi = min(OCR_DPI, int(OCR_MAX_LONG_SIDE_PX / long_side * 72))
            tp = page.get_textpage_ocr(dpi=dpi, full=True, tessdata=str(TESSDATA), language="eng")
            return [{"text": w[4], "rect": (w[0], w[1], w[2], w[3])} for w in page.get_text("words", textpage=tp) if w[4].strip()]
        finally:
            doc.close()
    except Exception:
        return None


# ---------------------------------------------------------------- checking against the file

def _area(r: Rect) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _within(r: Rect, box: Rect, pad: float) -> bool:
    return r[0] >= box[0] - pad and r[1] >= box[1] - pad and r[2] <= box[2] + pad and r[3] <= box[3] + pad


def _gap(a: Rect, b: Rect) -> float:
    return math.hypot(max(0.0, a[0] - b[2], b[0] - a[2]), max(0.0, a[1] - b[3], b[1] - a[3]))


def _close(a: tuple, b: tuple) -> bool:
    return len(a) == len(b) and all(abs(x - y) <= 0.006 for x, y in zip(a, b))


def _swatch_for(rect: Rect, geo: PageGeometry, page_area: float) -> PathRec | None:
    h = _h(rect)
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    reach = max(24.0, h * 3)
    best = None
    for p in geo.paths:
        if not p.fill or is_white(p.fill_cs, p.fill_color):
            continue
        if not (describe_colour(p.fill_cs, p.fill_color) or spot_names(p.fill_cs)):
            continue
        a = _area(p.bbox)
        if a < (h * 0.8) ** 2 or a > page_area * 0.2:   # glyphs of the label, backgrounds
            continue
        if _within(p.bbox, rect, 2):
            continue
        inside = p.bbox[0] <= cx <= p.bbox[2] and p.bbox[1] <= cy <= p.bbox[3]
        d = 0.0 if inside else _gap(p.bbox, rect)
        if d > reach:
            continue
        if best is None or d < best[1] - 0.5 or (abs(d - best[1]) <= 0.5 and a < best[2]):
            best = (p, d, a)
    return best[0] if best else None


def add_pantone_callouts(report: dict, found: list[dict], source: str, geo: PageGeometry, cls: Classified,
                         media: Rect) -> None:
    """found: from find_pantone_callouts (top-left rects). Adds report["pantone_callouts"]
    and a note for every PANTONE that isn't a spot ink in the file."""
    if not found:
        return
    page_area = _area(media)
    file_inks = [i for i in report["inks"] if i["group"] != "system"]
    out = []
    for f in found:
        t = f["rect"]
        rect = (t[0] + media[0], media[3] - t[3], t[2] + media[0], media[3] - t[1])   # back to PDF points
        key = pantone_key(f["name"])
        ink = next((i for i in file_inks if pantone_key(i["name"]) == key), None)
        sw = _swatch_for(rect, geo, page_area)
        built = None
        matches = 0
        if sw is not None:
            names = spot_names(sw.fill_cs)
            if names:
                built = {"colour": f"spot ink “{names[0]}”", "swatch": geo.swatches.get(names[0])}
            else:
                d = describe_colour(sw.fill_cs, sw.fill_color)
                if d:
                    built = {"colour": d[0], "swatch": d[1]}
                    for p in cls.art:
                        if p is sw or _within(p.bbox, rect, 2):
                            continue
                        if any(cs == sw.fill_cs and _close(tuple(v), tuple(sw.fill_color)) for cs, v in
                               ((p.fill_cs, p.fill_color) if p.fill else (None, ()), (p.stroke_cs, p.stroke_color) if p.stroke else (None, ()))):
                            matches += 1
                    matches += sum(1 for tx in geo.text if tx.cs == sw.fill_cs and _close(tuple(tx.color), tuple(sw.fill_color)))
        out.append({
            "name": f["name"], "text": f["text"], "source": source,
            "in_file": ink is not None, "ink": ink["name"] if ink else None,
            "built_as": built, "matches": matches,
            "at": [round(v, 2) for v in (t[0], t[1], t[2] - t[0], t[3] - t[1])],
        })
    report["pantone_callouts"] = out
    for c in reversed(out):
        if c["in_file"]:
            continue
        where = "in the artwork (read from outlined text)" if source == "ocr" else "in the artwork"
        if c["built_as"]:
            used = f", also used on {c['matches']} item{'s' if c['matches'] != 1 else ''} of the artwork" if c["matches"] else ""
            built = f"the colour beside it is built in {c['built_as']['colour']}{used}"
        else:
            built = "no colour swatch was found beside it"
        report["notes"].insert(0, f"{c['name']} is called out {where} but isn't a spot ink in the file: {built}. "
                                  f"Confirm with the customer whether to print it as {c['name']} or in CMYK.")
