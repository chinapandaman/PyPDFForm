# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, Stream, String, parse_content_stream

from PyPDFForm import Fields, PdfWrapper
from PyPDFForm.lib.content_section import empty_variable_text
from tests.support.builders import (
    edit_pdf,
    font_resources,
    get_field,
    graphics_state_resources,
    image_resources,
    save,
    split_widgets,
    with_decorated_text_field,
    with_drawing,
    with_field_action,
)
from tests.support.checks import find_widget, get_normal_appearance

TEXT = b"/Tx BMC BT /Helv 9 Tf 2 4 Td (test) Tj ET EMC"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            b".8 g 0 0 9 9 re f\n/Tx BMC\nBT (old) Tj ET\nEMC\n",
            b".8 g 0 0 9 9 re f\n/Tx BMC\nEMC\n",
        ),
        (b"/Tx BMC BT (a \\) EMC (b)) Tj ET EMC q Q", b"/Tx BMC\nEMC q Q"),
        (b"/Tx BMC BT [(a) 2 (b)] TJ <454D43> Tj ET EMC", b"/Tx BMC\nEMC"),
        (b"/Tx BMC /Span <</ActualText (x)>> BDC (x) Tj EMC EMC Q", b"/Tx BMC\nEMC Q"),
        (b"/Tx BMC BI /W 1 /H 1 ID xEMC EIx EI EMC", b"/Tx BMC\nEMC"),
        (b"q /Tx BMC BT (x) Tj ET", b"q /Tx BMC\nEMC\n"),
        (b"/Tx BMC BT (open", b"/Tx BMC\nEMC\n"),
        (b"% /Tx BMC\n0 0 9 9 re f", b"% /Tx BMC\n0 0 9 9 re f\n/Tx BMC\nEMC\n"),
        (b"0 0 9 9 re f % note ", b"0 0 9 9 re f % note \n/Tx BMC\nEMC\n"),
        (b"{ } ) > <41> 0 0 9 9 re f", b"{ } ) > <41> 0 0 9 9 re f\n/Tx BMC\nEMC\n"),
        (b"0 0 9 9 re f\n", b"0 0 9 9 re f\n/Tx BMC\nEMC\n"),
        (b"", b"/Tx BMC\nEMC\n"),
        (b"BT /Helv 9 Tf (x) Tj ET", None),
        (b"q BI /W 1 /H 1 ID x EI", None),
        (b"q BI /W 1 /H 1 ID x", None),
        (b"0 0 9 9 re f (open \\", None),
        (b"0 0 9 9 re f <41", None),
        (
            b"/Tx BMC BT (a) Tj ET EMC 0 g /Tx BMC BT (b) Tj ET EMC",
            b"/Tx BMC\nEMC 0 g /Tx BMC\nEMC",
        ),
        (b"/Tx BMC (a) Tj EMC /Tx BMC (b) Tj", b"/Tx BMC\nEMC /Tx BMC\nEMC\n"),
        (
            b"/Tx BMC (a) Tj EMC /Artifact BMC 0 0 3 3 re f EMC",
            b"/Tx BMC\nEMC /Artifact BMC 0 0 3 3 re f EMC",
        ),
        (
            b"/OC /L BDC 0 0 3 3 re f EMC /Tx BMC (a) Tj EMC",
            b"/OC /L BDC 0 0 3 3 re f EMC /Tx BMC\nEMC",
        ),
        (b"/Artifact BMC 0 0 3 3 re f EMC /Tx BMC (a) Tj EMC", None),
        (b"/OC /L BDC /Artifact BMC EMC EMC /Tx BMC (a) Tj EMC", None),
        (b"/Artifact BMC 0 0 3 3 re f EMC", None),
    ],
    ids=[
        "section",
        "escaped-parenthesis",
        "array-and-hex-string",
        "nested-marked-content",
        "inline-image-data",
        "section-without-end",
        "open-string-in-section",
        "comment",
        "comment-at-end",
        "delimiters",
        "paths-ending-in-whitespace",
        "empty",
        "text-without-section",
        "inline-image",
        "inline-image-without-end",
        "open-string",
        "open-hex-string",
        "two-sections",
        "two-sections-second-without-end",
        "marked-content-after",
        "properties-before",
        "marked-content-before",
        "marked-content-nested-before",
        "marked-content-without-section",
    ],
)
def test_empty_variable_text(data, expected):
    # the bytes outside the sections are kept as written, and the generator
    # draws in the first marked content opened with BMC, so it must be one
    assert empty_variable_text(data) == expected


