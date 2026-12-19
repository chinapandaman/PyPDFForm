# -*- coding: utf-8 -*-

import re
from dataclasses import replace
from decimal import Decimal
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String

from PyPDFForm import PdfWrapper
from PyPDFForm.lib import pikepdf_adapter
from PyPDFForm.lib.content_section import replace_variable_text
from tests.support.builders import (
    color_resources,
    edit_pdf,
    font_resources,
    get_field,
    with_decorated_text_field,
    with_drawing,
    with_field_action,
    with_appearance_states,
    with_default_appearance,
    with_multiline_text,
)
from tests.support.checks import find_widget, get_normal_appearance

# the width of the "test" field of sample_template.pdf, whose /Arial font has
# an ascent of 1040 and a descent of -325
WIDTH = Decimal("232.4235")


@pytest.mark.parametrize(
    ("data", "content", "expected"),
    [
        (b"q Q /Tx BMC (old) Tj EMC", b"(new) Tj\n", b"q Q /Tx BMC\n(new) Tj\nEMC"),
        (
            b"/Tx BMC (a) Tj EMC /Tx BMC (b) Tj EMC",
            b"(new) Tj\n",
            b"/Tx BMC\n(new) Tj\nEMC /Tx BMC\nEMC",
        ),
        (b"0 0 9 9 re f", b"(new) Tj\n", b"0 0 9 9 re f\n/Tx BMC\n(new) Tj\nEMC\n"),
        (b"BT (old) Tj ET", b"(new) Tj\n", None),
    ],
    ids=["section", "two-sections", "without-section", "text-without-section"],
)
def test_replace_variable_text(data, content, expected):
    # the content goes in the first section, and the bytes outside the
    # sections are kept as written
    assert replace_variable_text(data, content) == expected


def test_generated_multiline_text_draws_every_line(
    template_filled_stream, assert_valid_appearances
):
    form = PdfWrapper(template_filled_stream, generate_appearance_streams=True)
    form.widgets["test"].multiline = True
    output = form.fill({"test": "First line\nSecond line"}).read()

    # PyPDFForm draws both lines, where qpdf drew one, each inside the box,
    # with its font's ascent and descent
    assert_valid_appearances(output)
    drawn = get_normal_appearance(output, "test")
    assert drawn is not None
    assert b"/Arial 6.5 Tf" in drawn
    assert b"(First line) Tj" in drawn
    assert b"(Second line) Tj" in drawn
    with Pdf.open(BytesIO(output)) as pdf:
        normal = next(a for a in pdf.pages[0].Annots if a.get("/T") == "test").AP.N
        top = Decimal(str(normal.BBox[3]))
        assert "/Arial" in normal.Resources.Font
    baselines = [
        Decimal(line.split()[5].decode())
        for line in drawn.splitlines()
        if line.endswith(b" Tm")
    ]
    assert len(baselines) == 2
    size = Decimal("6.5")
    assert baselines[0] + Decimal("1.04") * size <= top - 1
    assert baselines[1] - Decimal("0.325") * size >= 1
    assert PdfWrapper(output).data["test"] == "First line\nSecond line"

    # its text reads back as the field's value, so it is kept
    again = PdfWrapper(output, generate_appearance_streams=True).read()
    assert get_normal_appearance(again, "test") == drawn


