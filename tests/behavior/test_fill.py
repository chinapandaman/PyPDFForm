import os
from copy import deepcopy
from io import BytesIO
from unittest.mock import patch

import pytest
from jsonschema import ValidationError, validate
from pikepdf import Array, Dictionary, Name, Pdf, String
from PIL import UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from PyPDFForm import BlankPage, Fields, PdfWrapper, UnsupportedFeatureError
from PyPDFForm._lib.backends.pypdf import adapter as pypdf_adapter
from PyPDFForm._lib.pdf.fields.keys import get_widget_key
from tests.support.builders import (
    change_widgets,
    check_without_off_state,
    checkbox_field,
    drawing_images,
    drawing_signatures,
    move_states_into_stream,
)
from tests.support.checks import (
    assert_annotation_graph,
    assert_error_category,
    find_widget,
    get_normal_appearance,
    page_contents,
    record_reads_and_writes,
)

# changes to a checkbox or radio button after which its appearance (/AP) has
# no state that checks or selects it
WITHOUT_ON_STATE = {
    "no-appearance": lambda annot: delattr(annot, "AP"),
    "string-appearance": lambda annot: setattr(annot, "AP", String("AP")),
    "stream-appearance": lambda annot: setattr(annot, "AP", annot.AP.N.Off),
    # pypdf's streams are dictionaries too, but output removes it
    "stream-appearance-with-states": move_states_into_stream,
    "no-normal": lambda annot: delattr(annot.AP, "N"),
    "string": lambda annot: setattr(annot.AP, "N", String("N")),
    "number": lambda annot: setattr(annot.AP, "N", 5),
    "stream": lambda annot: setattr(annot.AP, "N", annot.AP.N.Off),
    "off-only": lambda annot: setattr(annot.AP, "N", Dictionary(Off=annot.AP.N.Off)),
    # an indirect reference, a number, and a string that doesn't spell a name
    "array-without-name": lambda annot: setattr(
        annot.AP, "N", Array([Name.Off, annot.AP.N.Off, 1, String("Yes")])
    ),
}

APPEARANCE_MODES = {
    "default": {},
    "need-appearances": {"need_appearances": True},
    "generated": {"generate_appearance_streams": True},
}


def test_fill_readonly_then_editable(template_stream, data_dict):
    obj = PdfWrapper(template_stream).fill(data_dict, readonly=True)
    obj.widgets["test_2"].readonly = False
    obj.widgets["check_3"].readonly = False

    assert len(obj.read()) == len(obj.read())
    assert obj.read() == obj.read()


@pytest.mark.parametrize(
    ("filename", "name", "spanning_pages"),
    [
        ("sample_template_with_radio_button.pdf", "radio_1", True),
        ("sample_template_sejda.pdf", "purchase_option", False),
    ],
)
def test_radio_group_selection(
    pdf_samples, filename, name, spanning_pages, assert_round_trip
):
    with Pdf.open(os.path.join(pdf_samples, filename)) as pdf:
        group = next(field for field in pdf.Root.AcroForm.Fields if name == field.T)
        children = list(group.Kids)
        if spanning_pages:
            # Reverse page traversal order without changing /Kids or /Opt order.
            moved = children.pop(0)
            pdf.pages[0].Annots = [
                annot for annot in pdf.pages[0].Annots if annot.objgen != moved.objgen
            ]
            pdf.pages[1].Annots.append(moved)
            moved.P = pdf.pages[1].obj
            children.append(moved)
        states = [
            next(key for key in child.AP.N if key != "/Off") for child in children
        ]
        exports = [str(value) for value in group.get("/Opt", [])]
        # Start with an existing selection, independently of PdfWrapper.fill.
        group.V = Name(states[0])
        for index, child in enumerate(children):
            child.AS = Name(states[0] if index == 0 else "/Off")
        stream = BytesIO()
        pdf.save(stream)

    form = PdfWrapper(stream.getvalue())
    assert form.widgets[name].value == 0
    for reopen in (False, True):
        for index in (1, 0):
            form.fill({name: index})
            result = form.read()
            with Pdf.open(BytesIO(result)) as pdf:
                group = next(
                    field for field in pdf.Root.AcroForm.Fields if name == field.T
                )
                assert states[index] == group.V
                assert [str(child.AS) for child in group.Kids] == [
                    states[index] if states[index] in child.AP.N else "/Off"
                    for child in group.Kids
                ]
                assert [str(value) for value in group.get("/Opt", [])] == exports
            assert_round_trip(form, {name: index})
            if reopen:
                form = PdfWrapper(result)