def test_untouched_appearances_are_kept(
    template_filled_stream, assert_annotations_preserved
):
    output = PdfWrapper(template_filled_stream, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    assert_annotations_preserved(template_filled_stream, output, ["test"])
    assert b"(new) Tj" in get_normal_appearance(output, "test")


@pytest.mark.parametrize("change", ["fill", "font_size"])
def test_generated_appearance_keeps_decoration(template_stream, change):
    template = with_decorated_text_field(template_stream, "new")
    first = PdfWrapper(template, generate_appearance_streams=True)
    first = first.fill({"new": "first"}).read()
    drawing = get_normal_appearance(first, "new")
    assert drawing is not None
    decoration = drawing.split(b"/Tx BMC")[0]

    form = PdfWrapper(first, generate_appearance_streams=True)
    if change == "fill":
        form.fill({"new": "second"})
    else:
        form.widgets["new"].font_size = 20

    # the border and background are kept as written, around the new text
    content = get_normal_appearance(form.read(), "new")
    assert content is not None
    assert content.startswith(decoration)
    if change == "fill":
        assert b"(second) Tj" in content
        assert b"(first)" not in content
    else:
        assert b"/Helv 20 Tf" in content
        assert b"(first) Tj" in content


def test_generated_appearance_of_every_widget_of_a_field(template_filled_stream):
    with Pdf.open(BytesIO(template_filled_stream)) as pdf:
        split_widgets(pdf, get_field(pdf, "test"), 2)
        template = save(pdf)

    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "shared value"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        kids = get_field(pdf, "test").Kids
        assert len(kids) == 2
        for kid in kids:
            assert b"(shared value) Tj" in kid.AP.N.read_bytes()


def test_generated_appearance_shared_with_another_field(template_filled_stream):
    def share(pdf):
        first, second = get_field(pdf, "test"), get_field(pdf, "test_2")
        second.AP = Dictionary(N=first.AP.N)
        second.V = first.V

    template = edit_pdf(template_filled_stream, share)
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    # the other field still shows its value in the stream they shared
    assert b"(new) Tj" in get_normal_appearance(output, "test")
    assert get_normal_appearance(output, "test_2") == get_normal_appearance(
        template, "test_2"
    )


@pytest.mark.parametrize("trigger", [None, "/F"], ids=["plain", "format"])
def test_generated_appearance_leaves_empty_field_to_viewers(template_stream, trigger):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        pdf.Root.AcroForm.NeedAppearances = True
        template = save(pdf)
    if trigger is not None:
        template = with_field_action(template, "test", trigger)

    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test_2": "x"}).read()

    # sample_template.pdf has no appearance for its empty fields
    assert "/AP" not in find_widget(output, "test")
    with Pdf.open(BytesIO(output)) as pdf:
        assert "/NeedAppearances" not in pdf.Root.AcroForm


@pytest.mark.parametrize("trigger", ["/F", None], ids=["format", "plain"])
def test_generated_appearance_of_empty_field_with_placeholder(
    template_filled_stream, trigger
):
    content = b"/Tx BMC BT /Helv 9 Tf 2 4 Td (Enter amount) Tj ET EMC"
    template = with_drawing(template_filled_stream, "test", content, "")
    if trigger is not None:
        template = with_field_action(template, "test", trigger)

    # a format action can show a placeholder for an empty value, so the
    # appearance that shows one is kept
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    drawn = get_normal_appearance(output, "test")
    assert (drawn == content) is (trigger is not None)


@pytest.mark.parametrize(
    ("content", "resources", "kept"),
    [
        (TEXT, None, True),
        (b"/Tx BMC BT /Helv 9 Tf (other) Tj ET EMC", None, False),
        (b"/Tx BMC EMC", None, False),
        (b"/Tx BMC BT Tj ET EMC", None, False),
        (b"/Tx BMC BT /Helv 9 Tf [(te) 20 (st)] TJ ET EMC", None, True),
        (b"/Tx BMC BT /Helv 9 Tf (te) ' 0 0 (st) \" ET EMC", None, True),
        (b"/Tx BMC BT Tf (test) Tj ET EMC", None, True),
        (b"/Tx BMC /Span <<>> BDC BT (test) Tj ET EMC EMC", None, True),
        (b"0 g /Tx BMC BT (test) Tj ET", None, True),
        (b"0 0 9 9 re f BT /Helv 9 Tf (test) Tj ET", None, True),
        (b"/Tx BMC /Im1 Do EMC", image_resources, True),
        (b"/Tx BMC BI /W 1 /H 1 /CS /G /BPC 8 ID \x00 EI EMC", None, True),
        (b"/Tx BMC /Sh1 sh EMC", None, True),
        (b"/Tx BMC BT /F1 9 Tf <0001> Tj ET EMC", font_resources(Name.Type0), True),
        (b"/Tx BMC BT /F9 9 Tf (other) Tj ET EMC", None, False),
        (b"/Tx BMC BT 1 9 Tf (other) Tj ET EMC", None, True),
        (b"/Tx BMC BT (F1) 9 Tf (other) Tj ET EMC", None, True),
        (b"/Tx BMC BT /Helv 9 Tf (other) TJ ET EMC", None, True),
        (b"0 0 9 9 re f BT /Helv 9 Tf (other) Tj ET", None, False),
        (
            b"BT /F1 9 Tf ET /Tx BMC BT <0001> Tj ET EMC",
            font_resources(Name.Type0),
            True,
        ),
        (
            b"BT /Helv 9 Tf ET q BT /F1 9 Tf ET Q /Tx BMC BT (other) Tj ET EMC",
            font_resources(Name.Type0),
            False,
        ),
        (b"/Tx BMC BT (other) Tj ET EMC", None, True),
        (
            b"BT /Helv 9 Tf ET /GS1 gs /Tx BMC BT (other) Tj ET EMC",
            graphics_state_resources,
            True,
        ),
        (
            b"BT /Helv 9 Tf ET /GS2 gs /Tx BMC BT (other) Tj ET EMC",
            graphics_state_resources,
            False,
        ),
        (TEXT + b" /Tx BMC BT /Helv 9 Tf (other) Tj ET EMC", None, False),
    ],
    ids=[
        "same-text",
        "other-text",
        "blank",
        "show-without-text",
        "text-array",
        "quote-operators",
        "font-without-operands",
        "nested-marked-content",
        "section-without-end",
        "without-section",
        "xobject",
        "inline-image",
        "shading",
        "composite-font",
        "font-not-found",
        "font-number",
        "font-string",
        "text-array-string",
        "text-without-section",
        "font-before-section",
        "font-restored",
        "without-font",
        "font-of-graphics-state",
        "graphics-state-without-font",
        "second-section",
    ],
)
def test_generated_appearance_of_untouched_field(
    template_filled_stream, content, resources, kept
):
    template = with_drawing(template_filled_stream, "test", content, "test", resources)

    # a field whose appearance shows its value, or whose text can't be read,
    # keeps it, and one that shows other text is drawn again without it
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    drawn = get_normal_appearance(output, "test")
    assert (drawn == content) is kept
    if not kept:
        assert b"(test) Tj" in drawn
        assert b"(other)" not in drawn


def test_generated_appearance_keeps_undecodable_appearance(template_filled_stream):
    def undecodable(pdf):
        get_field(pdf, "test").AP.N.Filter = Name("/FooDecode")

    template = with_drawing(template_filled_stream, "test", b"(other) Tj", "test")
    template = edit_pdf(template, undecodable)

    # the text it shows can't be read, so it is kept
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(template)) as before, Pdf.open(BytesIO(output)) as after:
        drawing = get_field(after, "test").AP.N
        assert drawing.Filter == "/FooDecode"
        assert (
            drawing.read_raw_bytes() == get_field(before, "test").AP.N.read_raw_bytes()
        )


