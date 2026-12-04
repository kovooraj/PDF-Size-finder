import pytest

from artwork_dims.analyze import analyze_pdf, strip_private
from artwork_dims.colors import classify_ink
from artwork_dims.inks import eval_function
from artwork_dims.pantone_callouts import find_pantone_callouts, ocr_enabled, pantone_key
from tests import samples


def colours(pdf, ptype="folding_carton", ocr=False):
    return strip_private(analyze_pdf(pdf, ptype, ocr=ocr))["pages"][0]["colours"]


@pytest.mark.parametrize("name,group,role", [
    ("PANTONE 7533 C", "pantone", None), ("PMS 185 C", "pantone", None), ("185 C", "pantone", None),
    ("White_Ink", "system", "White ink"), ("DieLine", "system", "Dieline / cut"), ("CutContour", "system", "Dieline / cut"),
    ("Fold Line", "system", "Fold line"), ("Scoreline", "system", "Score line"), ("Glue Flaps", "system", "Glue area"),
    ("Spot UV", "system", "Varnish / coating"), ("All", "system", "Registration"), ("Brand Teal", "spot", None),
])
def test_ink_names(name, group, role):
    assert classify_ink(name) == (group, role)


def test_postscript_tint_transform():
    import pikepdf
    pdf = pikepdf.new()
    fn = pdf.make_stream(b"{dup 0.84 mul exch dup 0 mul exch dup 0.1 mul exch 0.04 mul}", FunctionType=4,
                         Domain=[0, 1], Range=[0, 1, 0, 1, 0, 1, 0, 1])
    assert [round(v, 2) for v in eval_function(fn, [1.0])] == [0.84, 0.0, 0.1, 0.04]


def test_colour_report():
    c = colours(samples.ink_file())
    assert {k: c["process"][k] for k in "cmyk"} == {"c": True, "m": False, "y": True, "k": True}
    by = {i["name"]: i for i in c["inks"]}
    assert [i["name"] for i in c["inks"][:2]] == ["PANTONE 300 C", "PANTONE 7533 C"]
    assert by["PANTONE 300 C"]["objects"] == 1 and by["PANTONE 7533 C"]["swatch"]
    assert by["White_Ink"]["role"] == "White ink" and by["DieLine"]["role"] == "Dieline / cut"
    assert by["Glue Flaps"]["role"] == "Glue area" and by["All"]["role"] == "Registration"
    assert c["rgb"]["objects"] == 1
    assert c["unseparated"] == []
    assert any(n.startswith("RGB colour") for n in c["notes"])


def test_process_dieline_would_print():
    c = colours(samples.process_die_file(), "roll_label")
    assert c["unseparated"][0]["role"] == "Dieline / cut"
    assert c["unseparated"][0]["colour"] == "CMYK 0/100/0/0"
    assert any("would print" in n for n in c["notes"])
    assert any(n.startswith("No white ink") for n in c["notes"])


@pytest.mark.parametrize("text,name", [
    ("PANTONE 2746 C", "PANTONE 2746 C"), ("Pantone® 2746C", "PANTONE 2746 C"), ("PMS: 186", "PANTONE 186"),
    ("PANT0NE 485 U", "PANTONE 485 U"), ("Ink: Pantone Reflex Blue C", "PANTONE Reflex Blue C"),
    ("PANTONE Cool Gray 9 C", "PANTONE Cool Gray 9 C"),
])
def test_reads_callouts(text, name):
    assert [c["name"] for c in find_pantone_callouts([{"text": text, "rect": (0, 0, 40, 8)}])] == [name]


def test_callouts_on_one_line_and_stacked():
    line = find_pantone_callouts([{"text": "Colours: PMS 186 C, PANTONE 2746 C, CMYK", "rect": (0, 0, 40, 8)}])
    assert [c["name"] for c in line] == ["PANTONE 186 C", "PANTONE 2746 C"]
    assert find_pantone_callouts([{"text": "PANTONE MATCHING SYSTEM", "rect": (0, 0, 40, 8)}]) == []
    stacked = [{"text": "PANTONE", "rect": (51, 1351, 98, 1359)}, {"text": "C", "rect": (84, 1363.7, 91, 1378)},
               {"text": "2746", "rect": (57.6, 1365.6, 90.6, 1373.6)}]
    assert [c["name"] for c in find_pantone_callouts(stacked)] == ["PANTONE 2746 C"]
    assert pantone_key("PANTONE 2746 C") == pantone_key("PMS 2746") == pantone_key("2746C") == "2746"


def test_pantone_called_out_but_built_in_cmyk():
    c = colours(samples.callout_file(), "commercial")
    by = {p["name"]: p for p in c["pantone_callouts"]}
    assert by["PANTONE 186 C"]["in_file"] and by["PANTONE 186 C"]["ink"] == "PANTONE 186 C"
    p = by["PANTONE 2746 C"]
    assert (p["in_file"], p["source"], p["built_as"]["colour"], p["matches"]) == (False, "text", "CMYK 100/100/22/25", 2)
    assert c["notes"][0].startswith("PANTONE 2746 C is called out in the artwork but isn't a spot ink in the file: "
                                    "the colour beside it is built in CMYK 100/100/22/25, also used on 2 items")
    assert not any(n.startswith("PANTONE 186 C") for n in c["notes"])


@pytest.mark.skipif(not ocr_enabled(), reason="no OCR model")
def test_pantone_callout_read_from_outlined_text():
    c = colours(samples.callout_file(outlined=True), "commercial", ocr=True)
    p = next(p for p in c["pantone_callouts"] if pantone_key(p["name"]) == "2746")
    assert (p["in_file"], p["source"], p["built_as"]["colour"], p["matches"]) == (False, "ocr", "CMYK 100/100/22/25", 2)