@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize(
    "change", WITHOUT_ON_STATE.values(), ids=WITHOUT_ON_STATE.keys()
)
def test_fill_checkbox_without_on_state(
    template_filled_stream,
    change,
    value,
    assert_valid_appearances,
    assert_widgets_match_output,
):
    # viewers draw the checkbox from its value, so its output fills again
    form = PdfWrapper(change_widgets(template_filled_stream, {"check_2": change}))
    output = form.fill({"check_2": value}).read()

    state = "/Yes" if value else "/Off"
    widget = find_widget(output, "check_2")
    assert (widget["/AS"], widget["/V"]) == (state, state)
    assert "/AP" not in widget
    assert_valid_appearances(output)
    assert_widgets_match_output(form)
    refilled = PdfWrapper(output).fill({"check_2": not value}).read()
    assert find_widget(refilled, "check_2")["/V"] == ("/Off" if value else "/Yes")


def test_fill_checkbox_without_on_state_keeps_its_value(template_filled_stream):
    def change(annot):
        annot.AP.N = String("N")
        annot.V = annot.AS = Name("/On")

    form = PdfWrapper(change_widgets(template_filled_stream, {"check_2": change}))
    output = form.fill({"check_2": True}).read()

    widget = find_widget(output, "check_2")
    assert (widget["/AS"], widget["/V"]) == ("/On", "/On")
    assert form.data["check_2"] is True