@pytest.mark.parametrize(
    ("default_appearance", "value", "size"),
    [
        ("/Arial 0 Tf 0 g", "one line", b"12"),
        ("/Arial 0 Tf 0 g", "one\ntwo", b"6.5"),
        ("/Arial 0 Tf 0 g", "one\ntwo\nthree", b"4.5"),
        ("/Arial 0 Tf 0 g", "1\n2\n3\n4\n5", b"4"),
        ("/Arial 9 Tf 0 g", "one\ntwo\nthree", b"9"),
    ],
    ids=["largest", "two-lines", "three-lines", "smallest", "fixed"],
)
def test_generated_multiline_text_size(
    template_stream, default_appearance, value, size
):
    template = with_multiline_text(template_stream, "test", default_appearance)

    # an automatic size is the largest that fits, down to 4 points, and the
    # text is clipped to the field
    output = PdfWrapper(template, generate_appearance_streams=True)
    drawn = get_normal_appearance(output.fill({"test": value}).read(), "test")
    assert drawn is not None

    assert b"/Arial " + size + b" Tf" in drawn
    assert drawn.count(b" Tj") == value.count("\n") + 1
    assert b" re\nW\nn\n" in drawn


def test_generated_multiline_text_size_fits_width(template_stream):
    template = with_multiline_text(
        template_stream, "test", "/Helv 0 Tf 0 g", Rect=Array([0, 0, 10, 40])
    )

    # a glyph wider than the field at 12 points is drawn at the largest size
    # it fits at, here 6 points in the 6 points inside the padding
    output = PdfWrapper(template, generate_appearance_streams=True)
    drawn = get_normal_appearance(output.fill({"test": "W"}).read(), "test")
    assert drawn is not None

    assert b"/Helv 6 Tf" in drawn


def test_generated_multiline_text_alignment(template_stream):
    starts = []
    for quadding in (0, 1, 2):
        template = with_multiline_text(template_stream, "test", Q=quadding)
        output = PdfWrapper(template, generate_appearance_streams=True)
        drawn = get_normal_appearance(output.fill({"test": "aligned"}).read(), "test")
        start = re.search(rb"1 0 0 1 (\S+) \S+ Tm", drawn or b"")
        assert start is not None
        starts.append(Decimal(start[1].decode()))

    # left aligned text starts two points in, right aligned text ends two
    # points in, and centered text is in the middle
    left, center, right = starts
    text_width = WIDTH - 2 - right
    assert left == 2
    assert abs(center - (WIDTH - text_width) / 2) <= Decimal("0.001")


@pytest.mark.parametrize(
    ("default_appearance", "resources", "value", "shown"),
    [
        ("/Arial 0 Tf 0 g", None, "café (1) \\", b"(caf\\351 \\(1\\) \\\\) Tj"),
        ("/Helv 0 Tf 0 g", None, "café", b"(caf\\351) Tj"),
        (
            "/F1 0 Tf 0 g",
            font_resources(base_font=Name("/Times-Roman")),
            "it’s",
            b"(it's) Tj",
        ),
        (
            "/F1 0 Tf 0 g",
            font_resources(encoding=Dictionary(Differences=[65, Name.B])),
            "B",
            b"(A) Tj",
        ),
        (
            "/F1 0 Tf 0 g",
            font_resources(
                subtype=Name.TrueType,
                encoding=Name.WinAnsiEncoding,
                base_font=Name("/Custom"),
                widths=[500] * 34,
                descriptor={"Ascent": 800, "Descent": -200, "MissingWidth": 250},
            ),
            "AB",
            b"(AB) Tj",
        ),
    ],
    ids=[
        "widths",
        "acrobat-helvetica",
        "standard-encoding",
        "differences",
        "missing-width",
    ],
)
def test_generated_multiline_text_font(
    template_stream, default_appearance, resources, value, shown
):
    template = with_multiline_text(
        template_stream, "test", default_appearance, resources
    )

    # the text is written in the font's own codes, measured with its widths
    # or, for a standard 14 font without them, ReportLab's
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": value}).read()

    drawn = get_normal_appearance(output, "test")
    assert drawn is not None
    assert shown in drawn
    assert PdfWrapper(output).data["test"] == value
    again = PdfWrapper(output, generate_appearance_streams=True).read()
    assert get_normal_appearance(again, "test") == drawn


