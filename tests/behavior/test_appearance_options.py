# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pikepdf
import pytest
from fontTools.ttLib import TTFont
from pypdf import PdfReader
from pypdf.generic import ArrayObject, StreamObject

from PyPDFForm import BlankPage, Fields, PdfWrapper
from tests.support.builders import (
    build_button_group,
    change_widgets,
    checkbox_field,
    save,
    set_default_appearance,
    with_option_states,
    with_parent_cycle,
)
from tests.support.checks import find_widget, get_normal_appearance


@pytest.mark.parametrize(
    ("properties", "value", "generated"),
    [
        ({}, "plain text", True),
        ({}, "café naïve", True),
        ({}, "한국어 테스트", False),
        ({"multiline": True}, "one line", True),
        ({"alignment": 0}, "left", True),
        ({"alignment": 1}, "centered", False),
        ({"alignment": 2}, "right", False),
        ({"comb": True, "max_length": 6}, "ABCDEF", False),
        ({"font": "registered"}, "registered font", True),
        ({"font": "registered"}, "Ωmega", True),
        ({"font": "registered"}, "ไทย", False),
        ({"font": "registered"}, "Ω\nline", False),
    ],
    ids=[
        "ascii",
        "winansi",
        "korean",
        "multiline",
        "left",
        "center",
        "right",
        "comb",
        "registered-font",
        "outside-font-encoding",
        "missing-glyphs",
        "single-line-break",
    ],
)
def test_generated_text_appearance_fallback(
    template_stream,
    sample_font_stream,
    properties,
    value,
    generated,
    assert_valid_appearances,
):
    form = PdfWrapper(template_stream, generate_appearance_streams=True)
    form.register_font("registered", sample_font_stream)
    for attribute, setting in properties.items():
        setattr(form.widgets["test"], attribute, setting)

    output = form.fill({"test": value, "test_2": "other"}).read()

    # the generator can't draw it, so PDF viewers draw it from its value
    assert_valid_appearances(output)
    assert ("/AP" in find_widget(output, "test")) is generated
    assert b"(other) Tj" in get_normal_appearance(output, "test_2")


@pytest.mark.parametrize(
    ("options", "index", "value", "shown"),
    [
        (["apple", "grape"], 1, "grape", b"(grape) Tj"),
        ([("apple", "A"), ("grape", "G")], 1, "G", b"(grape) Tj"),
        (["same", ("other display", "same")], 0, "same", b"(same) Tj"),
        (["same", ("other display", "same")], 1, "same", b"(other display) Tj"),
        ([("apple", "A"), ("한국", "K")], 1, "K", None),
    ],
    ids=[
        "same-export",
        "other-export",
        "shared-export-same",
        "shared-export-other",
        "outside-font-encoding",
    ],
)
def test_generated_dropdown_appearance(template_stream, options, index, value, shown):
    form = PdfWrapper(template_stream, generate_appearance_streams=True)
    form.bulk_create_fields(
        [Fields.DropdownField(name="new", page_number=1, x=100, y=300, options=options)]
    )

    # the generator draws the selected option's displayed text, and PDF
    # viewers draw it when its font can't encode the text
    output = form.fill({"new": index}).read()

    assert find_widget(output, "new")["/V"] == value
    if shown is None:
        assert "/AP" not in find_widget(output, "new")
    else:
        assert shown in get_normal_appearance(output, "new")


@pytest.mark.parametrize(
    ("default_appearance", "value", "generated"),
    [
        ("/Missing 0 Tf 0 g", "plain text", True),
        ("/Missing 0 Tf 0 g", "café", False),
    ],
    ids=["ascii", "not-ascii"],
)
def test_generated_appearance_fallback_without_font(
    template_stream, default_appearance, value, generated
):
    # a font that isn't in the resources is drawn in ASCII
    template = set_default_appearance(template_stream, "test", default_appearance)

    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": value}).read()

    assert ("/AP" in find_widget(output, "test")) is generated


def test_generated_appearance_fallback_with_form_alignment(template_stream):
    with pikepdf.Pdf.open(BytesIO(template_stream)) as pdf:
        pdf.Root.AcroForm.Q = 1
        template = save(pdf)

    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "centered"}).read()

    # the fields are centered by the form's default
    assert "/AP" not in find_widget(output, "test")