@pytest.mark.parametrize(
    "options", APPEARANCE_MODES.values(), ids=APPEARANCE_MODES.keys()
)
@pytest.mark.parametrize(
    ("before", "value", "state"),
    [("/Off", True, "/Yes"), ("/On", True, "/On"), ("/On", False, "/Off")],
)
def test_fill_separate_checkbox_widget_without_on_state(
    template_stream, options, before, value, state, assert_widgets_match_output
):
    # The widget and its field must still agree after reopening, even when
    # qpdf would have replaced the widget's custom value with /Yes.
    template = change_widgets(
        checkbox_field(template_stream, ["/Yes"], before),
        {"check": lambda annot: delattr(annot, "AP")},
    )
    form = PdfWrapper(template, **options)
    output = form.fill({"check": value}).read()

    for stream in (output, PdfWrapper(output).read()):
        widget = find_widget(stream, "check")
        assert widget["/AS"] == widget["/V"] == widget["/Parent"]["/V"] == state
    fields = PdfReader(BytesIO(output)).get_fields()
    assert fields is not None
    assert fields["check"]["/V"] == state
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    "options", APPEARANCE_MODES.values(), ids=APPEARANCE_MODES.keys()
)
@pytest.mark.parametrize("separate", [False, True], ids=["own-field", "separate"])
def test_uncheck_checkbox_without_off_state(
    template_stream,
    separate,
    options,
    assert_valid_appearances,
    assert_widgets_match_output,
):
    # many PDFs found online have no /Off state, so viewers draw no appearance
    # and read the value of the field the widget belongs to
    if separate:
        template_stream = checkbox_field(template_stream, ["/Custom"], "/Custom")
    template = change_widgets(template_stream, {"check": check_without_off_state})
    form = PdfWrapper(template, **options)
    output = form.fill({"check": False}).read()

    widget = find_widget(output, "check")
    field = widget["/Parent"].get_object() if separate else widget
    assert (widget["/AS"], widget["/V"], field["/V"]) == ("/Off", "/Off", "/Off")
    fields = PdfReader(BytesIO(output)).get_fields()
    assert fields is not None
    assert fields["check"]["/V"] == "/Off"
    assert list(widget["/AP"]["/N"]) == ["/Custom"]
    assert_valid_appearances(output)
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    "change", WITHOUT_ON_STATE.values(), ids=WITHOUT_ON_STATE.keys()
)
def test_fill_radio_option_without_on_state(
    template_with_radiobutton_stream, change, assert_widgets_match_output
):
    # the option has no export value to select, so nothing changes
    template = change_widgets(
        template_with_radiobutton_stream,
        {"radio_1": lambda annot: change(annot) if "/1" in annot.AP.N else None},
    )
    form = PdfWrapper(template).fill({"radio_1": 0})
    stream = form.read()
    data = form.data

    with pytest.raises(UnsupportedFeatureError) as error:
        form.fill({"test": "changed", "check": True, "radio_1": 1})

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        "Radio field 'radio_1': Cannot select option 1: its normal appearance "
        "(/N) has no on state."
    )
    assert form.data == data
    assert form.read() == stream
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    ("states", "value", "selected"),
    [
        ([Name.Off, String("Yes")], String("Yes"), False),
        ([Name.Off, Name("/a"), Name("/1")], Name("/1"), True),
        ([Name.Off, String("/1")], Name("/1"), True),
    ],
    ids=["string-without-name", "second-on-state", "string-spelling-name"],
)
def test_radio_reads_on_states_that_fill_selects(
    template_with_radiobutton_stream, states, value, selected
):
    # an option reads as selected only when filling can select it again, so
    # filling another field keeps the selection
    def change(annot):
        if "/1" in annot.AP.N:
            annot.AP.N = Array(states)
            annot.Parent.V = value

    form = PdfWrapper(
        change_widgets(template_with_radiobutton_stream, {"radio_1": change})
    )
    expected = 1 if selected else None

    assert form.data["radio_1"] == expected
    form.fill({"test": "changed"})
    assert PdfWrapper(form.read()).data["radio_1"] == expected


def test_choice_indices(sample_template_with_dropdown, assert_round_trip):
    for field_name, count in (("dropdown_1", 4), ("radio_1", 3)):
        for index in (0, count - 1):
            form = PdfWrapper(sample_template_with_dropdown)
            widget = form.widgets[field_name]
            validate({field_name: index}, form.schema)
            with patch.object(
                widget,
                "validate_choice_index",
                wraps=widget.validate_choice_index,
            ) as validation:
                form.fill({field_name: index})
                assert validation.call_count == 1
                validation.reset_mock()
                widget.value = index
                assert validation.call_count == 1

            assert form.widgets[field_name] is widget
            assert_round_trip(form, {field_name: index})
            annotations = [
                reference.get_object()
                for page in PdfReader(BytesIO(form.read())).pages
                for reference in page.get("/Annots", [])
                if get_widget_key(reference.get_object(), False) == field_name
            ]
            assert annotations
            if field_name == "dropdown_1":
                choices = form.widgets[field_name].choices
                assert choices is not None
                assert annotations[0]["/V"] == choices[index]
                assert annotations[0]["/I"] == [index]
            else:
                assert len(annotations) == count
                selected = annotations[index]
                assert selected["/AS"] != "/Off"
                assert selected["/Parent"]["/V"] == selected["/AS"]
                assert all(
                    annotation["/AS"] == "/Off"
                    for i, annotation in enumerate(annotations)
                    if i != index
                )

    form = PdfWrapper(sample_template_with_dropdown)
    widget = form.widgets["dropdown_1"]
    widget.choices = []
    widget.value = None
    validate({"dropdown_1": "new option"}, form.schema)
    form.fill({"dropdown_1": "new option"})
    assert widget.choices == ("new option",)
    assert widget.value == 0