@pytest.mark.parametrize(
    ("default_appearance", "resources", "entries", "value"),
    [
        (None, None, {}, "한국어"),
        (None, None, {}, "�"),
        (None, None, {}, "tab\tstop"),
        (None, None, {"MK": Dictionary(R=90)}, "rotated"),
        (None, None, {"MK": Dictionary(R=Decimal("90.0"))}, "rotated"),
        (None, None, {"Ff": 1 << 12 | 1 << 24, "MaxLen": 10}, "comb"),
        (None, None, {"Rect": Array([0, 0, 0, 0])}, "no room"),
        ("/Arial 0 Tf 2 Tc 0 g", None, {}, "spaced"),
        ("/Arial -1 Tf 0 g", None, {}, "negative"),
        ("/Missing 0 Tf 0 g", None, {}, "no font"),
        ("/Arial 0 Tf /CS1 cs 1 0 0 sc", None, {}, "no color space"),
        ("/Arial 0 Tf /Pattern cs /P1 scn", None, {}, "no pattern"),
        (b"/Arial 0 Tf /C#BA cs 1 sc", None, {}, "color space name"),
        (b"/F#BA 0 Tf 0 g", None, {}, "name that isn't UTF-8"),
        ("/F1 0 Tf 0 g", font_resources(subtype=Name.Type0), {}, "composite"),
        ("/F1 0 Tf 0 g", font_resources(subtype=Name.Type3), {}, "type 3"),
        ("/F1 0 Tf 0 g", font_resources(base_font=Name("/Custom")), {}, "no widths"),
        (
            "/F1 0 Tf 0 g",
            font_resources(
                subtype=Name.TrueType, base_font=Name("/Custom"), widths=[500] * 95
            ),
            {},
            "no ascent",
        ),
        ("/F1 0 Tf 0 g", font_resources(base_font=Name.ZapfDingbats), {}, "symbolic"),
        (
            "/F1 0 Tf 0 g",
            font_resources(encoding=Dictionary(Differences=[65, Name.B])),
            {},
            "A",
        ),
    ],
    ids=[
        "korean",
        "replacement-character",
        "tab",
        "rotated",
        "rotated-by-real",
        "comb",
        "no-room",
        "character-spacing",
        "negative-size",
        "font-not-found",
        "color-space-not-found",
        "pattern-not-found",
        "color-space-name-not-utf-8",
        "name-not-utf-8",
        "composite-font",
        "type-3-font",
        "without-widths",
        "without-ascent",
        "symbolic-font",
        "character-without-code",
    ],
)
def test_generated_multiline_text_left_to_viewers(
    template_stream, default_appearance, resources, entries, value
):
    template = with_multiline_text(
        template_stream, "test", default_appearance, resources, **entries
    )

    # qpdf draws what PyPDFForm can't, on a single line, so PDF viewers draw
    # it from its value instead
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": value, "test_2": "other"}).read()

    assert "/AP" not in find_widget(output, "test")
    assert PdfWrapper(output).data["test"] == value
    assert b"(other) Tj" in get_normal_appearance(output, "test_2")


def test_generated_multiline_text_with_format_action(template_stream):
    template = with_multiline_text(template_stream, "test")
    template = with_field_action(template, "test", "/F")

    # the text a format action shows isn't known
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "formatted"}).read()

    assert "/AP" not in find_widget(output, "test")


@pytest.mark.parametrize(
    ("value", "lines"),
    [
        ("one two three four five six seven eight nine ten eleven twelve", 2),
        ("W" * 40, 2),
        ("one\n\nthree", 2),
        ("two  spaces", 1),
    ],
    ids=["words", "long-word", "blank-line", "repeated-spaces"],
)
def test_generated_multiline_text_wraps(template_stream, value, lines):
    template = with_multiline_text(template_stream, "test", "/Arial 12 Tf 0 g")

    # a line wraps at a space, or inside a word wider than the field, and
    # every line fits in it
    output = PdfWrapper(template, generate_appearance_streams=True)
    drawn = get_normal_appearance(output.fill({"test": value}).read(), "test")
    assert drawn is not None

    shown = re.findall(rb"\((.*)\) Tj", drawn)
    assert len(shown) == lines
    assert b"".join(shown).replace(b" ", b"") == value.replace(" ", "").replace(
        "\n", ""
    ).encode("latin-1")
    for each in shown:
        assert not each.startswith(b" ") or value.startswith(" ")


