from functools import partial
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, NullObject

from PyPDFForm import PdfWrapper
from PyPDFForm._lib.appearance.generation.drawing import COMBO
from PyPDFForm._lib.core.constants import COMB, MULTILINE, PASSWORD, READ_ONLY, REQUIRED
from PyPDFForm._lib.model.widgets.radio import Radio
from PyPDFForm._lib.operations.style.fields import update_field_readonly
from PyPDFForm._lib.pdf.fields.types import RADIO
from tests.support.builders import (
    NO_EXPORT_FLAG,
    OTHER_FLAG,
    edit_pdf,
    get_field,
    nest_fields,
    page_annotations,
    save,
    set_parent_entry,
    with_drawing,
    with_flagged_kid_widget,
    with_parent_cycle,
)
from tests.support.checks import (
    find_widget,
    get_kid_flags,
    get_nested_entries,
    get_normal_appearance,
    require_normal_appearance,
)

FLAG_PROPERTIES = [
    ("readonly", READ_ONLY),
    ("required", REQUIRED),
    ("multiline", MULTILINE),
    ("comb", COMB),
]

# a field whose kid widget has flags of its own, but whose own flags can't
# be read, since a cycle comes before any; flags that aren't a number can't
# be opened, as test_reject_field_flags_that_are_not_a_number checks
UNREADABLE_FIELD_FLAGS = partial(with_parent_cycle, name="test", own_kid=True)
CYCLE_MESSAGE = "the /Parent chain of the field has a cycle"


@pytest.mark.parametrize("use_full_widget_name", [False, True])
@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
@pytest.mark.parametrize(
    ("holders", "is_set"),
    [
        ((), False),
        (("outer",), False),
        (("outer",), True),
        (("outer", "inner"), False),
        (("outer", "inner"), True),
        (("outer", "inner", "test"), False),
        (("outer", "inner", "test"), True),
    ],
    ids=[
        "none",
        "grandparent-unset",
        "grandparent-set",
        "parent-unset",
        "parent-set",
        "widget-unset",
        "widget-set",
    ],
)
def test_change_inherited_field_flag(
    template_stream,
    holders,
    is_set,
    name,
    flag,
    use_full_widget_name,
    assert_widgets_match_output,
):
    # each holder has flags; the lowest one has the flag set if is_set, and the
    # ones above it the other way, so the lowest one takes precedence
    flags = {
        holder: OTHER_FLAG | (flag if (holder == holders[-1]) == is_set else 0)
        for holder in holders
    }
    # "test_2" inherits from "inner" and "outer" only
    shared = is_set if holders[-1:] != ("test",) else not is_set
    stream = nest_fields(template_stream, flags, "/Ff")
    obj = PdfWrapper(stream, use_full_widget_name=use_full_widget_name)
    key, other = (
        ("outer.inner.test", "outer.inner.test_2")
        if use_full_widget_name
        else ("test", "test_2")
    )
    assert getattr(obj.widgets[key], name) is is_set
    assert getattr(obj.widgets[other], name) is shared

    setattr(obj.widgets[key], name, not is_set)
    result = obj.read()

    # only the widget's own field changes, keeping the flags it inherited;
    # fields shared with "test_2" don't
    inherited = OTHER_FLAG if holders else 0
    assert get_nested_entries(result, "/Ff") == {
        "test": OTHER_FLAG if is_set else flag | inherited,
        "test_2": None,
        "inner": flags.get("inner"),
        "outer": flags.get("outer"),
        "/AcroForm": None,
    }
    reopened = PdfWrapper(result, use_full_widget_name=use_full_widget_name)
    assert getattr(reopened.widgets[key], name) is not is_set
    assert getattr(reopened.widgets[other], name) is shared
    assert_widgets_match_output(obj)