@pytest.mark.parametrize(("field_name", "count"), [("dropdown_1", 4), ("radio_1", 3)])
@pytest.mark.parametrize("empty", [False, True])
def test_invalid_choice_indices(
    sample_template_with_dropdown, field_name, count, empty
):
    option_count = 0 if empty else count
    form = PdfWrapper(sample_template_with_dropdown).fill({field_name: count - 1})
    widget = form.widgets[field_name]
    if empty:
        if field_name == "dropdown_1":
            widget.choices = []
            widget.value = None
        else:
            # as if the PDF held no selection, which None would put back
            widget.number_of_options = 0
            widget.read_value(None)
    stream = form.read()
    original_state = deepcopy(
        {key: value.__dict__ for key, value in form.widgets.items()}
    )
    # None leaves the value as it is, even without options
    validate({field_name: None}, form.schema)
    for index in (-999, -1, option_count, option_count + 999):
        with pytest.raises(ValidationError):
            validate({field_name: index}, form.schema)
        with pytest.raises(ValueError, match="Choice index"):
            widget.value = index
        with pytest.raises(ValueError, match="Choice index"):
            form.fill(
                {
                    "test_1": "must not change",
                    "dropdown_1": "must not append",
                    field_name: index,
                },
                readonly=True,
            )

        assert {
            key: value.__dict__ for key, value in form.widgets.items()
        } == original_state
        assert form.read() == stream


@pytest.mark.parametrize("option_count", [1, 0])
def test_stale_choice_indices(sample_template_with_dropdown, option_count):
    # new dropdown choices clear a selection they don't have, as
    # test_ppf_2155_dropdown_selection_follows_new_choices checks, so only a
    # radio group can keep an index outside its options
    form = PdfWrapper(sample_template_with_dropdown).fill(
        {"radio_1": 2, "test_1": "original"}
    )
    widget = form.widgets["radio_1"]
    widget.number_of_options = option_count
    form.widgets["test_1"].x = 123
    stream = vars(form)["_stream"]
    original_state = deepcopy(
        {key: value.__dict__ for key, value in form.widgets.items()}
    )

    with pytest.raises(ValidationError):
        validate({"radio_1": widget.value}, form.schema)
    with pytest.raises(ValueError, match="Choice index"):
        form.fill({"test_1": "must not change"}, readonly=True)

    assert {
        key: value.__dict__ for key, value in form.widgets.items()
    } == original_state
    assert vars(form)["_stream"] == stream
    if option_count:
        form.fill({"radio_1": 0})
        assert widget.value == 0
    else:
        # None leaves the selection as it is, which stays outside the options
        with pytest.raises(ValueError, match="Choice index"):
            form.fill({"radio_1": None})