def test_generated_multiline_text_wraps_in_linear_time(monkeypatch, template_stream):
    lookups = []
    read_text_font = pikepdf_adapter.read_text_font

    class CountedWidths(dict):
        def __getitem__(self, key):
            lookups.append(key)
            return super().__getitem__(key)

    def read_counted(font, characters):
        text_font = read_text_font(font, characters)
        assert text_font is not None
        return replace(text_font, widths=CountedWidths(text_font.widths))

    monkeypatch.setattr(pikepdf_adapter, "read_text_font", read_counted)
    template = with_multiline_text(template_stream, "test")

    # a word twice as long takes about twice as many width lookups to break
    # into lines, rather than eight times as many
    counts = []
    for length in (200, 400):
        lookups.clear()
        output = PdfWrapper(template, generate_appearance_streams=True)
        output.fill({"test": "W" * length}).read()
        counts.append(len(lookups))

    small, large = counts
    assert small
    assert large <= 2.5 * small


def test_generated_multiline_text_refill(template_stream):
    template = with_multiline_text(template_stream, "test")
    first = PdfWrapper(template, generate_appearance_streams=True)
    first = first.fill({"test": "first value"}).read()

    # filling again draws the field again
    second = PdfWrapper(first, generate_appearance_streams=True)
    second = second.fill({"test": "second\nvalue"}).read()

    drawn = get_normal_appearance(second, "test")
    assert drawn is not None
    assert b"(first value)" not in drawn
    assert b"(second) Tj" in drawn
    assert b"(value) Tj" in drawn


@pytest.mark.parametrize(
    ("entries", "clip"),
    [
        ({}, b"1 1 "),
        ({"MK": Dictionary(BC=[0])}, b"2 2 "),
        ({"BS": Dictionary(W=3)}, b"4 4 "),
        ({"BS": Dictionary(W=True), "MK": Dictionary(BC=[0])}, b"2 2 "),
    ],
    ids=["no-border", "border-color", "border-width", "border-width-not-number"],
)
def test_generated_multiline_text_inside_border(template_stream, entries, clip):
    template = with_multiline_text(template_stream, "test", **entries)

    # the text is clipped inside the border and one more point
    output = PdfWrapper(template, generate_appearance_streams=True)
    drawn = get_normal_appearance(output.fill({"test": "x"}).read(), "test")
    assert drawn is not None

    assert b"q\n" + clip in drawn


def test_generated_multiline_text_without_appearance(template_stream):
    template = with_multiline_text(template_stream, "test")

    # sample_template.pdf has no appearance for its empty fields, so the
    # field gets a new one the size of its rectangle
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        widget = next(a for a in pdf.pages[0].Annots if a.get("/T") == "test")
        normal = widget.AP.N
        assert normal.Type == Name.XObject
        assert normal.Subtype == Name.Form
        assert [Decimal(str(each)) for each in normal.BBox] == [
            0,
            0,
            WIDTH,
            Decimal("21.068"),
        ]
        assert list(normal.Resources.Font.keys()) == ["/Arial"]
        assert normal.read_bytes().startswith(b"/Tx BMC\n")