@pytest.mark.parametrize("own", [False, True], ids=["field", "widget"])
def test_change_field_flag_of_kid_widget(
    sample_template_with_full_key, own, assert_widgets_match_output
):
    # the widget of "Date mois" has no name, so its parent is the field,
    # which is read-only, and the widget has the same flags of its own or none
    stream = set_parent_entry(
        sample_template_with_full_key, "Date mois", "/Ff", OTHER_FLAG | READ_ONLY
    )
    with Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get("/Annots", []):
                if "/Parent" in annot and str(annot.Parent.get("/T")) == "Date mois":
                    if own:
                        annot.Ff = OTHER_FLAG | READ_ONLY
                    elif "/Ff" in annot:
                        del annot["/Ff"]
        stream = save(pdf)

    obj = PdfWrapper(stream)
    assert obj.widgets["Date mois"].readonly
    obj.widgets["Date mois"].readonly = False
    widget = find_widget(obj.read(), "Date mois")

    # the field's flags change, and the widget's when it has its own
    assert widget.get("/Ff") == (OTHER_FLAG if own else None)
    assert widget["/Parent"].get_object()["/Ff"] == OTHER_FLAG
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
@pytest.mark.parametrize("value", [True, False], ids=["set", "unset"])
@pytest.mark.parametrize("holder", ["test", "inner"], ids=["field", "parent"])
@pytest.mark.parametrize("differs", ["both", "field", "widget"])
def test_change_field_flag_of_widget_with_own_flags(
    template_stream, differs, holder, value, name, flag, assert_widgets_match_output
):
    # "test" gets a kid widget with flags of its own; the field has flags of
    # its own too, or inherits them from "inner", which "test_2" shares, and
    # each has another bit than the other. The flag starts the other way from
    # "value" in both of them, or only in the field or the widget, so a
    # widget that reads as cleared can still have a field to clear
    before = 0 if value else flag
    field_before = before if differs in ("both", "field") else flag ^ before
    widget_before = before if differs in ("both", "widget") else flag ^ before
    stream = with_flagged_kid_widget(
        nest_fields(template_stream, {holder: OTHER_FLAG | field_before}, "/Ff"),
        "test",
        NO_EXPORT_FLAG | widget_before,
    )
    obj = PdfWrapper(stream, use_full_widget_name=True)
    setattr(obj.widgets["outer.inner.test"], name, value)
    result = obj.read()

    # the field, which PDF viewers read, and the widget both change, each
    # keeping its other bits; "inner" and "test_2" don't
    after = flag if value else 0
    widget = find_widget(result, "test")
    field = widget["/Parent"].get_object()
    assert widget["/Ff"] == NO_EXPORT_FLAG | after
    assert field["/Ff"] == OTHER_FLAG | after
    assert field["/Parent"].get_object().get("/Ff") == (
        OTHER_FLAG | field_before if holder == "inner" else None
    )
    assert find_widget(result, "test_2").get("/Ff") is None
    fields = PdfReader(BytesIO(result)).get_fields() or {}
    assert fields["outer.inner.test"]["/Ff"] == OTHER_FLAG | after
    reopened = PdfWrapper(result, use_full_widget_name=True).widgets
    assert getattr(reopened["outer.inner.test"], name) is value
    assert getattr(reopened["outer.inner.test_2"], name) is (
        holder == "inner" and bool(field_before)
    )
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
@pytest.mark.parametrize("holder", ["test", "inner"], ids=["field", "parent"])
@pytest.mark.parametrize(
    ("field_has", "widget_has"),
    [(True, False), (False, True), (True, True)],
    ids=["field", "widget", "both"],
)
def test_read_field_flags_of_widget_with_own_flags(
    template_stream,
    field_has,
    widget_has,
    holder,
    name,
    flag,
    assert_widgets_match_output,
):
    # "test" gets a kid widget with flags of its own; the field has flags of
    # its own too, or inherits them from "inner", and each has another bit
    # than the other. Only the field's are read, as pypdf, Poppler and PDFium
    # read them, though qpdf and MuPDF read the widget's first
    stream = with_flagged_kid_widget(
        nest_fields(
            template_stream, {holder: OTHER_FLAG | (flag if field_has else 0)}, "/Ff"
        ),
        "test",
        NO_EXPORT_FLAG | (flag if widget_has else 0),
    )
    obj = PdfWrapper(stream, use_full_widget_name=True)

    assert getattr(obj.widgets["outer.inner.test"], name) is field_has
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    ("field_has", "widget_has"), [(True, False), (False, True)], ids=["field", "widget"]
)
@pytest.mark.parametrize(
    ("flag", "value"),
    [(MULTILINE, "first\nsecond"), (COMB, "abc"), (PASSWORD, "secret")],
    ids=["multiline", "comb", "password"],
)
def test_generated_appearance_of_widget_with_own_flags(
    template_stream, flag, value, field_has, widget_has
):
    # "test" has an appearance with a value to empty, and a kid widget with
    # field flags of its own, which differ from the field's; it is drawn as
    # the field would be without the widget's flags
    def set_flags(pdf):
        get_field(pdf, "test").Ff = flag if field_has else 0

    template = with_drawing(
        template_stream,
        "test",
        b"0 0 1 1 re S /Tx BMC BT /Helv 9 Tf 2 4 Td (test) Tj ET EMC",
        "test",
    )
    merged = edit_pdf(template, set_flags)
    split = with_flagged_kid_widget(
        template,
        "test",
        flag if widget_has else 0,
        field_flags=flag if field_has else 0,
    )
    merged_result, split_result = (
        PdfWrapper(each, generate_appearance_streams=True).fill({"test": value}).read()
        for each in (merged, split)
    )

    appearance = get_normal_appearance(split_result, "test")
    assert appearance == get_normal_appearance(merged_result, "test")
    # a password field's appearance is removed, so the viewer draws the mask,
    # and a comb field's too, since qpdf can't space the letters; a multiline
    # field is drawn on two lines
    assert (appearance is None) is (field_has and flag in (PASSWORD, COMB))
    if field_has and flag == MULTILINE:
        drawn = require_normal_appearance(split_result, "test")
        assert b"(first) Tj" in drawn
        assert b"(second) Tj" in drawn


