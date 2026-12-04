"""Colour report: the inks a file prints with and its technical (system) colours.

- Process: which CMYK plates the artwork uses. Dielines, crop marks and info panels are
  left out, so a magenta dieline does not light the M plate.
- PANTONE & spot inks, with their swatch and how many items use them.
- System colours by role (dieline, fold, score, glue, white ink, varnish, ...).
- Dielines / folds drawn in a process colour (they would print).

Coordinates are PDF points (y up), as the rest of the engine.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pikepdf

from .classify import Classified
from .geometry import PageGeometry, PathRec
from .inks import PROCESS, cmyk_hex, colour_hex, eval_function, swatches_of

REGISTRATION = {"all", "registration", "[registration]"}

# First match wins. Names are matched with `_ - .` turned into spaces and camelCase split.
SYSTEM_ROLES: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), r) for p, r in [
    (r"\bwhite\b|\bwht\b|\bw ?ink\b|underbase|under ?print|opaque", "White ink"),
    (r"varnish|spot ?uv|\buv\b|coating|aqueous|gloss|matte?\b|primer|lacquer|soft ?touch", "Varnish / coating"),
    (r"foil|hot ?stamp|cold ?foil", "Foil"),
    (r"emboss|deboss|blind", "Emboss / deboss"),
    (r"lamin", "Lamination"),
    (r"glue|adhesive|\bgl ?flap", "Glue area"),
    (r"perf", "Perforation"),
    (r"score|crease", "Score line"),
    (r"fold|bend", "Fold line"),
    (r"\bdie\b|\bdie ?line|dieline|\bdie ?cut|\bcut|kiss|knife|contour|thru ?cut|through ?cut|keyline|structur|template|outline", "Dieline / cut"),
    (r"safe|bleed|live ?area|margin|guide", "Safety / bleed guide"),
    (r"no ?print|non ?print|do ?not ?print|window|knock ?out|clear ?area|no ?ink", "No-print area"),
    (r"seal", "Seal area"),
    (r"zip", "Zipper"),
    (r"tear|notch", "Tear notch"),
    (r"hang|euro ?slot|\bhole", "Hang hole"),
    (r"braille", "Braille"),
    (r"dimension|\bdims?\b|measure|\binfo|note|annot|legend|slug|spec|callout|\btext\b|technical|\btech\b", "Info / dimensions"),
]]

ROLE_ORDER = [
    "Dieline / cut", "Fold line", "Score line", "Perforation", "Glue area", "White ink", "Varnish / coating", "Foil",
    "Emboss / deboss", "Lamination", "Seal area", "Zipper", "Tear notch", "Hang hole", "Braille", "No-print area",
    "Safety / bleed guide", "Info / dimensions", "Registration",
]

PANTONE_RE = re.compile(r"pantone|\bpms\b|^\s*p\s?\d{3,4}\s?-?\s?[cu]\s*$|^\s*\d{3,4}\s?-?\s?(c|u|cp|up|tcx|tpx)\s*$", re.I)
INK_MIN = 0.004


def classify_ink(name: str) -> tuple[str, str | None]:
    """("pantone" | "spot" | "system", role)."""
    raw = name.strip()
    if raw.lower() in REGISTRATION:
        return "system", "Registration"
    if PANTONE_RE.search(raw):
        return "pantone", None
    norm = re.sub(r"([a-z])([A-Z])", r"\1 \2", re.sub(r"[_\-.]+", " ", raw))
    for rx, role in SYSTEM_ROLES:
        if rx.search(norm):
            return "system", role
    return "spot", None


# ---------------------------------------------------------------- colour helpers

def spot_names(cs: str) -> list[str]:
    if cs.startswith("Separation:") or cs.startswith("DeviceN:"):
        return [n for n in cs.split(":", 1)[1].split("|") if n]
    return []


def cs_kind(cs: str) -> str:
    """gray | rgb | cmyk | spot | other. DeviceN made of process inks only counts as cmyk."""
    if cs == "DeviceCMYK":
        return "cmyk"
    if cs == "DeviceRGB":
        return "rgb"
    if cs == "DeviceGray":
        return "gray"
    names = spot_names(cs)
    if names:
        low = [n.lower() for n in names]
        if all(n in PROCESS for n in low):
            return "cmyk"
        if all(n == "none" for n in low):
            return "other"
        return "spot"
    return "other"


def paints(p: PathRec) -> list[tuple[str, tuple[float, ...]]]:
    out = []
    if p.stroke:
        out.append((p.stroke_cs, p.stroke_color))
    if p.fill:
        out.append((p.fill_cs, p.fill_color))
    return out


def describe_colour(cs: str, v: tuple[float, ...]) -> tuple[str, str] | None:
    pct = lambda x: round(x * 100)  # noqa: E731
    if cs == "DeviceCMYK" and len(v) == 4:
        return "CMYK " + "/".join(str(pct(x)) for x in v), cmyk_hex(*v)
    if cs == "DeviceRGB" and len(v) == 3:
        return "RGB " + "/".join(str(round(x * 255)) for x in v), colour_hex("DeviceRGB", list(v)) or "#000000"
    if cs == "DeviceGray" and len(v) == 1:
        return f"Black {100 - pct(v[0])}%", colour_hex("DeviceGray", list(v)) or "#000000"
    return None


def is_white(cs: str, v: tuple[float, ...]) -> bool:
    k = cs_kind(cs)
    if k == "cmyk" and cs == "DeviceCMYK":
        return len(v) == 4 and all(x <= INK_MIN for x in v)
    if k == "rgb":
        return len(v) == 3 and all(x >= 1 - INK_MIN for x in v)
    if k == "gray":
        return len(v) == 1 and v[0] >= 1 - INK_MIN
    return False


def _add_plates(plates: dict, cs: str, v: tuple[float, ...]) -> bool:
    k = cs_kind(cs)
    if k == "cmyk" and cs == "DeviceCMYK":
        if len(v) != 4:
            return False
        used = [x > INK_MIN for x in v]
        for key, u in zip("cmyk", used):
            if u:
                plates[key] = True
        return any(used)
    if k == "cmyk":
        any_ = False
        for i, n in enumerate(spot_names(cs)):
            if (v[i] if i < len(v) else 0) > INK_MIN:
                plates[PROCESS[n.lower()]] = True
                any_ = True
        return any_
    if k == "gray" and len(v) == 1 and v[0] < 1 - INK_MIN:
        plates["k"] = True
        return True
    return False


# ---------------------------------------------------------------- inks only gradients use

@dataclass
class ResourceInks:
    spots: dict[str, int] = field(default_factory=dict)
    swatches: dict[str, str] = field(default_factory=dict)
    plates: dict[str, bool] = field(default_factory=lambda: dict(c=False, m=False, y=False, k=False))


def _fn_ends(fn, depth: int = 0) -> list[list[float]]:
    if fn is None or depth > 3:
        return []
    try:
        if isinstance(fn, pikepdf.Array):
            return [e for f in fn for e in _fn_ends(f, depth + 1)]
        v0, v1 = eval_function(fn, [0.0]), eval_function(fn, [1.0])
        return [v for v in (v0, v1) if v]
    except Exception:
        return []


def resource_inks(page_obj) -> ResourceInks:
    """Spot inks and process plates used by gradients (shadings and shading patterns),
    which the content walk doesn't paint as paths. Each definition counts once."""
    out = ResourceInks()
    seen: set = set()

    def shading(sh):
        cs = sh.get("/ColorSpace")
        if cs is None:
            return
        if isinstance(cs, pikepdf.Name):
            fam = str(cs)[1:]
            if fam == "DeviceCMYK":
                for v in _fn_ends(sh.get("/Function")):
                    if len(v) == 4:
                        for key, x in zip("cmyk", v):
                            if x > INK_MIN:
                                out.plates[key] = True
            elif fam == "DeviceGray":
                out.plates["k"] = True
            return
        if isinstance(cs, pikepdf.Array) and len(cs) > 1:
            fam = str(cs[0])[1:]
            names: list[str] = []
            if fam == "Separation":
                names = [str(cs[1])[1:]]
            elif fam == "DeviceN":
                names = [str(n)[1:] for n in cs[1]]
            for n in names:
                if n.lower() in PROCESS or n.lower() == "none":
                    continue
                out.spots[n] = out.spots.get(n, 0) + 1
            for k, v in swatches_of(cs).items():
                out.swatches.setdefault(k, v)

    def walk(res, depth: int):
        if res is None or depth > 8 or not isinstance(res, pikepdf.Dictionary):
            return

        def each(key, fn):
            d = res.get(key)
            if not isinstance(d, pikepdf.Dictionary):
                return
            for _, val in d.items():
                og = val.objgen if getattr(val, "is_indirect", False) else None
                if og and og != (0, 0):
                    if og in seen:
                        continue
                    seen.add(og)
                try:
                    fn(val)
                except Exception:
                    continue

        each("/Shading", shading)

        def pattern(pat):
            if "/Shading" in pat:
                shading(pat.Shading)
            walk(pat.get("/Resources"), depth + 1)

        each("/Pattern", pattern)

        def xobject(x):
            if str(x.get("/Subtype", "")) == "/Form":
                walk(x.get("/Resources"), depth + 1)

        each("/XObject", xobject)

    try:
        walk(page_obj.get("/Resources"), 0)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- the report