def test_dropdown_display_and_export_values(assert_round_trip):
    def get_field(output):
        return PdfReader(BytesIO(output)).pages[0]["/Annots"][0].get_object()

    form = PdfWrapper(BlankPage()).bulk_create_fields(
        [Fields.DropdownField("choice", 1, 20, 20, options=["Apple", "Banana"])]
    )
    widget = form.widgets["choice"]
    widget.choices = [("Pear", "P"), ("Grape", "G"), ("Grape", "R")]
    opt = [["P", "Pear"], ["G", "Grape"], ["R", "Grape"]]

    # by index, displayed text, and export value
    for selection, index in ((1, 1), ("Pear", 0), ("G", 1), ("R", 2)):
        output = form.fill({"choice": selection}).read()
        field = get_field(output)
        assert [list(each) for each in field["/Opt"]] == opt
        assert field["/V"] == opt[index][0]
        assert field["/I"] == [index]
        assert_round_trip(form, {"choice": index})
        assert PdfWrapper(output).widgets["choice"].choices == (
            ("Pear", "P"),
            ("Grape", "G"),
            ("Grape", "R"),
        )

    # displayed text shared by options with different export values
    stream = form.read()
    with pytest.raises(ValidationError):
        validate({"choice": "Grape"}, form.schema)
    with pytest.raises(ValueError, match="use an option index"):
        form.fill({"choice": "Grape"})
    assert widget.value == 2
    assert form.read() == stream

    # a new value is appended without dropping export values
    output = PdfWrapper(stream).fill({"choice": "Cherry"}).read()
    field = get_field(output)
    assert [list(each) for each in field["/Opt"]] == opt + [["Cherry", "Cherry"]]
    assert field["/V"] == "Cherry"
    assert PdfWrapper(output).data == {"choice": 3}

    # indirect /V, /I, and /I element choose among options sharing an export value
    widget.choices = [("Apple", "X"), ("X", "X")]
    writer = PdfWriter(clone_from=PdfReader(BytesIO(form.fill({"choice": 1}).read())))
    field = writer.pages[0]["/Annots"][0].get_object()
    field[NameObject("/V")] = pypdf_adapter.add_object(writer, TextStringObject("X"))
    field[NameObject("/I")] = pypdf_adapter.add_object(
        writer, ArrayObject([pypdf_adapter.add_object(writer, NumberObject(1))])
    )
    stream = BytesIO()
    writer.write(stream)
    reopened = PdfWrapper(stream.getvalue())
    assert reopened.data == {"choice": 1}
    # unchanged, so it isn't written again and keeps its indirect element
    indices = get_field(reopened.fill({}).read())["/I"]
    assert [each.get_object() for each in indices] == [1]


def test_schema(sample_template_with_dropdown):
    obj = PdfWrapper(sample_template_with_dropdown)

    for key, value in obj.schema["properties"].items():
        if key == "dropdown_1":
            for each in value["anyOf"]:
                if each["type"] == "integer":
                    assert each["maximum"] == 3

    assert obj.sample_data["dropdown_1"] == 3


def test_dropdown_not_specified(sample_template_with_dropdown):
    assert (
        PdfWrapper(sample_template_with_dropdown)
        .fill(
            {
                "test_1": "test_1",
                "test_2": "test_2",
                "test_3": "test_3",
                "check_1": True,
                "check_2": True,
                "check_3": True,
                "radio_1": 1,
            }
        )
        .read()
    )