@pytest.mark.parametrize("selected", [None, 1], ids=["unselected", "selected"])
@pytest.mark.parametrize(
    "content",
    [
        (
            b"0 0 150 60 re S /Tx BMC BT /Helv 12 Tf 2 45 Td (one) Tj"
            b" 0 -15 Td (two) Tj 0 -15 Td (three) Tj ET EMC"
        ),
        b"BT /Helv 12 Tf 2 45 Td (one) Tj ET",
    ],
    ids=["section", "no-section"],
)
def test_generated_appearance_of_dropdown_with_own_widget_flags(
    template_stream, content, selected
):
    # "test" is a combo box whose appearance shows options, with a variable
    # text section to empty or without one, and whose kid widget has field
    # flags of its own, without the Combo flag of its field
    def make_dropdown(pdf):
        field = get_field(pdf, "test")
        field.FT = Name.Ch
        field.Ff = COMBO
        field.Opt = Array(["one", "two", "three"])
        field.Rect = Array([50, 700, 200, 760])
        field.AP.N.BBox = Array([0, 0, 150, 60])
        field.AP.N.Resources = pdf.Root.AcroForm.DR
        field.DA = "/Helv 12 Tf 0 g"
        del field.V

    merged = edit_pdf(with_drawing(template_stream, "test", content, ""), make_dropdown)
    outputs = []
    for template in (merged, with_flagged_kid_widget(merged, "test", 0)):
        obj = PdfWrapper(template, generate_appearance_streams=True)
        if selected is not None:
            obj.fill({"test": selected})
        outputs.append(obj.read())

    # it is drawn as the merged combo box is, with only its selected option,
    # not as a list box, and both dictionaries keep their flags
    appearance = get_normal_appearance(outputs[1], "test")
    assert appearance == get_normal_appearance(outputs[0], "test")
    assert [
        option
        for option in (b"one", b"two", b"three")
        if b"(" + option + b")" in (appearance or b"")
    ] == ([b"two"] if selected == 1 else [])
    assert get_kid_flags(outputs[1], "test") == (COMBO, 0)