@pytest.mark.parametrize(
    ("box", "start"),
    [([10, 20, 242.4235, 41.068], b"1 0 0 1 12 "), ([0, 0, "x", 1], b"1 0 0 1 2 ")],
    ids=["away-from-origin", "not-numbers"],
)
def test_generated_multiline_text_bounding_box(template_stream, box, start):
    content = b"/Tx BMC BT /Arial 9 Tf (old) Tj ET EMC"
    template = with_drawing(template_stream, "test", content, "old")
    template = with_multiline_text(template, "test")

    def move(pdf):
        widget = next(a for a in pdf.pages[0].Annots if a.get("/T") == "test")
        widget.AP.N.BBox = Array(box)

    template = edit_pdf(template, move)

    # the text is drawn in the appearance's box, or in one the size of the
    # widget's rectangle when the appearance's isn't one
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    assert start in get_normal_appearance(output, "test")
    with Pdf.open(BytesIO(output)) as pdf:
        widget = next(a for a in pdf.pages[0].Annots if a.get("/T") == "test")
        assert all(isinstance(each, (int, Decimal)) for each in widget.AP.N.BBox)


def test_generated_multiline_text_keeps_decoration(template_stream):
    template = with_decorated_text_field(template_stream, "decorated")
    template = with_multiline_text(template, "decorated")
    with Pdf.open(BytesIO(template)) as pdf:
        normal = get_field(pdf, "decorated").AP.N
        decoration = normal.read_bytes().split(b"/Tx BMC")[0]
        box = list(normal.BBox)

    # the border and background are kept, and the text goes in the section
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"decorated": "one\ntwo"}).read()

    drawn = get_normal_appearance(output, "decorated")
    assert drawn is not None
    assert drawn.startswith(decoration + b"/Tx BMC\nq\n")
    assert b"(one) Tj" in drawn
    assert b"(two) Tj" in drawn
    with Pdf.open(BytesIO(output)) as pdf:
        assert list(get_field(pdf, "decorated").AP.N.BBox) == box


@pytest.mark.parametrize(
    ("default_appearance", "colors"),
    [
        ("/Helv 0 Tf", b"0 g\n"),
        ("/Helv 0 Tf .5 sc", b"0 g\n.5 sc\n"),
        ("/Helv 0 Tf 0 0 1 rg", b"0 0 1 rg\n"),
        ("/Helv 0 Tf /DeviceRGB cs 0 0 1 sc", b"/DeviceRGB cs\n0 0 1 sc\n"),
    ],
    ids=["font-only", "color-only", "color", "color-space"],
)
def test_generated_multiline_text_default_color(
    template_stream, default_appearance, colors
):
    content = b"1 g 0 0 120 30 re f /Tx BMC 0 g EMC"
    template = with_drawing(template_stream, "test", content, "old")
    template = with_multiline_text(template, "test", default_appearance)

    # the white background is kept, and the text is black unless the
    # default appearance sets the fill color itself
    output = PdfWrapper(template, generate_appearance_streams=True)
    drawn = get_normal_appearance(output.fill({"test": "Example"}).read(), "test")
    assert drawn is not None

    assert drawn.startswith(b"1 g 0 0 120 30 re f ")
    assert b"BT\n" + colors + b"/Helv " in drawn


@pytest.mark.parametrize(
    ("default_appearance", "category", "name"),
    [
        ("/Helv 0 Tf /CS1 cs 1 0 0 sc", "/ColorSpace", "/CS1"),
        ("/Helv 0 Tf /CS1 CS 1 0 0 SC", "/ColorSpace", "/CS1"),
        ("/Helv 0 Tf /Pattern cs /P#31 scn", "/Pattern", "/P1"),
    ],
    ids=["fill-color-space", "stroke-color-space", "pattern"],
)
@pytest.mark.parametrize("owner", ["form", "appearance"])
def test_generated_multiline_text_color_resources(
    template_stream, default_appearance, category, name, owner
):
    def add_to_form(pdf):
        for key, value in color_resources(pdf).items():
            pdf.Root.AcroForm.DR[key] = value

    if owner == "form":
        template = edit_pdf(template_stream, add_to_form)
    else:
        template = with_drawing(
            template_stream, "test", b"/Tx BMC EMC", "old", color_resources
        )
    template = with_multiline_text(template, "test", default_appearance)

    # the color space or pattern the default appearance names is found as
    # its font is, and the drawing's resources name it
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "colored"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        widget = next(a for a in pdf.pages[0].Annots if a.get("/T") == "test")
        resources = widget.AP.N.Resources
        assert b"(colored) Tj" in widget.AP.N.read_bytes()
        assert list(resources[category].keys()) == [name]
        if category == "/ColorSpace":
            assert resources[category][name] == Name.DeviceRGB
        else:
            assert resources[category][name].PatternType == 2