def build_colour_report(geo: PageGeometry, cls: Classified, product_type: str | None,
                        in_info=lambda r: False, resources: ResourceInks | None = None) -> dict:
    plates = dict(c=False, m=False, y=False, k=False)
    process_objects = 0
    rgb_objects = 0

    for p in cls.art:
        hit = False
        for cs, v in paints(p):
            if _add_plates(plates, cs, v):
                hit = True
            elif cs_kind(cs) == "rgb" and not is_white(cs, v):
                rgb_objects += 1
        process_objects += hit
    for t in geo.text:
        if in_info((t.at[0], t.at[1], t.at[0], t.at[1])):
            continue
        if _add_plates(plates, t.cs, t.color):
            process_objects += 1
        elif cs_kind(t.cs) == "rgb" and not is_white(t.cs, t.color):
            rgb_objects += 1

    uses: dict[str, int] = {}

    def bump(n: str, by: int = 1):
        uses[n] = uses.get(n, 0) + by

    for p in geo.paths:
        for n in dict.fromkeys(p.spot_names):
            bump(n)
    for t in geo.text:
        for n in spot_names(t.cs):
            bump(n)
    images = dict(cmyk=0, rgb=0, gray=0, spot=0, other=0, unchecked=0)
    for im in geo.images:
        if im.cs == "mask":
            for n in spot_names(im.paint_cs or ""):
                bump(n)
            if im.paint_cs and _add_plates(plates, im.paint_cs, im.paint_color):
                process_objects += 1
            continue
        for n in spot_names(im.cs):
            bump(n)
        k = cs_kind(im.cs)
        if im.width_px == 1 and im.height_px == 1 and k == "gray":
            images["unchecked"] += 1    # placeholder of a large image dropped from a reduced copy
        else:
            images[k] += 1
    if images["gray"]:
        plates["k"] = True

    if resources:
        for n, c in resources.spots.items():
            bump(n, c)
        for n, h in resources.swatches.items():
            geo.swatches.setdefault(n, h)
        for key, on in resources.plates.items():
            if on:
                plates[key] = True
    for n in geo.spot_colors:
        uses.setdefault(n, 0)

    inks = []
    for name, objects in uses.items():
        low = name.strip().lower()
        if not low or low == "none" or low in PROCESS:
            continue
        group, role = classify_ink(name)
        inks.append({"name": name, "group": group, "role": role, "swatch": geo.swatches.get(name), "objects": objects})
    rank = {"pantone": 0, "spot": 1, "system": 2}
    inks.sort(key=lambda i: (rank[i["group"]], ROLE_ORDER.index(i["role"]) if i["role"] in ROLE_ORDER else -1,
                             [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", i["name"].lower())]))

    unseparated = []
    for role, paths in (("Dieline / cut", cls.cut), ("Fold / crease", cls.crease)):
        groups: dict[str, dict] = {}
        layers: dict[str, int] = {}
        unlayered = 0
        for p in paths:
            cs, v = (p.stroke_cs, p.stroke_color) if p.stroke else (p.fill_cs, p.fill_color)
            if spot_names(cs):
                continue
            d = describe_colour(cs, v)
            if not d:
                continue
            g = groups.setdefault(d[0], {"text": d[0], "swatch": d[1], "objects": 0})
            g["objects"] += 1
            layer = (p.layer or "").split("|")[-1].strip()
            if layer:
                layers[layer] = layers.get(layer, 0) + 1
            else:
                unlayered += 1
        ordered = sorted(groups.values(), key=lambda g: -g["objects"])
        if not ordered:
            continue
        top = max(layers.items(), key=lambda kv: kv[1])[0] if layers else None
        own = top if (top and not unlayered and len(layers) == 1
                      and not re.match(r"^(art|artwork|layer ?\d*|background|design|graphics?)$", top, re.I)) else None
        unseparated.append({
            "role": role,
            "colour": " and ".join(g["text"] for g in ordered[:3]),
            "swatch": ordered[0]["swatch"],
            "objects": sum(g["objects"] for g in ordered),
            "layer": own,
        })

    notes: list[str] = []
    if rgb_objects or images["rgb"]:
        parts = [f"{rgb_objects} shape{'s' if rgb_objects != 1 else ''} or text" if rgb_objects else "",
                 f"{images['rgb']} image{'s' if images['rgb'] != 1 else ''}" if images["rgb"] else ""]
        notes.append(f"RGB colour in the file ({', '.join(x for x in parts if x)}). It gets converted to CMYK for print, "
                     "and bright colours can shift.")
    for u in unseparated:
        die = u["role"] == "Dieline / cut"
        what = "The dieline is" if die else "The fold lines are"
        ask = f'a separate spot colour (e.g. "{"Dieline" if die else "Fold"}")'
        if u["layer"]:
            notes.append(f'{what} drawn in {u["colour"]} on the "{u["layer"]}" layer, not in a spot colour: '
                         f'{"it prints" if die else "they print"} unless that layer is turned off. {ask[0].upper()}{ask[1:]} is safer.')
        else:
            notes.append(f'{what} drawn in {u["colour"]}, not in {"its" if die else "their"} own spot colour, so '
                         f'{"it" if die else "they"} would print. Ask for the {"dieline" if die else "fold lines"} on {ask}.')
    if images["unchecked"]:
        n = images["unchecked"]
        notes.append(f"{n} large image{' was' if n == 1 else 's were'} not read for colour (the file was measured from a reduced copy).")
    if not any(i["role"] == "White ink" for i in inks) and product_type in ("pouch", "roll_label"):
        notes.append("No white ink found. Clear or metallic material needs a white ink layer under the colours; "
                     "check what the customer is printing on.")

    return {
        "process": {**plates, "objects": process_objects},
        "rgb": {"objects": rgb_objects, "images": images["rgb"]},
        "images": images,
        "inks": inks,
        "unseparated": unseparated,
        "notes": notes,
    }