@pytest.mark.parametrize(
    ("encoding", "value", "kept"),
    [
        (Name.MacRomanEncoding, "café", True),
        (Dictionary(BaseEncoding=Name.MacRomanEncoding), "café", True),
        (Name.WinAnsiEncoding, "café", False),
        (None, "café", True),
        (Dictionary(Differences=Array([142, Name("/eacute")])), "café", True),
        (Dictionary(Differences=Array([142, Name("/Euro")])), "café", False),
        (
            Dictionary(BaseEncoding=Name.WinAnsiEncoding, Differences=Array([])),
            "café",
            False,
        ),
        (Dictionary(Differences=Array([142, Name("/g123")])), "café", True),
        (Dictionary(Differences=Array([142, String("eacute")])), "café", True),
        (Dictionary(Differences=Name("/eacute")), "café", True),
    ],
    ids=[
        "mac-roman",
        "base-encoding",
        "winansi",
        "standard",
        "differences",
        "differences-other-glyph",
        "empty-differences",
        "unknown-glyph",
        "differences-not-names",
        "differences-not-array",
    ],
)
def test_generated_appearance_reads_font_encoding(
    template_filled_stream, encoding, value, kept
):
    # é is 0x8e in MacRomanEncoding and Ž in WinAnsiEncoding, and 0x8e has no
    # character in the standard encoding that Helvetica has built in
    content = b"/Tx BMC BT /F1 9 Tf (caf\x8e) Tj ET EMC"
    template = with_drawing(
        template_filled_stream,
        "test",
        content,
        value,
        font_resources(encoding=encoding),
    )

    output = PdfWrapper(template, generate_appearance_streams=True).read()

    assert (get_normal_appearance(output, "test") == content) is kept


