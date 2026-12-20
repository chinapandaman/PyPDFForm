# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, Stream, String, parse_content_stream

from PyPDFForm import Fields, PdfWrapper
from PyPDFForm.lib.constants import COMBO
from tests.support.builders import (
    color_resources,
    edit_pdf,
    font_resources,
    get_field,
    graphics_state_resources,
    make_resource,
    save,
    set_default_appearance,
    with_appearance_states,
    with_decorated_text_field,
    with_drawing,
    with_field_action,
    with_shared_appearance,
    with_split_widgets,
    without_appearance,
)
from tests.support.checks import (
    check_drawn_appearance_state,
    find_widget,
    get_normal_appearance,
    require_normal_appearance,
)

TEXT = b"/Tx BMC BT /Helv 9 Tf 2 4 Td (test) Tj ET EMC"


def test_untouched_appearances_are_kept(
    template_filled_stream, assert_annotations_preserved
):
    output = PdfWrapper(template_filled_stream, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    assert_annotations_preserved(template_filled_stream, output, ["test"])
    assert b"(new) Tj" in require_normal_appearance(output, "test")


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
    template = with_split_widgets(template_filled_stream, "test", 2)
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "shared value"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        kids = get_field(pdf, "test").Kids
        assert len(kids) == 2
        for kid in kids:
            assert b"(shared value) Tj" in kid.AP.N.read_bytes()


def test_generated_appearance_shared_with_another_field(template_filled_stream):
    value = PdfWrapper(template_filled_stream).data["test"]
    template = with_shared_appearance(template_filled_stream, "test", "test_2", value)
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "new"}).read()

    # the other field still shows its value in the stream they shared
    assert b"(new) Tj" in require_normal_appearance(output, "test")
    assert get_normal_appearance(output, "test_2") == get_normal_appearance(
        template, "test_2"
    )


@pytest.mark.parametrize("has_value", [False, True], ids=["absent", "empty-string"])
@pytest.mark.parametrize("combo", [False, True], ids=["text", "dropdown"])
def test_generated_appearance_keeps_empty_border_without_font(
    template_stream, has_value, combo
):
    border = b"0 0 100 20 re S"
    content = border + b" /Tx BMC BT /Helv 12 Tf (old) Tj ET EMC"
    template = with_drawing(template_stream, "test", content, "")
    with Pdf.open(BytesIO(template)) as pdf:
        field = get_field(pdf, "test")
        field.DA = "/Nope 12 Tf 0 g"
        del field.MK
        if combo:
            field.FT = Name.Ch
            field.Ff = COMBO
            field.Opt = Array(["one", "two"])
        if not has_value:
            del field.V
        template = save(pdf)

    output = PdfWrapper(template, generate_appearance_streams=True).read()
    appearance = require_normal_appearance(output, "test")
    assert border in appearance
    assert b"old" not in appearance
    assert b"/Nope" not in appearance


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


@pytest.mark.parametrize("states", [False, True], ids=["stream", "states"])
@pytest.mark.parametrize("trigger", ["/F", None], ids=["format", "plain"])
def test_generated_appearance_of_empty_field_with_placeholder(
    template_filled_stream, trigger, states
):
    content = b"/Tx BMC BT /Helv 9 Tf 2 4 Td (Enter amount) Tj ET EMC"
    if states:
        template = with_appearance_states(template_filled_stream, "test", content, "")
    else:
        template = with_drawing(template_filled_stream, "test", content, "")
    if trigger is not None:
        template = with_field_action(template, "test", trigger)

    # a format action can show a placeholder for an empty value, so the
    # appearance that shows one is kept, whether it is the normal appearance
    # or the stream of the appearance state
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(output)) as pdf:
        normal = get_field(pdf, "test").AP.N
        drawn = (normal.On if states else normal).read_bytes()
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
        (b"/Tx BMC /Alias1 Do EMC", make_resource("/XObject"), True),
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

    drawn = require_normal_appearance(output, "test")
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
            font_resources(
                Name.TrueType, base_font=Name.Arial, descriptor={"Flags": 4}
            ),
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

    drawn = require_normal_appearance(output, "test")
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
    content = b"/Tx BMC BT /F1 9 Tf (test) Tj ET EMC"
    template = with_drawing(
        template_filled_stream, "test", content, "test", font_resources()
    )
    template = with_shared_appearance(template, "test", "test_2", "other")
    template = set_default_appearance(template, "test_2", "/Helv 0 Tf 0 g")

    # the field whose value the shared stream doesn't show gets its own copy,
    # and the font qpdf adds is only in the copy's resources
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    assert get_normal_appearance(output, "test") == content
    assert b"(other) Tj" in require_normal_appearance(output, "test_2")
    with Pdf.open(BytesIO(output)) as pdf:
        shared = get_field(pdf, "test").AP.N.Resources.Font
        copy = get_field(pdf, "test_2").AP.N.Resources.Font
        assert sorted(str(key) for key in shared) == ["/F1"]
        assert sorted(str(key) for key in copy) == ["/F1", "/Helv"]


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

    # no part of the old value is left, the new one is in the variable text
    # section, and other marked content is kept
    output = PdfWrapper(template, generate_appearance_streams=True)
    if filled:
        output = output.fill({"test": "new"})
    drawn = get_normal_appearance(output.read(), "test")

    assert drawn is not None
    shown = drawn.index(b"(new) Tj")
    assert b"(old)" not in drawn
    assert b"(value)" not in drawn
    assert drawn.rfind(b"/Tx BMC", 0, shown) > drawn.rfind(b"/Artifact", 0, shown)
    assert drawn.startswith(content.split(b"/Tx BMC")[0])