def test_generated_appearance_fallback_with_parent_cycle(
    template_stream, assert_valid_appearances
):
    template = with_parent_cycle(template_stream, "test")

    output = PdfWrapper(template, generate_appearance_streams=True)
    output = output.fill({"test": "plain"}).read()

    # entries above the field can't be resolved, so it reads as having none
    # and keeps the generated appearance
    assert_valid_appearances(output)
    assert b"(plain) Tj" in get_normal_appearance(output, "test")


@pytest.mark.parametrize("width", [None, 200], ids=["created", "resized"])
def test_generated_appearance_of_created_field(width):
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.bulk_create_fields(
        [Fields.TextField(name="new", page_number=1, x=100, y=600, width=120)]
    )
    if width is not None:
        form.widgets["new"].width = width

    # the AcroForm lists the field before the generator draws it
    output = form.fill({"new": "Hello"}).read()

    assert b"(Hello) Tj" in get_normal_appearance(output, "new")
    widget = find_widget(output, "new")
    bbox, rect = widget["/AP"]["/N"]["/BBox"], widget["/Rect"]
    assert bbox[2] - bbox[0] == rect[2] - rect[0]


def test_fill_after_disabling_need_appearances(pdf_samples, assert_valid_appearances):
    form = PdfWrapper(
        os.path.join(pdf_samples, "sample_template_filled.pdf"),
        generate_appearance_streams=True,
    )
    form.need_appearances = False

    # appearances aren't generated, so the old ones show the old values
    form.widgets["test_2"].font_size = 20
    output = form.fill({"test": "new"}).read()

    assert_valid_appearances(output)
    for key in ("test", "test_2"):
        assert "/AP" not in find_widget(output, key)


@pytest.mark.parametrize(
    "path",
    [
        ["test_fill.pdf"],
        ["dropdown", "test_dropdown_one.pdf"],
        ["dropdown", "test_dropdown_two.pdf"],
    ],
)
@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}],
    ids=["default", "need-appearances"],
)
def test_output_without_invalid_appearances(
    pdf_samples, path, options, assert_valid_appearances
):
    # written by an earlier version, with a value string as /AP
    with open(os.path.join(pdf_samples, *path), "rb") as f:
        template = f.read()
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template, **options)

    assert_valid_appearances(form.read())
    assert_valid_appearances(form.fill({}).read())


@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}],
    ids=["default", "need-appearances"],
)
def test_output_without_stream_as_appearance(
    pdf_samples, options, assert_valid_appearances
):
    # a stream where the appearance dictionary belongs
    with pikepdf.Pdf.open(
        os.path.join(pdf_samples, "sample_template_filled.pdf")
    ) as pdf:
        for annot in pdf.pages[0].Annots:
            if annot.get("/T") == "test":
                annot.AP = annot.AP.N
        template = save(pdf)
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    output = PdfWrapper(template, **options).read()

    assert_valid_appearances(output)
    assert "/AP" not in find_widget(output, "test")


@pytest.mark.parametrize(
    "change",
    [
        lambda annot: setattr(annot, "AP", pikepdf.Dictionary(D=annot.AP.N)),
        lambda annot: setattr(annot.AP, "N", pikepdf.Dictionary(On=annot.AP.N)),
        lambda annot: (
            setattr(
                annot.AP,
                "N",
                pikepdf.Dictionary(On=annot.AP.N, Off=pikepdf.String("Off")),
            ),
            setattr(annot, "AS", pikepdf.Name.On),
        ),
    ],
    ids=["without-normal", "no-state-selected", "state-not-stream"],
)
def test_output_removes_invalid_text_appearance(
    template_filled_stream,
    change,
    assert_valid_appearances,
    assert_widgets_match_output,
):
    # viewers draw the field from its value instead
    template = change_widgets(template_filled_stream, {"test_2": change})
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    assert "/AP" not in find_widget(output, "test_2")
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            lambda annot: setattr(annot.AP, "D", pikepdf.String("D")),
            {"/N": None},
        ),
        (
            lambda annot: setattr(
                annot.AP,
                "R",
                pikepdf.Dictionary(On=annot.AP.N, Off=pikepdf.String("Off")),
            ),
            {"/N": None, "/R": ["/On"]},
        ),
        (
            lambda annot: setattr(
                annot.AP, "D", pikepdf.Dictionary(Off=pikepdf.String("Off"))
            ),
            {"/N": None},
        ),
    ],
    ids=["not-states", "some-states", "no-states-left"],
)
def test_output_removes_invalid_rollover_and_down_states(
    template_filled_stream, change, expected, assert_valid_appearances
):
    # viewers draw the normal appearance instead
    template = change_widgets(template_filled_stream, {"test_2": change})
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    output = PdfWrapper(template).read()

    assert_valid_appearances(output)
    appearance = find_widget(output, "test_2")["/AP"].get_object()
    assert {
        key: (
            None
            if isinstance(value.get_object(), StreamObject)
            else sorted(value.get_object())
        )
        for key, value in appearance.items()
    } == expected