@pytest.mark.parametrize(
    ("resources", "text", "value", "kept"),
    [
        (font_resources(), b"<AE>", "ﬁ", True),
        (font_resources(), b"<AE>", "®", False),
        (font_resources(Name.TrueType, base_font=Name.Arial), b"<AE>", "®", True),
        (
            font_resources(Name.TrueType, base_font=Name.Arial),
            b"(other)",
            "test",
            False,
        ),
        (font_resources(base_font=Name.Symbol), b"(other)", "test", True),
        (
            font_resources(Name.TrueType, base_font=Name.Arial, flags=4),
            b"(other)",
            "test",
            True,
        ),
    ],
    ids=[
        "standard",
        "standard-other-text",
        "other-font",
        "other-font-ascii",
        "symbol",
        "symbolic-flag",
    ],
)
def test_generated_appearance_reads_built_in_encoding(
    template_filled_stream, resources, text, value, kept
):
    # 0xae is the fi ligature in the standard encoding, and ® in WinAnsiEncoding
    content = b"/Tx BMC BT /F1 9 Tf 2 4 Td " + text + b" Tj ET EMC"
    template = with_drawing(template_filled_stream, "test", content, value, resources)

    # a font without an encoding of its own is read in its built-in one, and
    # codes that PDF viewers read differently aren't known
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    assert (get_normal_appearance(output, "test") == content) is kept