@pytest.mark.parametrize(
    "owner",
    [None, "state", "form"],
    ids=["without-color-space", "color-space-of-state", "color-space-of-form"],
)
@pytest.mark.parametrize("filled", [True, False], ids=["filled", "untouched"])
def test_generated_appearance_of_appearance_state(
    template_filled_stream, owner, filled
):
    content = b"1 g 0 0 9 9 re f /Tx BMC BT /Helv 9 Tf (old) Tj ET EMC"
    template = with_appearance_states(
        template_filled_stream,
        "test",
        content,
        "old" if filled else "shown",
        color_resources if owner == "state" else None,
    )
    if owner is not None:
        template = set_default_appearance(
            template,
            "test",
            "/Helv 10 Tf /CS1 cs 1 0 0 sc",
            color_resources if owner == "form" else None,
        )

    # qpdf draws the value in a copy of the stream of the appearance state, as
    # viewers show it, which names the color space the default appearance
    # names, whether the state or the form has it, and the other states and
    # the stream the state shares are kept, whether the field is filled or
    # its state shows other text
    form = PdfWrapper(template, generate_appearance_streams=True)
    if filled:
        form.fill({"test": "shown"})
    output = form.read()

    check_drawn_appearance_state(output, "test", content, [b"(shown) Tj"], owner)


@pytest.mark.parametrize(
    ("content", "change"),
    [
        (b"/Tx BMC BT /Helv 9 Tf (shown) Tj ET EMC", None),
        (b"(other) Tj", "undecodable"),
        (b"/Tx BMC BT /Helv 9 Tf (other) Tj ET EMC", "format-action"),
    ],
    ids=["same-text", "undecodable", "format-action"],
)
def test_generated_appearance_keeps_appearance_state(
    template_filled_stream, content, change
):
    def make_undecodable(pdf):
        get_field(pdf, "test").AP.N.On.Filter = Name("/FooDecode")

    template = with_appearance_states(template_filled_stream, "test", content, "shown")
    if change == "undecodable":
        template = edit_pdf(template, make_undecodable)
    elif change == "format-action":
        template = with_field_action(template, "test", "/F")

    # the stream of the appearance state is read as a normal appearance is,
    # so it is kept when it shows the field's text, or when the text it or
    # the field shows can't be read
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(template)) as before, Pdf.open(BytesIO(output)) as after:
        kept = get_field(before, "test").AP.N.On
        states = get_field(after, "test").AP.N
        assert isinstance(states, Dictionary)
        assert sorted(str(key) for key in states) == ["/Off", "/On"]
        assert states.On.read_raw_bytes() == kept.read_raw_bytes()