def test_failed_fill_restores_dropdown(
    sample_template_with_dropdown, assert_widgets_match_output
):
    obj = PdfWrapper(sample_template_with_dropdown)
    original = obj.read()
    data = obj.data
    choices = obj.widgets["dropdown_1"].choices

    with (
        patch("PyPDFForm._lib.wrapper.fill.fill", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        obj.fill({"test_1": "test_1", "dropdown_1": "new choice"})

    assert obj.data == data
    assert obj.widgets["dropdown_1"].choices == choices
    assert not any(widget.hooks_to_trigger for widget in obj.widgets.values())
    assert obj.read() == original
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    "options", [{}, {"need_appearances": True}], ids=["default", "need-appearances"]
)
def test_fill_removes_stale_appearances(
    sample_template_with_dropdown, options, assert_valid_appearances
):
    # text fields and a dropdown with values and appearances
    filled = (
        PdfWrapper(sample_template_with_dropdown, generate_appearance_streams=True)
        .fill({"test_1": "one", "test_2": "two", "dropdown_1": 1})
        .read()
    )

    output = PdfWrapper(filled, **options).fill({"test_1": "new", "dropdown_1": 0})
    output = output.read()

    assert_valid_appearances(output)
    for key in ("test_1", "dropdown_1"):
        assert "/AP" not in find_widget(output, key)
    # a field that isn't filled keeps its value and appearance
    assert get_normal_appearance(output, "test_2") == get_normal_appearance(
        filled, "test_2"
    )
    assert PdfWrapper(output).data["test_2"] == "two"


def test_fill_writes_supplied_and_changed_values(sample_template_with_dropdown):
    filled = (
        PdfWrapper(sample_template_with_dropdown, generate_appearance_streams=True)
        .fill({"test_1": "one", "test_2": "two", "dropdown_1": 1})
        .read()
    )
    form = PdfWrapper(filled)

    # supplied with the value the PDF holds, and assigned without filling
    form.widgets["test_2"].value = "assigned"
    output = form.fill({"test_1": "one"}).read()

    for key in ("test_1", "test_2"):
        assert "/AP" not in find_widget(output, key)
    assert "/AP" in find_widget(output, "dropdown_1")
    assert PdfWrapper(output).data["test_2"] == "assigned"

    # the PDF now holds these values, so filling again doesn't write them
    output = form.fill({}).read()
    assert "/AP" in find_widget(output, "dropdown_1")
    assert PdfWrapper(output).data == form.data

    # new choices keep the selected option at its new index
    form.widgets["dropdown_1"].choices = ["bar", "x"]
    widget = find_widget(form.fill({}).read(), "dropdown_1")
    assert widget["/V"] == "bar"
    assert widget["/I"] == [0]

    # and clear it when they don't have it, so filling writes nothing
    form.widgets["dropdown_1"].choices = ["x", "y", "z"]
    widget = find_widget(form.fill({}).read(), "dropdown_1")
    assert "/V" not in widget
    assert "/I" not in widget
    assert form.data["dropdown_1"] is None


def test_fill_preserves_unrelated_annotations(
    annotated_form, image_samples, assert_catalog_fields, assert_annotations_preserved
):
    form = annotated_form
    full_names = form.use_full_widget_name
    key = "group.first" if full_names else "first"
    text_key = "group.text" if full_names else "text"
    original_widgets = form.widgets.copy()
    expected_keys = set(original_widgets) - {key}
    image = os.path.join(image_samples, "sample_signature.png")
    original = form.read()
    form.widgets[key].draw_on_page = True

    assert form.fill({key: image}) is form

    assert set(form.widgets) == expected_keys
    assert (
        set(form.data)
        == set(form.schema["properties"])
        == set(form.sample_data)
        == expected_keys
    )
    assert all(form.widgets[name] is original_widgets[name] for name in expected_keys)
    assert form.widgets[text_key].value == "retained value"
    stream = form.read()
    assert_annotation_graph(stream, expected_keys, full_names, assert_catalog_fields)
    # Filling also rewrites the text field that keeps its value.
    assert_annotations_preserved(original, stream, changed={key, text_key})
    reader = PdfReader(BytesIO(stream))
    assert len(reader.pages[0].images) == 1
    assert not reader.pages[1].images
    contents = reader.pages[0].get_contents()
    assert contents is not None
    content = contents.get_data()
    assert b" Do" in content

    # Later ordinary fills must neither redraw the consumed image nor discard styles.
    form.widgets[text_key].tooltip = "retained style"
    form.fill({text_key: "later value"})
    reopened = PdfWrapper(form.read(), use_full_widget_name=full_names)
    assert reopened.widgets[text_key].value == "later value"
    assert reopened.widgets[text_key].tooltip == "retained style"
    contents = PdfReader(BytesIO(form.read())).pages[0].get_contents()
    assert contents is not None
    assert contents.get_data() == content
    stream = form.read()
    assert_annotation_graph(stream, expected_keys, full_names, assert_catalog_fields)

    # an image field shows the image in its widget, which stays
    image_key = "group.image" if full_names else "image"
    form.fill({image_key: image})
    assert set(form.widgets) == expected_keys
    assert_annotation_graph(
        form.read(), expected_keys, full_names, assert_catalog_fields
    )
    assert_annotations_preserved(stream, form.read(), changed={image_key})
    contents = PdfReader(BytesIO(form.read())).pages[0].get_contents()
    assert contents is not None
    assert contents.get_data() == content

    # with draw_on_page, it is drawn and removed too
    form.widgets[image_key].draw_on_page = True
    form.fill({image_key: image})
    expected_keys.remove(image_key)
    assert set(form.widgets) == expected_keys
    assert_annotation_graph(
        form.read(), expected_keys, full_names, assert_catalog_fields
    )
    assert_annotations_preserved(stream, form.read(), changed={image_key})
    contents = PdfReader(BytesIO(form.read())).pages[0].get_contents()
    assert contents is not None
    assert contents.get_data().count(b" Do") == 2


@pytest.mark.parametrize("annotated_form", [True], indirect=True, ids=["full-names"])
@pytest.mark.parametrize(
    ("image", "error"),
    [
        (b"invalid image", UnidentifiedImageError),
        ("missing_image.png", FileNotFoundError),
    ],
)
def test_failed_image_fill_preserves_annotations(
    annotated_form,
    image_samples,
    image,
    error,
    assert_catalog_fields,
    assert_widgets_match_output,
):
    form = annotated_form
    form.widgets["group.first"].draw_on_page = True
    original = form.read()
    original_widgets = form.widgets.copy()
    original_data = form.data

    with pytest.raises(error):
        form.fill(
            {
                "group.first": os.path.join(image_samples, "sample_signature.png"),
                "group.image": image
                if isinstance(image, bytes)
                else os.path.join(image_samples, image),
            }
        )

    assert form.widgets == original_widgets
    # the valid signature filled before the failure is not kept either
    assert form.data == original_data
    assert form.read() == original
    assert_widgets_match_output(form)
    assert_annotation_graph(
        form.read(),
        set(original_widgets),
        form.use_full_widget_name,
        assert_catalog_fields,
    )


def test_fill_removes_empty_signature_field_tree(image_samples, assert_catalog_fields):
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    annotation = writer.add_annotation(
        0,
        {
            "/Subtype": "/Widget",
            "/FT": "/Sig",
            "/Rect": [40, 100, 200, 150],
        },
    )
    root = annotation.indirect_reference
    assert root is not None
    # A separate named field owns an unnamed widget, under an emptyable group.
    for name in ("signature", "group"):
        parent = pypdf_adapter.add_object(
            writer,
            DictionaryObject(
                {
                    NameObject("/T"): TextStringObject(name),
                    NameObject("/Kids"): ArrayObject([root]),
                }
            ),
        )
        child = root.get_object()
        assert isinstance(child, DictionaryObject)
        child[NameObject("/Parent")] = parent
        root = parent
    writer.root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): ArrayObject([root])}
    )
    stream = BytesIO()
    writer.write(stream)
    form = drawing_signatures(PdfWrapper(stream.getvalue(), use_full_widget_name=True))
    form.fill({"group.signature": os.path.join(image_samples, "sample_signature.png")})

    assert form.widgets == {}
    reader = PdfReader(BytesIO(form.read()))
    assert not reader.pages[0]["/Annots"]
    assert_catalog_fields(form.read(), [])
    assert PdfWrapper(form.read()).widgets == {}
    assert len(reader.pages[0].images) == 1