@pytest.mark.parametrize("generate", [False, True], ids=["default", "generated"])
@pytest.mark.parametrize(("name", "flag"), [("multiline", MULTILINE), ("comb", COMB)])
def test_clear_field_flag_of_widget_with_own_flags_refreshes_appearance(
    template_filled_stream, name, flag, generate, assert_valid_appearances
):
    # "test" has an appearance, and a kid widget with field flags of its own:
    # only its field has the flag, which PyPDFForm reads, or only the widget,
    # which qpdf and MuPDF read first, so the appearance can show it, or both
    before = get_normal_appearance(template_filled_stream, "test")
    results = []
    for field_flags, widget_flags in ((flag, 0), (0, flag), (flag, flag)):
        stream = with_flagged_kid_widget(
            template_filled_stream, "test", widget_flags, field_flags=field_flags
        )
        obj = PdfWrapper(stream, generate_appearance_streams=generate)
        setattr(obj.widgets["test"], name, False)
        result = obj.read()
        assert get_kid_flags(result, "test") == (0, 0)
        assert_valid_appearances(result)
        results.append(get_normal_appearance(result, "test"))

    # each way, the old appearance is removed, or drawn again without the
    # flag when appearance streams are generated
    assert before is not None
    assert results == [results[0]] * 3
    assert (results[0] is None) is not generate
    assert results[0] != before


@pytest.mark.parametrize("generate", [False, True], ids=["default", "generated"])
def test_restyle_widget_whose_own_flags_are_not_a_number(
    template_filled_stream, generate
):
    # the field's flags are read, and the widget's own, which aren't a
    # number, can't change, so a change of how the field is drawn still works
    stream = with_flagged_kid_widget(
        template_filled_stream, "test", String("x"), field_flags=0
    )
    obj = PdfWrapper(stream, generate_appearance_streams=generate)
    assert obj.widgets["test"].multiline is False
    obj.widgets["test"].font_size = 20
    result = obj.read()

    assert PdfWrapper(result).widgets["test"].font_size == 20
    assert get_kid_flags(result, "test") == (0, "x")
    assert (get_normal_appearance(result, "test") is None) is not generate


@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
def test_change_field_flag_of_widget_whose_own_flags_are_not_a_number(
    template_stream, name, flag
):
    # the PDF opens, since only the field's flags are read, but a change
    # writes the widget's own flags too, which can't be read
    obj = PdfWrapper(
        with_flagged_kid_widget(template_stream, "test", String("x"), field_flags=flag)
    )
    assert getattr(obj.widgets["test"], name) is True
    original = obj.read()
    setattr(obj.widgets["test"], name, False)

    with pytest.raises(
        ValueError, match="Cannot read the field flags: /Ff .* is not a number"
    ):
        obj.read()

    assert getattr(obj.widgets["test"], name) is True
    assert obj.read() == original


@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
def test_change_field_flag_of_unnamed_field_keeps_shared_parent(
    template_stream, name, flag, assert_widgets_match_output
):
    # "test" loses its name and gets a kid widget with flags of its own, so
    # a lookup from the field would go on to "inner", which "test_2" shares
    stream = with_flagged_kid_widget(
        nest_fields(template_stream, {"inner": OTHER_FLAG}, "/Ff"),
        "test",
        0,
        unnamed=True,
    )
    obj = PdfWrapper(stream, use_full_widget_name=True)
    setattr(obj.widgets[""], name, True)
    result = obj.read()

    # the field gets a copy of the bits it inherits, with the flag
    inner = find_widget(result, "test_2")["/Parent"].get_object()
    (field,) = (
        kid for kid in (each.get_object() for each in inner["/Kids"]) if "/T" not in kid
    )
    assert field["/Ff"] == OTHER_FLAG | flag
    assert field["/Kids"][0].get_object()["/Ff"] == flag
    assert field["/Parent"].get_object()["/Ff"] == OTHER_FLAG
    reopened = PdfWrapper(result, use_full_widget_name=True).widgets
    assert getattr(reopened[""], name) is True
    assert getattr(reopened["outer.inner.test_2"], name) is False
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
def test_change_field_flag_of_widget_with_own_flags_that_field_cannot_read(
    template_stream, name, flag
):
    # the field's flags, which change too, can't be read, since a cycle comes
    # before any, so they read as none, whatever the widget's own flags say
    stream = with_flagged_kid_widget(
        UNREADABLE_FIELD_FLAGS(template_stream), "test", flag
    )
    obj = PdfWrapper(stream)
    assert getattr(obj.widgets["test"], name) is False
    original = obj.read()
    setattr(obj.widgets["test"], name, True)

    with pytest.raises(ValueError, match=CYCLE_MESSAGE):
        obj.read()

    assert getattr(obj.widgets["test"], name) is False
    assert not obj.widgets["test"].hooks_to_trigger
    assert obj.read() == original