@pytest.mark.parametrize("flags", [0, 1 << 21], ids=["single", "multi"])
@pytest.mark.parametrize("font", ["/Helv", "/Missing"])
def test_generated_appearance_unselected_list_box(template_stream, flags, font):
    border = b"0 0 150 60 re S"
    content = (
        border + b" /Tx BMC BT /Helv 12 Tf 2 45 Td (one) Tj"
        b" 0 -15 Td (two) Tj 0 -15 Td (three) Tj ET EMC"
    )
    template = with_drawing(template_stream, "test", content, "")
    with Pdf.open(BytesIO(template)) as pdf:
        field = get_field(pdf, "test")
        field.FT = Name.Ch
        field.Ff = flags
        field.Opt = Array(["one", "two", "three"])
        field.Rect = Array([50, 700, 200, 760])
        field.AP.N.BBox = Array([0, 0, 150, 60])
        field.AP.N.Resources = pdf.Root.AcroForm.DR
        field.DA = f"{font} 12 Tf 0 g"
        del field.V
        template = save(pdf)

    output = PdfWrapper(template, generate_appearance_streams=True).read()
    if font == "/Missing":
        assert "/AP" not in find_widget(output, "test")
    else:
        appearance = require_normal_appearance(output, "test")
        assert border in appearance
        for option in (b"one", b"two", b"three"):
            assert option in appearance


@pytest.mark.parametrize("flags", [1 << 21, COMBO], ids=["multi-select", "dropdown"])
def test_generated_appearance_missing_font_with_array_value(template_stream, flags):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        field = get_field(pdf, "test")
        field.FT = Name.Ch
        field.Ff = flags
        field.Opt = Array(["one", "two"])
        field.V = Array(["two"])
        field.DA = "/Nope 12 Tf 0 g"
        del pdf.Root.AcroForm.DR
        template = save(pdf)

    output = PdfWrapper(template, generate_appearance_streams=True).read()
    with Pdf.open(BytesIO(output)) as pdf:
        field = get_field(pdf, "test")
        assert list(field.V) == ["two"]
        assert "/AP" not in field


@pytest.mark.parametrize(
    ("operand", "kept"),
    [(b"/F\xe9", True), (b"/F\xc3\xa9", False), (b"/F#c3#a9", True)],
)
def test_generated_appearance_raw_font_name(template_stream, operand, kept):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        field = get_field(pdf, "test")
        field.DA = String(operand + b" 12 Tf 0 g")
        pdf.Root.AcroForm.DR.Font["/Fé"] = font_resources()(pdf).Font.F1
        template = save(pdf)

    form = PdfWrapper(template, generate_appearance_streams=True).fill({"test": "abc"})
    with Pdf.open(BytesIO(form.read())) as pdf:
        field = get_field(pdf, "test")
        assert ("/AP" in field) is kept
        if kept:
            assert "/Fé" in field.AP.N.Resources.Font
            assert b"(abc) Tj" in field.AP.N.read_bytes()


@pytest.mark.parametrize(
    ("operand", "name"),
    [("/Arial#2CBold", "/Arial,Bold"), ("/F#31", "/F1"), ("/My#5bF", "/My[F")],
)
@pytest.mark.parametrize("owner", ["appearance", "form"])
def test_generated_appearance_with_escaped_font(template_stream, operand, name, owner):
    border = b"0 0 100 20 re S"
    template = with_drawing(template_stream, "test", border + b" /Tx BMC EMC", "")
    with Pdf.open(BytesIO(template)) as pdf:
        field = get_field(pdf, "test")
        field.DA = f"{operand} 12 Tf 0 g"
        font = font_resources()(pdf).Font.F1
        if owner == "appearance":
            field.AP.N.Resources = Dictionary(Font=Dictionary({name: font}))
        else:
            pdf.Root.AcroForm.DR.Font[name] = font
        template = save(pdf)

    output = PdfWrapper(template, generate_appearance_streams=True).fill(
        {"test": "abc"}
    )
    appearance = require_normal_appearance(output.read(), "test")
    assert border in appearance
    assert b"(abc) Tj" in appearance


def test_generated_appearance_of_appearance_state_with_own_font(
    template_filled_stream,
):
    template = with_appearance_states(
        template_filled_stream,
        "test",
        b"1 g 0 0 9 9 re f /Tx BMC EMC",
        "café",
        font_resources(encoding=Name.WinAnsiEncoding),
    )
    template = set_default_appearance(template, "test", "/F1 0 Tf 0 g")

    # qpdf draws in the font of the state's own resources, which /DR doesn't
    # have, so the value is checked in that font's encoding, which has é
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(output)) as pdf:
        states = get_field(pdf, "test").AP.N
        assert isinstance(states, Dictionary)
        assert b"/F1 " in states.On.read_bytes()
        assert "/F1" not in pdf.Root.AcroForm.DR.Font
    assert PdfWrapper(output).data["test"] == "café"