@pytest.mark.parametrize(
    ("content", "reset"),
    [
        (b"BT 3 Tr ET /Tx BMC BT 0 Tr ET EMC", True),
        (b"2 Tc 1 Tw 50 Tz 3 Ts /Tx BMC EMC", True),
        (b'BT 1 2 (x) " ET /Tx BMC EMC', True),
        (b"1 g 0 0 120 30 re f /Tx BMC EMC", False),
        (b"BT (3 Tr) Tj ET /Tx BMC EMC", False),
        (b"/Tx BMC EMC BT 3 Tr ET", False),
        (b"3 Tr 0 0 1 1 re f", True),
        (b"0 0 1 1 re f", False),
    ],
    ids=[
        "rendering-mode",
        "spacing-scaling-and-rise",
        "spacing-with-text",
        "paths",
        "operator-in-string",
        "after-section",
        "without-section",
        "paths-without-section",
    ],
)
@pytest.mark.parametrize("filled", [True, False], ids=["filled", "untouched"])
def test_generated_multiline_text_text_state(template_stream, content, reset, filled):
    value = "old" if filled else "Example"
    template = with_drawing(template_stream, "test", content, value)
    template = with_multiline_text(template, "test", "/Helv 0 Tf 0 g")

    # text state that the kept drawing sets before the section, which
    # neither q nor BT resets, is reset before the text is shown, whether
    # the field is filled or its drawing doesn't show its value
    output = PdfWrapper(template, generate_appearance_streams=True)
    if filled:
        output.fill({"test": "Example"})
    drawn = get_normal_appearance(output.read(), "test")
    assert drawn is not None

    resets = b"BT\n0 Tc\n0 Tw\n100 Tz\n0 Ts\n0 Tr\n0 g\n/Helv "
    assert (resets in drawn) is reset
    assert b"(Example) Tj" in drawn


def test_generated_multiline_text_replaces_drawing(template_stream):
    content = b"BT /Arial 9 Tf (old) Tj ET"
    template = with_drawing(template_stream, "test", content, "old")
    template = with_multiline_text(template, "test")

    # a drawing whose value can't be told apart from the rest is replaced
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    drawn = get_normal_appearance(output, "test")
    assert drawn is not None
    assert drawn.startswith(b"/Tx BMC\nq\n")
    assert b"(old)" not in drawn
    assert b"(new) Tj" in drawn


def test_generated_multiline_text_keeps_other_marked_content(template_stream):
    decoration = b"/Artifact BMC 0 g 0 0 3 3 re f EMC "
    content = decoration + b"/Tx BMC BT /Arial 9 Tf (old) Tj ET EMC"
    template = with_drawing(template_stream, "test", content, "old")
    template = with_multiline_text(template, "test")

    # marked content before the section is kept, and the text goes in the
    # section
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    drawn = get_normal_appearance(output, "test")
    assert drawn is not None
    assert drawn.startswith(decoration + b"/Tx BMC\nq\n")
    assert b"(old)" not in drawn
    assert b"(new) Tj" in drawn