def test_fill_readonly_of_widget_with_own_flags_that_field_cannot_read(
    template_stream,
):
    obj = PdfWrapper(
        with_flagged_kid_widget(UNREADABLE_FIELD_FLAGS(template_stream), "test", 0)
    )
    original = obj.read()

    with pytest.raises(ValueError, match=CYCLE_MESSAGE):
        obj.fill({"test": "foo", "test_2": "bar"}, readonly=True)

    assert obj.read() == original
    assert obj.widgets["test"].value is None
    assert obj.widgets["test_2"].value is None
    assert obj.widgets["test_2"].readonly is False


@pytest.mark.parametrize(("name", "flag"), FLAG_PROPERTIES)
def test_change_field_flag_with_parent_cycle(
    template_stream, name, flag, assert_widgets_match_output
):
    obj = PdfWrapper(with_parent_cycle(template_stream, "test"))
    # the cycle is reached before any flags, which read as unset
    assert getattr(obj.widgets["test"], name) is False
    original = obj.read()
    # applied before the failing change, and discarded with it
    obj.widgets["test"].alignment = 2
    setattr(obj.widgets["test"], name, True)

    with pytest.raises(ValueError, match="the /Parent chain of the field has a cycle"):
        obj.read()

    assert obj.widgets["test"].alignment is None
    assert getattr(obj.widgets["test"], name) is False
    assert not obj.widgets["test"].hooks_to_trigger
    assert obj.read() == original
    assert_widgets_match_output(obj)

    # the field's own flags are found before the cycle
    with Pdf.open(BytesIO(original)) as pdf:
        get_field(pdf, "test").Ff = flag
        obj = PdfWrapper(save(pdf))
    assert getattr(obj.widgets["test"], name) is True
    setattr(obj.widgets["test"], name, False)

    assert find_widget(obj.read(), "test")["/Ff"] == 0


def test_fill_readonly_with_parent_cycle(template_stream):
    obj = PdfWrapper(with_parent_cycle(template_stream, "test"))
    original = obj.read()

    with pytest.raises(ValueError, match="the /Parent chain of the field has a cycle"):
        obj.fill({"test": "foo", "test_2": "bar"}, readonly=True)

    assert obj.read() == original
    assert obj.widgets["test"].value is None
    assert obj.widgets["test_2"].value is None
    assert obj.widgets["test_2"].readonly is False


def test_change_flag_of_widget_that_is_its_own_parent(template_stream):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        field = get_field(pdf, "test")
        field.Parent = field
        stream = save(pdf)

    # the cycle is reached before any flags, which read as unset
    obj = PdfWrapper(stream)
    original = obj.read()
    assert obj.widgets["test"].readonly is False
    obj.widgets["test"].readonly = True

    with pytest.raises(ValueError, match="the /Parent chain of the field has a cycle"):
        obj.read()
    assert obj.widgets["test"].readonly is False
    assert obj.read() == original


@pytest.mark.parametrize("kid", [False, True], ids=["merged", "kid-with-flags"])
@pytest.mark.parametrize("holder", ["test", "outer"])
@pytest.mark.parametrize(
    "value",
    [String(""), Array([]), Dictionary({}), True],
    ids=["string", "array", "dictionary", "boolean"],
)
def test_reject_field_flags_that_are_not_a_number(template_stream, value, holder, kid):
    # on the field, or on a field above its parent; the field's widget is
    # merged with it, or a kid with flags of its own, which aren't read
    stream = nest_fields(template_stream, {holder: value}, "/Ff")
    if kid:
        stream = with_flagged_kid_widget(stream, "test", 0)
    message = "Cannot read the field flags: /Ff .* is not a number"

    # they aren't read as no flags; "test" comes before "test_2", which
    # shares "outer"
    with pytest.raises(ValueError, match=f"^Field 'test': {message}"):
        PdfWrapper(stream)

    # nor overwritten by a change
    widget = find_widget(stream, "test")
    chain = [widget, widget["/Parent"], widget["/Parent"]["/Parent"]]
    before = [repr(each.get("/Ff")) for each in chain]
    with pytest.raises(ValueError, match=message):
        update_field_readonly(widget, True)
    assert [repr(each.get("/Ff")) for each in chain] == before