def test_signature_schema(pdf_samples):
    obj = PdfWrapper(
        os.path.join(pdf_samples, "signature", "sample_template_with_signature.pdf")
    )

    assert obj.widgets["signature"].schema_definition == {"type": ["string", "null"]}


def test_signature_sample_value(pdf_samples):
    obj = PdfWrapper(
        os.path.join(pdf_samples, "signature", "sample_template_with_signature.pdf")
    )

    # a digital ID, which fills the field by default, or an image to draw
    assert obj.widgets["signature"].sample_value == os.path.expanduser(
        "~/Downloads/sample_digital_id.p12"
    )
    obj.widgets["signature"].draw_on_page = True
    assert obj.widgets["signature"].sample_value == os.path.expanduser(
        "~/Downloads/sample_image.jpg"
    )


@pytest.mark.parametrize(
    ("template", "key", "preserve"),
    [
        (
            os.path.join("signature", "sample_template_with_signature_overlap.pdf"),
            "signature",
            False,
        ),
        ("sample_template_with_image_field.pdf", "image_1", True),
    ],
)
def test_rename_keeps_preserve_aspect_ratio(
    pdf_samples, image_samples, template, key, preserve
):
    path = os.path.join(pdf_samples, template)
    image = os.path.join(image_samples, "sample_image.jpg")
    renamed, same, different = (
        drawing_signatures(drawing_images(PdfWrapper(path))) for _ in range(3)
    )
    # preserve differs from the field's default
    for form, setting in (
        (renamed, preserve),
        (same, preserve),
        (different, not preserve),
    ):
        form.widgets[key].preserve_aspect_ratio = setting

    renamed.update_widget_key(key, "renamed").commit_widget_key_updates()
    assert renamed.widgets["renamed"].preserve_aspect_ratio is preserve
    # and draw_on_page, which drawing_images and drawing_signatures set
    assert renamed.widgets["renamed"].draw_on_page is True
    assert not renamed.widgets["renamed"].hooks_to_trigger

    renamed.fill({"renamed": image})
    same.fill({key: image})
    different.fill({key: image})
    # the image is drawn as without renaming, and the setting changes it
    assert page_contents(renamed) == page_contents(same)
    assert page_contents(renamed) != page_contents(different)