@pytest.mark.parametrize(
    ("state", "value", "expected"),
    [
        (pikepdf.Name("/Missing"), "/Yes", "/Yes"),
        (pikepdf.String("/Yes"), "/Yes", "/Yes"),
        (pikepdf.Name("/Missing"), "/On", "/Off"),
    ],
    ids=["unknown-state", "string-state", "value-without-state"],
)
def test_output_selects_checkbox_state_of_value(
    template_filled_stream,
    state,
    value,
    expected,
    assert_valid_appearances,
    assert_widgets_match_output,
):
    template = change_widgets(
        template_filled_stream,
        {
            "check_2": lambda annot: (
                setattr(annot, "AS", state),
                setattr(annot, "V", pikepdf.Name(value)),
            )
        },
    )
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    assert find_widget(output, "check_2")["/AS"] == expected
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    "value",
    [pikepdf.Name("/b"), pikepdf.String("/b")],
    ids=["name", "string"],
)
def test_output_selects_radio_state_of_value(
    value, assert_valid_appearances, assert_widgets_match_output
):
    # neither option's appearance has the state it names, and the value of
    # their field names the second option's state, as a string too
    group = build_button_group(49152, pikepdf.Name.Off, None, value)
    with pikepdf.Pdf.open(BytesIO(group)) as pdf:
        for annot in pdf.pages[0].Annots:
            annot.AS = pikepdf.Name("/Missing")
        template = save(pdf)
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    assert [
        annot.get_object()["/AS"]
        for annot in PdfReader(BytesIO(output)).pages[0]["/Annots"]
    ] == ["/Off", "/b"]
    assert_widgets_match_output(form)


def test_output_selects_checkbox_state_of_inherited_value(
    template_stream, assert_valid_appearances, assert_widgets_match_output
):
    # the widgets of "check" inherit its value /B, and name states that
    # their appearances don't have
    template = change_widgets(
        checkbox_field(template_stream, ["/A", "/B"], "/B"),
        {"check": lambda annot: setattr(annot, "AS", pikepdf.Name("/Missing"))},
    )
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    assert [
        annot.get_object()["/AS"]
        for page in PdfReader(BytesIO(output)).pages[:2]
        for annot in page["/Annots"]
        if annot.get_object().get("/Parent", {}).get("/T") == "check"
    ] == ["/Off", "/B"]
    assert_widgets_match_output(form)


def test_output_rebuilds_radio_states_from_array(
    assert_valid_appearances, assert_widgets_match_output
):
    # PyPDFForm reads the names in an array /N as states, and a string that
    # spells one counts as that name
    template = with_option_states(
        build_button_group(49152, pikepdf.Name.Off, 1, pikepdf.Name("/b")),
        lambda pdf: pikepdf.Array([pikepdf.Name("/b"), pikepdf.String("/Off")]),
    )
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    appearance = PdfReader(BytesIO(output)).pages[0]["/Annots"][1].get_object()["/AP"]
    assert sorted(appearance["/N"]) == ["/Off", "/b"]
    assert PdfWrapper(output).data == {"group": 1}
    assert_widgets_match_output(form)
    assert PdfWrapper(PdfWrapper(output).fill({"group": 0}).read()).data == {"group": 0}