def test_change_null_field_flags(template_stream, assert_widgets_match_output):
    writer = PdfWriter(BytesIO(template_stream))
    for annot in page_annotations(writer.pages[0]):
        annot = annot.get_object()
        if annot.get("/T") == "test":
            annot[NameObject("/Ff")] = NullObject()
    with BytesIO() as f:
        writer.write(f)
        stream = f.getvalue()

    # a null /Ff is absent, so the field has no flags
    obj = PdfWrapper(stream)
    assert obj.widgets["test"].readonly is False
    obj.widgets["test"].readonly = True

    assert find_widget(obj.read(), "test")["/Ff"] == READ_ONLY
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    ("name", "flag"), [("readonly", READ_ONLY), ("required", REQUIRED)]
)
@pytest.mark.parametrize("selected", [None, 0, 1])
def test_change_flag_of_radio_group_with_inherited_radio_flag(
    template_with_radiobutton_stream, name, flag, selected, assert_widgets_match_output
):
    # "radio_1" is a kid of "outer", which sets its radio flag, and its /DV is
    # /Off, as a checkbox's can be
    with Pdf.open(BytesIO(template_with_radiobutton_stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        radio = get_field(pdf, "radio_1")
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), "/Kids": Array([radio]), "/Ff": RADIO})
        )
        radio.Parent = outer
        del radio["/Ff"]
        radio.DV = Name.Off
        if selected is not None:
            radio.V = Name(f"/{selected}")
            radio.Kids[selected].AS = Name(f"/{selected}")
        pdf.Root.AcroForm.Fields = Array(
            [field for field in fields if field != radio] + [outer]
        )
        stream = save(pdf)

    obj = PdfWrapper(stream)
    assert isinstance(obj.widgets["radio_1"], Radio)
    assert obj.widgets["radio_1"].value == selected
    setattr(obj.widgets["radio_1"], name, True)
    result = obj.read()

    # the flag change keeps the widget a radio group with the same value
    reopened = PdfWrapper(result).widgets["radio_1"]
    assert isinstance(reopened, Radio)
    assert reopened.value == selected
    assert getattr(reopened, name) is True
    # the inherited radio flag is copied to the field's own flags
    field = find_widget(result, "radio_1")["/Parent"].get_object()
    assert field["/Ff"] == RADIO | flag
    assert field["/Parent"].get_object()["/Ff"] == RADIO
    assert_widgets_match_output(obj)


@pytest.mark.parametrize("local", [0, 1], ids=["first", "last"])
def test_radio_option_with_own_field_flags(
    template_with_radiobutton_stream, local, assert_widgets_match_output
):
    # one option of "radio_1" has flags of its own, without the radio flag that
    # its field sets, and the field's /DV is /Off, as a checkbox's can be
    with Pdf.open(BytesIO(template_with_radiobutton_stream)) as pdf:
        radio = get_field(pdf, "radio_1")
        radio.DV = Name.Off
        radio.Kids[local].Ff = READ_ONLY
        stream = save(pdf)

    # every option is classified by its field's flags, whichever comes first
    obj = PdfWrapper(stream)
    assert isinstance(obj.widgets["radio_1"], Radio)
    assert obj.widgets["radio_1"].number_of_options == 2

    obj.widgets["radio_1"].required = True
    reopened = PdfWrapper(obj.read()).widgets["radio_1"]
    assert isinstance(reopened, Radio)
    assert reopened.number_of_options == 2
    assert_widgets_match_output(obj)