def test_generated_appearance_reads_font_of_form(template_filled_stream):
    def add_font(pdf):
        font = font_resources(encoding=Name.MacRomanEncoding)(pdf).Font.F1
        pdf.Root.AcroForm.DR.Font.F1 = font

    # /F1 is in the AcroForm's /DR, not in the appearance's resources
    content = b"/Tx BMC BT /F1 9 Tf (caf\x8e) Tj ET EMC"
    template = edit_pdf(template_filled_stream, add_font)
    template = with_drawing(template, "test", content, "café")

    output = PdfWrapper(template, generate_appearance_streams=True).read()

    assert get_normal_appearance(output, "test") == content


@pytest.mark.parametrize(
    "trigger", ["/F", "/K", None], ids=["format", "keystroke", "none"]
)
def test_generated_appearance_with_format_action(template_filled_stream, trigger):
    content = b"/Tx BMC BT /Helv 9 Tf (1,234.50) Tj ET EMC"
    template = with_drawing(template_filled_stream, "test", content, "1234.5")
    if trigger is not None:
        template = with_field_action(template, "test", trigger)

    # the text a formatted field shows isn't known, so its appearance is kept
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    drawn = get_normal_appearance(output, "test")
    assert (drawn == content) is (trigger is not None)


def test_generated_appearance_of_filled_field_with_format_action(
    template_filled_stream,
):
    template = with_drawing(
        template_filled_stream, "test", b"0 0 1 rg 0 0 9 9 re f " + TEXT, "test"
    )
    template = with_field_action(template, "test", "/F")

    # the old appearance is removed, and the generator draws the value
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "42"}).read()

    drawn = get_normal_appearance(output, "test")
    assert b"(42) Tj" in drawn
    assert b"0 0 1 rg" not in drawn


@pytest.mark.parametrize(
    ("options", "kept"),
    [(["apple", "grape"], True), ([("apple", "A"), ("grape", "G")], False)],
    ids=["same-export", "other-export"],
)
def test_generated_dropdown_with_format_action(template_stream, options, kept):
    form = PdfWrapper(template_stream).bulk_create_fields(
        [Fields.DropdownField(name="new", page_number=1, x=100, y=300, options=options)]
    )
    template = with_field_action(form.read(), "new", "/F")

    # qpdf draws the value, which is right only when the option shows it
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"new": 1}).read()

    assert ("/AP" in find_widget(output, "new")) is kept


@pytest.mark.parametrize(
    ("content", "decorated"),
    [
        (b"0 0 1 rg 0 0 9 9 re f", True),
        (b"0 0 1 rg 0 0 9 9 re f BT /Helv 9 Tf (old) Tj ET", False),
    ],
    ids=["paths", "text-without-section"],
)
def test_generated_appearance_without_section(
    template_filled_stream, content, decorated
):
    template = with_drawing(template_filled_stream, "test", content, "old")

    # a drawing of only paths is decoration, which the new text is drawn
    # after, and text outside a section can't be told apart from it
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    drawn = get_normal_appearance(output, "test")
    assert drawn is not None
    assert b"(new) Tj" in drawn
    assert b"(old)" not in drawn
    assert drawn.startswith(content) is decorated


@pytest.mark.parametrize(
    "content",
    [
        b"BT /Helv 9 Tf (G) Tj ET",
        b"/Tx BMC /Span BMC BT /Helv 9 Tf (G) Tj ET EMC BT /Helv 9 Tf (old) Tj ET EMC",
    ],
    ids=["without-section", "nested-marked-content"],
)
def test_generated_appearance_of_dropdown_showing_export_value(
    template_stream, content
):
    form = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.DropdownField(
                name="new",
                page_number=1,
                x=100,
                y=300,
                options=[("Apple", "A"), ("Grape", "G")],
            )
        ]
    )
    template = with_drawing(form.read(), "new", content, "G")

    # the drawing shows the export value, so it is replaced by one that shows
    # only the label, which another read keeps
    output = PdfWrapper(template, generate_appearance_streams=True).read()
    again = PdfWrapper(output, generate_appearance_streams=True).read()

    drawn = get_normal_appearance(output, "new")
    assert drawn is not None
    assert b"(Grape) Tj" in drawn
    assert b"(G)" not in drawn
    assert b"(old)" not in drawn
    assert drawn.count(b"BMC") == drawn.count(b"EMC")
    assert get_normal_appearance(again, "new") == drawn