@pytest.mark.parametrize(
    "states",
    [
        lambda pdf: pikepdf.Array([pdf.make_indirect(pikepdf.Name("/b"))]),
        lambda pdf: pikepdf.Array(
            [pikepdf.Name("/c"), pikepdf.Name("/b"), pikepdf.Name.Off]
        ),
    ],
    ids=["indirect-state", "two-states"],
)
def test_output_keeps_radio_array_that_reads_otherwise(
    states, assert_widgets_match_output
):
    # the radio reader doesn't resolve an indirect state, and fill writes the
    # first state, whose place qpdf doesn't keep in a dictionary
    template = with_option_states(
        build_button_group(49152, pikepdf.Name.Off, 1, pikepdf.Name("/b")), states
    )

    form = PdfWrapper(template)
    output = form.read()

    appearance = PdfReader(BytesIO(output)).pages[0]["/Annots"][1].get_object()["/AP"]
    assert isinstance(appearance["/N"], ArrayObject)
    assert_widgets_match_output(form)


def test_output_keeps_checkbox_array_with_inherited_value(
    template_stream, assert_widgets_match_output
):
    # the checkbox reader reads an inherited value only from a dictionary
    template = change_widgets(
        checkbox_field(template_stream, ["/Yes"], "/Yes"),
        {
            "check": lambda annot: setattr(
                annot.AP, "N", pikepdf.Array([pikepdf.Name.Off, pikepdf.Name.Yes])
            )
        },
    )

    form = PdfWrapper(template)
    output = form.read()

    assert isinstance(find_widget(output, "check")["/AP"]["/N"], ArrayObject)
    assert_widgets_match_output(form)


def test_output_repairs_widget_with_indirect_subtype(
    template_filled_stream, assert_valid_appearances
):
    # PdfWrapper reads a widget whose /Subtype is an indirect /Widget
    with pikepdf.Pdf.open(BytesIO(template_filled_stream)) as pdf:
        widget = next(
            each for each in pdf.pages[1].Annots if each.get("/T") == "test_2"
        )
        widget.Subtype = pdf.make_indirect(pikepdf.Name.Widget)
        widget.AP = pikepdf.Dictionary()
        template = save(pdf)

    form = PdfWrapper(template)
    output = form.read()

    assert "test_2" in form.widgets
    assert_valid_appearances(output)
    assert "/AP" not in find_widget(output, "test_2")


def test_output_keeps_states_shared_with_another_widget(
    assert_valid_appearances, assert_widgets_match_output
):
    # the second option's /N, where its state /b isn't a stream, is also the
    # first option's /R, which loses that state
    group = build_button_group(49152, pikepdf.Name.Off, 1, pikepdf.Name("/b"))
    with pikepdf.Pdf.open(BytesIO(group)) as pdf:
        first, second = pdf.pages[0].Annots
        shared = pdf.make_indirect(
            pikepdf.Dictionary({"/b": pikepdf.String("b"), "/Off": second.AP.N.Off})
        )
        second.AP.N = shared
        first.AP.R = shared
        template = save(pdf)
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    first, second = (
        annot.get_object()["/AP"]
        for annot in PdfReader(BytesIO(output)).pages[0]["/Annots"]
    )
    assert list(first["/R"]) == ["/Off"]
    assert sorted(second["/N"]) == ["/Off", "/b"]
    assert PdfWrapper(output).data == {"group": 1}
    assert_widgets_match_output(form)


def test_output_keeps_appearance_shared_with_annotation(template_filled_stream):
    # a stamp shares the appearance of "test_2", whose /D isn't valid
    with pikepdf.Pdf.open(BytesIO(template_filled_stream)) as pdf:
        page = pdf.pages[1]
        widget = next(each for each in page.Annots if each.get("/T") == "test_2")
        widget.AP = pdf.make_indirect(
            pikepdf.Dictionary(N=widget.AP.N, D=pikepdf.String("D"))
        )
        page.Annots.append(
            pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.Annot,
                    Subtype=pikepdf.Name.Stamp,
                    Rect=[100, 100, 150, 150],
                    AP=widget.AP,
                )
            )
        )
        template = save(pdf)

    output = PdfWrapper(template).read()

    assert sorted(find_widget(output, "test_2")["/AP"]) == ["/N"]
    stamp = PdfReader(BytesIO(output)).pages[1]["/Annots"][-1].get_object()
    assert sorted(stamp["/AP"]) == ["/D", "/N"]