def test_fill_batches_styles(
    monkeypatch, template_stream, sample_font_stream, assert_widgets_match_output
):
    form = PdfWrapper(template_stream)
    form.register_font("custom", sample_font_stream)
    widget = form.widgets["test"]
    widget.font = "custom"
    widget.font_size = 17
    widget.font_color = (1, 0, 0)
    before = vars(form)["_stream"]
    hooks = widget.hooks_to_trigger.copy()

    with (
        patch.object(PdfWriter, "write", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        form.fill({"test": "filled"})

    assert vars(form)["_stream"] == before
    assert form.widgets["test"] is widget
    assert widget.hooks_to_trigger == hooks
    assert widget.value is None
    assert widget.font == "custom"

    counts = record_reads_and_writes(monkeypatch, before)
    form.fill({"test": "filled"})
    assert counts["writes"] == 1
    assert form.widgets["test"] is widget
    assert not widget.hooks_to_trigger
    assert widget.value == "filled"
    assert widget.font_size == 17
    assert widget.font_color == (1, 0, 0)
    assert_widgets_match_output(form)


def test_fill_style_with_new_choice(
    sample_template_with_dropdown, assert_widgets_match_output
):
    form = PdfWrapper(sample_template_with_dropdown)
    form.widgets["test_1"].font_size = 17
    form.fill({"dropdown_1": "new choice"})
    # Check what fill committed before read() can run any leftover hooks.
    dropdown = form.widgets["dropdown_1"]
    assert not dropdown.hooks_to_trigger
    stored = PdfWrapper(vars(form)["_stream"]).widgets["dropdown_1"]
    assert stored.choices
    assert stored.choices == dropdown.choices
    assert stored.choices[-1] == "new choice"
    assert stored.value == len(stored.choices) - 1
    assert_widgets_match_output(form)


@pytest.mark.parametrize("failure", ["apply_widget_hooks", "build_widgets"])
def test_fill_discards_invalid_styles(template_stream, failure):
    form = PdfWrapper(template_stream)
    widget = form.widgets["test"]
    before = vars(form)["_stream"]
    original = widget.font, widget.font_size
    widget.font = "/Helv"
    widget.font_size = 17

    with (
        patch(f"PyPDFForm._lib.wrapper.staging.{failure}", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        form.fill({"test": "filled"})

    assert vars(form)["_stream"] == before
    assert form.widgets["test"] is widget
    assert not widget.hooks_to_trigger
    assert (widget.font, widget.font_size) == original
    assert widget.value is None
    assert PdfWrapper(form.fill({"test": "retry"}).read()).data["test"] == "retry"