def test_generated_appearance_replaces_unusual_appearance_state(
    template_filled_stream,
):
    template = with_appearance_states(
        template_filled_stream, "test", b"BT /Helv 9 Tf (old) Tj ET", "new"
    )

    # the value of the state's stream can't be told apart, so qpdf draws a
    # new appearance in place of the states, as filling removes them
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    with Pdf.open(BytesIO(output)) as pdf:
        drawing = get_field(pdf, "test").AP.N
        assert isinstance(drawing, Stream)
        assert b"(new) Tj" in drawing.read_bytes()
        assert b"(old)" not in drawing.read_bytes()


@pytest.mark.parametrize("appearance", ["states", "undecodable"])
def test_generated_appearance_replaces_unusual_appearance(
    template_filled_stream, appearance
):
    def change(pdf):
        widget = get_field(pdf, "test")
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
        widget = get_field(pdf, "test")
        assert isinstance(widget.AP.N, Stream)
        assert b"(new) Tj" in widget.AP.N.read_bytes()


@pytest.mark.parametrize(
    ("content", "default_appearance", "kept"),
    [
        (
            b"1 g 0 0 9 9 re f /Tx BMC EMC",
            "/Helv 0 Tf",
            b"1 g 0 0 9 9 re f /Tx BMC\nq\n0 g\n",
        ),
        (
            b"1 g 0 0 9 9 re f /Tx BMC EMC",
            "/Helv 0 Tf 0 0 1 rg",
            b"1 g 0 0 9 9 re f /Tx BMC\n",
        ),
        (
            b"1 G 0 0 9 9 re S /Tx BMC EMC",
            "/Helv 0 Tf",
            b"1 G 0 0 9 9 re S /Tx BMC\n",
        ),
        (
            b"/Artifact BMC 1 g 0 0 9 9 re f EMC /Tx BMC EMC",
            "/Helv 0 Tf",
            b"/Artifact BMC 1 g 0 0 9 9 re f EMC /Tx BMC\nq\n0 g\n",
        ),
        (b"/Tx BMC EMC 1 g 0 0 9 9 re f", "/Helv 0 Tf", b"/Tx BMC\n"),
        (
            b"1 g 0 0 9 9 re f",
            "/Helv 0 Tf",
            b"1 g 0 0 9 9 re f\n/Tx BMC\nq\n0 g\n",
        ),
        (
            b"BT 3 Tr ET /Tx BMC EMC",
            "/Helv 0 Tf 0 g",
            b"BT 3 Tr ET /Tx BMC\nq\n0 Tc\n0 Tw\n100 Tz\n0 Ts\n0 Tr\n",
        ),
        (
            b"2 Tc 1 Tw 50 Tz 3 Ts /Tx BMC EMC",
            "/Helv 0 Tf 0 g",
            b"2 Tc 1 Tw 50 Tz 3 Ts /Tx BMC\nq\n0 Tc\n0 Tw\n100 Tz\n0 Ts\n0 Tr\n",
        ),
        (
            b"1 g BT 3 Tr ET /Tx BMC EMC",
            "/Helv 0 Tf",
            b"1 g BT 3 Tr ET /Tx BMC\nq\n0 Tc\n0 Tw\n100 Tz\n0 Ts\n0 Tr\n0 g\n",
        ),
        (
            b"BT (1 g 3 Tr) Tj ET /Tx BMC EMC",
            "/Helv 0 Tf",
            b"BT (1 g 3 Tr) Tj ET /Tx BMC\n",
        ),
    ],
    ids=[
        "fill-color",
        "own-color",
        "stroke-color",
        "in-other-marked-content",
        "after-section",
        "without-section",
        "rendering-mode",
        "spacing-scaling-and-rise",
        "fill-color-and-rendering-mode",
        "operators-in-string",
    ],
)
@pytest.mark.parametrize("filled", [True, False], ids=["filled", "untouched"])
def test_generated_appearance_resets_kept_state(
    template_filled_stream, content, default_appearance, kept, filled
):
    value = "old" if filled else "Example"
    template = with_drawing(template_filled_stream, "test", content, value)
    template = set_default_appearance(template, "test", default_appearance)

    # the fill color and text state that the kept drawing sets before the
    # section, which neither q nor BT resets, are set back around what qpdf
    # draws, unless the default appearance sets the fill color itself
    output = PdfWrapper(template, generate_appearance_streams=True)
    if filled:
        output.fill({"test": "Example"})
    drawn = get_normal_appearance(output.read(), "test")
    assert drawn is not None

    assert drawn.startswith(kept + b"q\nBT\n")
    wrapped = not kept.endswith(b"/Tx BMC\n")
    section = drawn[: drawn.index(b"EMC", len(kept)) + len(b"EMC")]
    assert section.endswith(b"ET\nQ\nQ\nEMC" if wrapped else b"ET\nQ\nEMC")
    assert b"(Example) Tj" in drawn