@pytest.mark.parametrize(
    ("value", "state", "expected"),
    [
        ("/On", "/Missing", "/On"),
        ("/Off", "/Missing", "/Off"),
        ("/Yes", "/Off", "/Off"),
    ],
)
def test_output_removes_checkbox_appearance_without_states(
    value,
    state,
    expected,
    template_filled_stream,
    assert_valid_appearances,
    assert_widgets_match_output,
):
    def change(annot):
        annot.AP.N = pikepdf.String("N")
        annot.V = pikepdf.Name(value)
        annot.AS = pikepdf.Name(state)

    template = change_widgets(template_filled_stream, {"check_2": change})
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    widget = find_widget(output, "check_2")
    assert "/AP" not in widget
    assert widget["/V"] == value
    assert widget["/AS"] == expected
    assert_widgets_match_output(form)


def test_generated_appearances_keep_custom_checkbox_state(template_filled_stream):
    # qpdf can replace the widget's value with /Yes during generation.
    def change(annot):
        del annot.AP
        annot.V = pikepdf.Name("/On")
        annot.AS = pikepdf.Name("/Missing")

    template = change_widgets(template_filled_stream, {"check_2": change})
    output = PdfWrapper(template, generate_appearance_streams=True).read()

    for stream in (output, PdfWrapper(output).read()):
        widget = find_widget(stream, "check_2")
        assert widget["/AS"] == widget["/V"] == "/On"


@pytest.mark.parametrize("generate", [False, True])
def test_output_keeps_checkbox_state_without_appearance_or_own_value(
    template_stream, generate, assert_widgets_match_output
):
    def change(annot):
        del annot.AP
        annot.AS = pikepdf.Name("/Missing")

    template = change_widgets(
        checkbox_field(template_stream, ["/On"], "/On"), {"check": change}
    )
    form = PdfWrapper(template, generate_appearance_streams=generate)
    widget = find_widget(form.read(), "check")

    assert "/V" not in widget
    assert widget["/AS"] == "/Missing"
    assert_widgets_match_output(form)


@pytest.mark.parametrize("state", ["/Yes", "/Off"])
def test_output_replaces_checkbox_state_that_is_not_a_stream(
    template_filled_stream, state, assert_valid_appearances, assert_widgets_match_output
):
    # the state keeps its name, the checkbox's export value or /Off, so the
    # output fills as the PDF did
    template = change_widgets(
        template_filled_stream,
        {"check_2": lambda annot: annot.AP.N.__setitem__(state, pikepdf.String(""))},
    )
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    appearance = find_widget(output, "check_2")["/AP"]["/N"][state].get_object()
    assert appearance.get_data() == b""
    widget = form.widgets["check_2"]
    assert [float(each) for each in appearance["/BBox"]] == pytest.approx(
        [0, 0, widget.width, widget.height]
    )
    assert_widgets_match_output(form)
    for value, expected in ((True, "/Yes"), (False, "/Off")):
        filled = PdfWrapper(output).fill({"check_2": value}).read()
        assert find_widget(filled, "check_2")["/AS"] == expected


def test_output_removes_appearance_of_button_without_state(
    template_filled_stream, assert_valid_appearances, assert_widgets_match_output
):
    # PyPDFForm reads no checkbox without an appearance state (/AS)
    template = change_widgets(
        template_filled_stream,
        {"check_2": lambda annot: delattr(annot, "AS")},
    )
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    form = PdfWrapper(template)
    output = form.read()

    assert_valid_appearances(output)
    assert "/AP" not in find_widget(output, "check_2")
    assert "check_2" not in form.widgets
    assert_widgets_match_output(form)


def test_generate_appearance_streams_fill(
    template_stream, data_dict, assert_valid_appearances
):
    obj = PdfWrapper(template_stream, generate_appearance_streams=True).fill(
        data_dict,
    )

    # a second read of the same wrapper also has valid appearances
    obj.read()
    assert_valid_appearances(obj.read())