def test_generated_multiline_text_shared_with_another(template_filled_stream):
    def share(pdf):
        first, second = get_field(pdf, "test"), get_field(pdf, "test_2")
        second.AP = Dictionary(N=first.AP.N)
        second.V = String("test")

    content = b"/Tx BMC BT /Arial 9 Tf (test) Tj ET EMC"
    template = with_drawing(template_filled_stream, "test", content, "test")
    template = edit_pdf(template, share)
    template = with_multiline_text(template, "test")

    # the field gets its own copy, so the other keeps the drawing
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    assert b"(new) Tj" in get_normal_appearance(output, "test")
    assert get_normal_appearance(output, "test_2") == content


def test_generated_multiline_text_of_untouched_field(template_filled_stream):
    content = b"/Tx BMC BT /Arial 9 Tf (old) Tj ET EMC"
    template = with_drawing(template_filled_stream, "test", content, "new\nvalue")
    template = with_multiline_text(template, "test")

    # a drawing of other text is drawn again, without a fill
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    drawn = get_normal_appearance(output, "test")
    assert drawn is not None
    assert b"(old)" not in drawn
    assert b"(new) Tj" in drawn
    assert b"(value) Tj" in drawn


@pytest.mark.parametrize(
    "owner",
    [None, "state", "form"],
    ids=["without-color-space", "color-space-of-state", "color-space-of-form"],
)
@pytest.mark.parametrize("filled", [True, False], ids=["filled", "untouched"])
def test_generated_multiline_text_of_appearance_state(
    template_filled_stream, owner, filled
):
    content = b"1 g 0 0 9 9 re f /Tx BMC BT /Helv 9 Tf (old) Tj ET EMC"
    template = with_appearance_states(
        template_filled_stream,
        "test",
        content,
        "old" if filled else "first\nsecond",
        color_resources if owner == "state" else None,
    )
    template = with_multiline_text(template, "test")
    if owner is not None:
        template = with_default_appearance(
            template,
            "test",
            "/Helv 0 Tf /CS1 cs 1 0 0 sc",
            color_resources if owner == "form" else None,
        )

    # the text goes in a copy of the stream of the appearance state, which
    # names the color space the default appearance names, whether the state
    # or the form has it, and the other states and the stream the state
    # shares are kept, whether the field is filled or its state shows other
    # text
    form = PdfWrapper(template, generate_appearance_streams=True)
    if filled:
        form.fill({"test": "first\nsecond"})
    output = form.read()

    with Pdf.open(BytesIO(output)) as pdf:
        appearance = get_field(pdf, "test").AP
        states = appearance.N
        assert isinstance(states, Dictionary)
        assert sorted(str(key) for key in states) == ["/Off", "/On"]
        assert states.Off.read_bytes() == b"0 0 9 9 re S"
        drawn = states.On.read_bytes()
        assert drawn.startswith(b"1 g 0 0 9 9 re f /Tx BMC\n")
        assert b"(first) Tj" in drawn
        assert b"(second) Tj" in drawn
        assert b"(old)" not in drawn
        shared = appearance.D.On
        assert shared.read_bytes() == content
        if owner is not None:
            assert states.On.Resources.ColorSpace["/CS1"] == Name.DeviceRGB
        if owner == "state":
            assert "/Font" not in shared.Resources


def test_generated_multiline_text_replaces_unusual_appearance_state(
    template_filled_stream,
):
    template = with_appearance_states(
        template_filled_stream, "test", b"BT /Arial 9 Tf (old) Tj ET", "new\nvalue"
    )
    template = with_multiline_text(template, "test")

    # the value of the state's stream can't be told apart, so the text
    # replaces its whole drawing, as of a normal appearance, and the other
    # states are kept
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(output)) as pdf:
        states = get_field(pdf, "test").AP.N
        assert isinstance(states, Dictionary)
        assert sorted(str(key) for key in states) == ["/Off", "/On"]
        drawn = states.On.read_bytes()
    assert drawn.startswith(b"/Tx BMC\nq\n")
    assert b"(old)" not in drawn
    assert b"(new) Tj" in drawn
    assert b"(value) Tj" in drawn