@pytest.mark.parametrize(
    ("default_appearance", "category", "name"),
    [
        ("/Helv 0 Tf /CS1 cs 1 0 0 sc", "/ColorSpace", "/CS1"),
        ("/Helv 0 Tf /CS1 CS 1 0 0 SC", "/ColorSpace", "/CS1"),
        ("/Helv 0 Tf /Pattern cs /P#31 scn", "/Pattern", "/P1"),
    ],
    ids=["fill-color-space", "stroke-color-space", "pattern"],
)
@pytest.mark.parametrize("owner", ["form", "appearance", "form-without-appearance"])
def test_generated_appearance_color_resources(
    template_filled_stream, default_appearance, category, name, owner
):
    template = template_filled_stream
    if owner == "appearance":
        template = with_drawing(
            template, "test", b"/Tx BMC EMC", "old", color_resources
        )
    elif owner == "form-without-appearance":
        template = without_appearance(template, "test")
    template = set_default_appearance(
        template,
        "test",
        default_appearance,
        color_resources if owner != "appearance" else None,
    )

    # the color space or pattern the default appearance names is found as
    # the font is, and what qpdf draws names it, with the font, since a
    # viewer such as Poppler then looks for the font only there
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "colored"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        drawing = get_field(pdf, "test").AP.N
        resources = drawing.Resources
        assert b"(colored) Tj" in drawing.read_bytes()
        assert list(resources[category].keys()) == [name]
        assert "/Helv" in resources.Font
        if category == "/ColorSpace":
            assert resources[category][name] == Name.DeviceRGB
        else:
            assert resources[category][name].PatternType == 2


@pytest.mark.parametrize(
    ("resources", "fonts"),
    [(None, ["/Helv"]), (font_resources(), ["/F1", "/Helv"])],
    ids=["without-resources", "with-resources"],
)
def test_generated_appearance_names_font_from_form(
    template_filled_stream, resources, fonts
):
    content = b"0 0 1 rg 0 0 9 9 re f /Tx BMC EMC"
    template = with_drawing(template_filled_stream, "test", content, "old", resources)
    template = set_default_appearance(template, "test", "/Helv 0 Tf 1 1 0 rg")

    # qpdf names the font it finds in /DR only in a resources dictionary, so
    # the drawing has one, and a viewer such as Poppler finds the font
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "Example"}).read()

    with Pdf.open(BytesIO(output)) as pdf:
        drawing = get_field(pdf, "test").AP.N
        assert drawing.read_bytes().startswith(content.split(b"/Tx")[0])
        assert sorted(str(key) for key in drawing.Resources.Font) == fonts


@pytest.mark.parametrize(
    "default_appearance",
    [
        "/Helv 0 Tf /CS9 cs 1 0 0 sc",
        "/Helv 0 Tf /Pattern cs /P9 scn",
        b"/Helv 0 Tf /C#BA cs 1 sc",
    ],
    ids=["color-space-not-found", "pattern-not-found", "name-not-utf-8"],
)
@pytest.mark.parametrize("appearance", [True, False], ids=["drawn", "without"])
def test_generated_appearance_left_to_viewers_without_color_resource(
    template_filled_stream, default_appearance, appearance
):
    template = template_filled_stream
    if not appearance:
        template = without_appearance(template, "test")
    template = set_default_appearance(template, "test", default_appearance)

    # without the color space or pattern the text is drawn in, PDF viewers
    # draw the field from its value instead
    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "colored", "test_2": "other"}).read()

    assert "/AP" not in find_widget(output, "test")
    assert PdfWrapper(output).data["test"] == "colored"
    assert b"(other) Tj" in require_normal_appearance(output, "test_2")