def test_generated_appearance_of_untouched_field_keeps_decoration(
    template_filled_stream,
):
    # the comment runs to the end of the line, so the section goes on the next
    content = b"0 0 1 rg 0 0 9 9 re f % border"
    template = with_drawing(template_filled_stream, "test", content, "test")

    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(template)) as before, Pdf.open(BytesIO(output)) as after:
        drawing = get_field(after, "test").AP.N
        operations = [
            (str(operator), list(operands))
            for operands, operator in parse_content_stream(drawing)
        ]
        assert drawing.read_bytes().startswith(content)
        assert ("BMC", [Name.Tx]) in operations
        assert ("Tj", [String("test")]) in operations
        assert ("EMC", []) in operations
        assert drawing.BBox == get_field(before, "test").AP.N.BBox


def test_generated_appearance_of_untouched_field_shared_with_another(
    template_filled_stream,
):
    def share(pdf):
        first, second = get_field(pdf, "test"), get_field(pdf, "test_2")
        second.AP = Dictionary(N=first.AP.N)
        second.V = String("other")

    content = b"/Tx BMC BT /Helv 9 Tf (test) Tj ET EMC"
    template = with_drawing(template_filled_stream, "test", content, "test")
    template = edit_pdf(template, share)

    # the field whose value the shared stream doesn't show gets its own copy
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    assert get_normal_appearance(output, "test") == content
    assert b"(other) Tj" in get_normal_appearance(output, "test_2")


@pytest.mark.parametrize("filled", [True, False], ids=["filled", "untouched"])
@pytest.mark.parametrize(
    "content",
    [
        b"/Tx BMC BT /Helv 9 Tf (old) Tj ET EMC /Tx BMC BT /Helv 9 Tf (value) Tj ET EMC",
        b"/Artifact BMC 0 g 0 0 3 3 re f EMC /Tx BMC BT /Helv 9 Tf (old) Tj ET EMC",
    ],
    ids=["two-sections", "marked-content-before"],
)
def test_generated_appearance_with_other_marked_content(
    template_filled_stream, content, filled
):
    template = with_drawing(
        template_filled_stream, "test", content, "old value" if filled else "new"
    )

    # the generator draws in the first marked content opened with BMC, so no
    # part of the old value is left and the new one is in a variable text
    # section
    output = PdfWrapper(template, generate_appearance_streams=True)
    if filled:
        output = output.fill({"test": "new"})
    drawn = get_normal_appearance(output.read(), "test")

    assert drawn is not None
    shown = drawn.index(b"(new) Tj")
    assert b"(old)" not in drawn
    assert b"(value)" not in drawn
    assert drawn.rfind(b"/Tx BMC", 0, shown) > drawn.rfind(b"/Artifact", 0, shown)


@pytest.mark.parametrize("appearance", ["states", "undecodable"])
def test_generated_appearance_replaces_unusual_appearance(
    template_filled_stream, appearance
):
    def change(pdf):
        widget = next(each for each in pdf.pages[0].Annots if each.get("/T") == "test")
        drawing = pdf.make_stream(TEXT, Type=Name.XObject, Subtype=Name.Form)
        drawing.BBox = [0, 0, 9, 9]
        if appearance == "states":
            widget.AP = Dictionary(N=Dictionary(On=drawing))
        else:
            drawing.Filter = Name("/FooDecode")
            widget.AP = Dictionary(N=drawing)

    template = edit_pdf(template_filled_stream, change)

    # the appearance can't be emptied, so the generator draws a new one
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        widget = next(each for each in pdf.pages[0].Annots if each.get("/T") == "test")
        assert isinstance(widget.AP.N, Stream)
        assert b"(new) Tj" in widget.AP.N.read_bytes()