def test_generate_appearance_streams_fill_sejda_complex(
    sejda_template_complex, sejda_complex_data, assert_valid_appearances
):
    obj = PdfWrapper(sejda_template_complex, generate_appearance_streams=True).fill(
        sejda_complex_data,
    )

    # a second read of the same wrapper also has valid appearances
    obj.read()
    assert_valid_appearances(obj.read())


def test_generate_appearance_streams_dropdown_two(
    sample_template_with_dropdown, assert_valid_appearances
):
    obj = PdfWrapper(
        sample_template_with_dropdown, generate_appearance_streams=True
    ).fill(
        {
            "test_1": "test_1",
            "test_2": "test_2",
            "test_3": "test_3",
            "check_1": True,
            "check_2": True,
            "check_3": True,
            "radio_1": 1,
            "dropdown_1": 1,
        },
    )

    # a second read of the same wrapper also has valid appearances
    obj.read()
    assert_valid_appearances(obj.read())


def test_generate_appearance_streams_issue_613(pdf_samples, assert_valid_appearances):
    obj = PdfWrapper(
        os.path.join(pdf_samples, "scenario", "issues", "613.pdf"),
        generate_appearance_streams=True,
    ).fill(
        {
            "301 Full name": "John Smith",
            "301 Address Street": "1234 road number 6",
        },
    )

    # a second read of the same wrapper also has valid appearances
    obj.read()
    assert_valid_appearances(obj.read())


@pytest.mark.parametrize("multiline", [True, False])
def test_registered_unicode_appearance(sample_font_stream, multiline):
    # Exercise Thai code points without redistributing the reporter's font.
    ttf = TTFont(BytesIO(sample_font_stream))
    for table in ttf["cmap"].tables:
        if table.isUnicode():
            table.cmap[ord("ก")] = "A"
    font = BytesIO()
    ttf.save(font)
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.register_font("custom", font.getvalue())
    form.bulk_create_fields(
        [
            Fields.TextField(
                "date",
                1,
                50,
                100,
                font="custom",
                width=40,
                height=50,
                font_size=12,
                multiline=multiline,
            )
        ]
    )
    text = "กAก" if multiline else "กAกAกAก"
    output = form.fill({"date": text}).read()
    reopened = PdfWrapper(output, generate_appearance_streams=True).read()
    assert get_normal_appearance(reopened, "date") == get_normal_appearance(
        output, "date"
    )
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        widget = pdf.pages[0].Annots[0]
        assert str(widget.V) == text
        appearance = widget.AP.N
        font_name = str(widget.DA).split()[0]
        composite = appearance.Resources.Font.Uni1
        assert composite.Subtype == "/Type0"
        assert composite.Encoding == "/Identity-H"
        assert b"<0001> <0e01>" in composite.ToUnicode.read_bytes()
        assert b"<0002> <0041>" in composite.ToUnicode.read_bytes()
        descendant = composite.DescendantFonts[0]
        assert (
            descendant.FontDescriptor.objgen
            == pdf.Root.AcroForm.DR.Font[font_name].FontDescriptor.objgen
        )
        assert (
            descendant.CIDToGIDMap.read_bytes()
            == b"\0\0" + ttf.getGlyphID("A").to_bytes(2, "big") * 2
        )
        operators = pikepdf.parse_content_stream(appearance)
        codes = b"".join(bytes(args[0]) for args, op in operators if str(op) == "Tj")
        assert codes == b"".join(b"\0\1" if c == "ก" else b"\0\2" for c in text)
        size = next(args[1] for args, op in operators if str(op) == "Tf")
        if multiline:
            assert size == 12
        else:
            assert 0 < size < 12


@pytest.mark.parametrize("options", [{}, {"need_appearances": True}])
def test_registered_unicode_without_generation(
    template_stream, sample_font_stream, options
):
    form = PdfWrapper(template_stream, **options).register_font(
        "custom", sample_font_stream
    )
    form.widgets["test"].font = "custom"
    output = form.fill({"test": "Ωmega"}).read()
    assert "/AP" not in find_widget(output, "test")
