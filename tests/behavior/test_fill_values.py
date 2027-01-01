import os
from io import BytesIO, StringIO

import pytest
from jsonschema import validate
from pikepdf import Pdf, String
from PIL import UnidentifiedImageError

from PyPDFForm import InvalidInputError, PdfWrapper
from PyPDFForm._lib.core.rules.properties import is_finite_number
from tests.support.builders import (
    get_field,
    save,
    under_parents,
    with_field_entry,
    without_field_entry,
)
from tests.support.checks import assert_error_category, get_option_states

TEXT = "Text field 'test' value"
LAST_NAME = "Text field 'LastName' value"

REJECTED_VALUES = [
    # a text field takes a string, or a finite integer or float
    (
        "template_stream",
        "test",
        True,
        TypeError,
        f"{TEXT} must be a string, integer, or float, not bool.",
    ),
    (
        "template_stream",
        "test",
        b"x",
        TypeError,
        f"{TEXT} must be a string, integer, or float, not bytes.",
    ),
    (
        "template_stream",
        "test",
        ["a"],
        TypeError,
        f"{TEXT} must be a string, integer, or float, not list.",
    ),
    (
        "template_stream",
        "test",
        float("nan"),
        ValueError,
        f"{TEXT} must be finite, not nan.",
    ),
    (
        "template_stream",
        "test",
        10**400,
        ValueError,
        f"{TEXT} must be finite, not an integer too large for a float.",
    ),
    # a checkbox takes True or False only
    (
        "template_stream",
        "check",
        "yes",
        TypeError,
        "Checkbox field 'check' value must be True or False, not str.",
    ),
    (
        "template_stream",
        "check",
        1,
        TypeError,
        "Checkbox field 'check' value must be True or False, not int.",
    ),
    (
        "template_stream",
        "check",
        2.0,
        TypeError,
        "Checkbox field 'check' value must be True or False, not float.",
    ),
    # a radio group takes the index of an option
    (
        "template_with_radiobutton_stream",
        "radio_1",
        1.0,
        TypeError,
        "Radio field 'radio_1' value must be an integer, not float.",
    ),
    (
        "template_with_radiobutton_stream",
        "radio_1",
        "1",
        TypeError,
        "Radio field 'radio_1' value must be an integer, not str.",
    ),
    (
        "template_with_radiobutton_stream",
        "radio_1",
        True,
        TypeError,
        "Radio field 'radio_1' value must be an integer, not bool.",
    ),
    # a dropdown takes the index of an option or a string
    (
        "sample_template_with_dropdown",
        "dropdown_1",
        1.0,
        TypeError,
        "Dropdown field 'dropdown_1' value must be an integer or a string, not float.",
    ),
    (
        "sample_template_with_dropdown",
        "dropdown_1",
        True,
        TypeError,
        "Dropdown field 'dropdown_1' value must be an integer or a string, not bool.",
    ),
    (
        "sample_template_with_dropdown",
        "dropdown_1",
        b"foo",
        TypeError,
        "Dropdown field 'dropdown_1' value must be an integer or a string, not bytes.",
    ),
    # with a maximum length, the text can't be longer, and a number is an integer
    (
        "sample_template_with_max_length_text_field",
        "LastName",
        "X" * 9,
        ValueError,
        f"{LAST_NAME} must have at most 8 characters, not 9.",
    ),
    (
        "sample_template_with_max_length_text_field",
        "LastName",
        123456789,
        ValueError,
        f"{LAST_NAME} must have at most 8 characters, not 9.",
    ),
    (
        "sample_template_with_max_length_text_field",
        "LastName",
        -12345678,
        ValueError,
        f"{LAST_NAME} must have at most 8 characters, not 9.",
    ),
    (
        "sample_template_with_max_length_text_field",
        "LastName",
        1.5,
        TypeError,
        (
            f"{LAST_NAME} must be a string or an integer, "
            "since the field has a maximum length, not float."
        ),
    ),
    (
        "sample_template_with_comb_text_field",
        "LastName",
        "X" * 10,
        ValueError,
        f"{LAST_NAME} must have at most 7 characters, not 10.",
    ),
    (
        "sample_template_with_paragraph_max_length",
        "paragraph",
        "Lorem ipsum dolor sit amet, consectetur adipiscing elit",
        ValueError,
        "Text field 'paragraph' value must have at most 30 characters, not 55.",
    ),
    # an image takes bytes, a path, or a readable object
    (
        "sample_template_with_image_field",
        "image_1",
        5,
        TypeError,
        (
            "Image field 'image_1' value must be bytes, a file path, "
            "or a readable file object, not int."
        ),
    ),
]


@pytest.mark.parametrize(
    ("template", "key", "value", "builtin", "message"), REJECTED_VALUES
)
def test_reject_value(request, template, key, value, builtin, message):
    obj = PdfWrapper(request.getfixturevalue(template))
    data = obj.data
    output = obj.read()
    # a valid value comes first, and is filled neither
    other = [
        each
        for each, widget in obj.widgets.items()
        if each != key and type(widget).__name__ == "Text"
    ]
    supplied = {**({other[0]: "valid"} if other else {}), key: value}

    with pytest.raises(InvalidInputError) as error:
        obj.fill(supplied)

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == message
    assert obj.data == data
    assert obj.read() == output

    # assigning the value checks it too
    with pytest.raises(InvalidInputError) as error:
        obj.widgets[key].value = value

    assert str(error.value) == message
    assert obj.data == data


@pytest.mark.parametrize(
    ("key", "shown"),
    [(None, "None"), ("None", "'None'"), ("it's", '"it\'s"')],
    ids=["unnamed", "named-none", "quote"],
)
def test_errors_write_keys_as_python_does(template_stream, key, shown):
    # without full names, "test" has no name, so it is keyed None; "test_2" is
    # named "None", and "test_3" "it's", which is in double quotes, so that a
    # key with a quote can't read as several keys
    stream = without_field_entry(template_stream, "test", "/T")
    stream = with_field_entry(stream, "test_2", "/T", "None")
    obj = PdfWrapper(with_field_entry(stream, "test_3", "/T", "it's"))

    with pytest.raises(InvalidInputError) as filling:
        obj.fill({key: []})
    with pytest.raises(InvalidInputError) as setting:
        obj.widgets[key].max_length = "x"

    assert str(filling.value) == (
        f"Text field {shown} value must be a string, integer, or float, not list."
    )
    assert str(setting.value) == (
        f"Text field {shown} property 'max_length' must be an integer, not str."
    )


@pytest.mark.parametrize(
    ("template", "key", "value", "expected"),
    [
        ("template_stream", "test", "text", "text"),
        ("template_stream", "test", 100, "100"),
        ("template_stream", "test", -2.5, "-2.5"),
        ("template_stream", "check", True, True),
        ("template_with_radiobutton_stream", "radio_1", 1, 1),
        ("sample_template_with_dropdown", "dropdown_1", 0, 0),
        ("sample_template_with_dropdown", "dropdown_1", "bar", 1),
        ("sample_template_with_max_length_text_field", "LastName", "X" * 8, "X" * 8),
        (
            "sample_template_with_max_length_text_field",
            "LastName",
            99999999,
            "99999999",
        ),
        (
            "sample_template_with_max_length_text_field",
            "LastName",
            -9999999,
            "-9999999",
        ),
        ("sample_template_with_comb_text_field", "LastName", "X" * 7, "X" * 7),
    ],
)
def test_accept_value(request, template, key, value, expected):
    obj = PdfWrapper(request.getfixturevalue(template))

    # the schema, which is made from the same rules, accepts it too
    validate(instance={key: value}, schema=obj.schema)
    obj.fill({key: value})

    assert PdfWrapper(obj.read()).data[key] == expected


@pytest.mark.parametrize(
    ("max_length", "minimum", "maximum"),
    [(1, 0, 9), (3, -99, 999), (309, -(10**308 - 1), 10**309 - 1)],
    ids=["1", "3", "309"],
)
def test_text_schema_integer_bounds(template_stream, max_length, minimum, maximum):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].max_length = max_length

    assert obj.schema["properties"]["test"] == {
        "anyOf": [
            {"type": "string", "maxLength": max_length},
            {"type": "integer", "minimum": minimum, "maximum": maximum},
            {"type": "null"},
        ]
    }
    # an integer too large for a float isn't finite, whatever its length
    for value in (minimum, maximum):
        if is_finite_number(value):
            obj.widgets["test"].value = value
    for value in (minimum - 1, maximum + 1):
        with pytest.raises(InvalidInputError):
            obj.widgets["test"].value = value


def test_text_schema_long_max_length(template_stream):
    # every integer a float can hold fits, so the schema doesn't bound them
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].max_length = 310

    assert obj.schema["properties"]["test"]["anyOf"][1] == {"type": "integer"}
    obj.widgets["test"].value = -(10**308)


def _with_text_value(stream, value):
    # the text field "LastName" holds a value of its own, written as given
    with Pdf.open(BytesIO(stream)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == "LastName":
                field.V = value

        return save(pdf)


@pytest.mark.parametrize("value", [String("X" * 20), String(b"\xff\xfe")])
def test_values_read_from_pdf_are_not_checked(
    sample_template_with_max_length_text_field, value
):
    # a value longer than the maximum length, or a byte string, opens and
    # stays when another field is filled
    obj = PdfWrapper(
        _with_text_value(sample_template_with_max_length_text_field, value)
    )
    read = obj.widgets["LastName"].value

    obj.fill({"FirstName": "John"})

    assert obj.widgets["LastName"].value == read
    assert PdfWrapper(obj.read()).data["FirstName"] == "John"


def test_reject_fill_arguments(template_stream):
    obj = PdfWrapper(template_stream)

    with pytest.raises(InvalidInputError) as error:
        obj.fill([("test", "a")])
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        "fill argument 'data' must be a dictionary or other mapping, not list."
    )

    with pytest.raises(InvalidInputError) as error:
        obj.fill({"test": "a"}, readonly="no")
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        "fill argument 'readonly' must be True or False, not str."
    )
    assert obj.widgets["test"].value is None
    assert not obj.widgets["test"].readonly


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize("preserve_aspect_ratio", [True, False])
@pytest.mark.parametrize(
    ("image", "original", "message"),
    [
        ("missing.png", FileNotFoundError, "No such file or directory"),
        (b"not an image", UnidentifiedImageError, "cannot identify image file"),
        # its size can be read, and it failed when drawn, without the field
        (None, OSError, "image file is truncated"),
    ],
    ids=["missing", "not_an_image", "truncated"],
)
def test_reject_unreadable_image(
    sample_template_with_image_field,
    image_samples,
    tmp_path,
    image,
    original,
    message,
    preserve_aspect_ratio,
    draw_on_page,
):
    obj = PdfWrapper(sample_template_with_image_field)
    obj.widgets["image_1"].preserve_aspect_ratio = preserve_aspect_ratio
    obj.widgets["image_1"].draw_on_page = draw_on_page
    output = obj.read()
    value = _image_value(image, image_samples, tmp_path)

    with pytest.raises(InvalidInputError) as error:
        obj.fill({"test": "valid", "image_1": value})

    # categorized, and still the error the image raised, which is its cause
    assert_error_category(error.value, InvalidInputError, OSError)
    assert isinstance(error.value, original)
    assert isinstance(error.value.__cause__, original)
    assert str(error.value).startswith("Image field 'image_1': ")
    assert message in str(error.value)
    assert obj.widgets["test"].value is None
    assert obj.widgets["image_1"].value is None
    assert obj.read() == output


def _image_value(image, image_samples, tmp_path):
    # a path that doesn't exist, the bytes given, or a truncated JPEG
    if isinstance(image, str):
        return str(tmp_path / image)
    if image is None:
        with open(os.path.join(image_samples, "sample_image.jpg"), "rb") as f:
            data = f.read()
        return data[: len(data) // 2]
    return image


@pytest.mark.parametrize(
    ("value", "read"),
    [
        # failed with an internal TypeError
        (StringIO("text"), "str"),
        # was skipped
        (type("Reader", (), {"read": lambda self: None})(), "NoneType"),
    ],
    ids=["text", "none"],
)
@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
def test_reject_image_stream_without_bytes(
    sample_template_with_image_field, value, read, draw_on_page
):
    obj = PdfWrapper(sample_template_with_image_field)
    obj.widgets["image_1"].draw_on_page = draw_on_page
    output = obj.read()

    with pytest.raises(InvalidInputError) as error:
        obj.fill({"test": "valid", "image_1": value})

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        f"Image field 'image_1' value must give bytes when read, not {read}."
    )
    assert obj.widgets["test"].value is None
    assert obj.read() == output


@pytest.mark.parametrize(
    ("template", "key", "value"),
    [
        ("template_stream", "test", "kept"),
        ("template_stream", "check", True),
        ("template_with_radiobutton_stream", "radio_1", 1),
        ("sample_template_with_dropdown", "dropdown_1", 2),
        ("sample_template_with_max_length_text_field", "LastName", "kept"),
    ],
)
def test_none_leaves_value(request, template, key, value):
    # which the schema rejected
    obj = PdfWrapper(request.getfixturevalue(template)).fill({key: value})
    output = obj.read()

    validate(instance={key: None}, schema=obj.schema)
    obj.fill({key: None})

    # the wrapper kept it too, where it became None
    assert obj.data[key] == value
    assert PdfWrapper(obj.read()).data[key] == value
    # and the field isn't written again
    assert obj.read() == output


@pytest.mark.parametrize("shape", ["groups", "one-option"])
def test_fill_radio_fields_with_one_short_name(
    template_with_radiobutton_stream,
    shape,
    assert_round_trip,
    assert_valid_appearances,
):
    # "r" is the short name of two radio groups below parents, or of the
    # options of "radio_1", each named and so a radio field with one option
    if shape == "groups":
        stream = under_parents(
            template_with_radiobutton_stream, ["radio_1", "radio_2"], "r"
        )
    else:
        with Pdf.open(BytesIO(template_with_radiobutton_stream)) as pdf:
            for kid in get_field(pdf, "radio_1").Kids:
                kid.T = String("r")
            stream = save(pdf)

    form = PdfWrapper(stream)
    count = form.widgets["r"].number_of_options
    assert count == (4 if shape == "groups" else 2)
    for index in (count - 1, 0):
        output = form.fill({"r": index}).read()

        # the key is one group, so only the selected option's field has a value
        states = get_option_states(output, "r")
        selected = states[index][0]
        assert [state for state, _ in states] == [
            selected if i == index else "/Off" for i in range(count)
        ]
        assert {value for _, value in states} - {"/Off"} == {selected}
        assert_round_trip(form, {"r": index})
        assert_valid_appearances(output)


@pytest.mark.parametrize(
    ("assigned", "data", "expected"),
    [
        (None, {"radio_3": 2}, {"radio_1.r": 0, "radio_2.r": 1}),
        (None, {"radio_3": 2, "r": None}, {"radio_1.r": 0, "radio_2.r": 1}),
        (0, {"radio_3": 2}, {"radio_1.r": 0, "radio_2.r": None}),
        (None, {"r": 3}, {"radio_1.r": None, "radio_2.r": 1}),
    ],
    ids=["other-key", "none", "assigned", "supplied"],
)
def test_radio_fields_with_one_short_name_keep_selections(
    template_with_radiobutton_stream, assigned, data, expected
):
    # "radio_1.r" and "radio_2.r" share the key "r", which reads the last
    # selection, option 3; only a selection the caller supplies or assigns
    # clears the other field
    stream = under_parents(
        template_with_radiobutton_stream, ["radio_1", "radio_2"], "r"
    )
    selected = (
        PdfWrapper(stream, use_full_widget_name=True)
        .fill({"radio_1.r": 0, "radio_2.r": 1})
        .read()
    )
    obj = PdfWrapper(selected)
    assert obj.widgets["r"].value == 3
    if assigned is not None:
        obj.widgets["r"].value = assigned

    output = PdfWrapper(obj.fill(data).read(), use_full_widget_name=True).data

    assert {key: output[key] for key in expected} == expected


def test_unreadable_image_keeps_os_error_details(
    sample_template_with_image_field, tmp_path
):
    path = os.path.join(tmp_path, "missing.png")

    with pytest.raises(FileNotFoundError) as error:
        PdfWrapper(sample_template_with_image_field).fill({"image_1": path})

    cause = error.value.__cause__
    assert isinstance(cause, FileNotFoundError)
    assert error.value.errno == cause.errno
    assert error.value.filename == path


@pytest.mark.parametrize(
    ("value", "builtin", "message"),
    [
        ("yes", TypeError, "must be True or False, not str."),
        (None, TypeError, "cannot be None."),
    ],
)
def test_reject_preserve_aspect_ratio(
    sample_template_with_image_field, value, builtin, message
):
    widget = PdfWrapper(sample_template_with_image_field).widgets["image_1"]

    with pytest.raises(InvalidInputError) as error:
        widget.preserve_aspect_ratio = value

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == (
        f"Image field 'image_1' property 'preserve_aspect_ratio' {message}"
    )
    assert widget.preserve_aspect_ratio is False


def test_image_field_without_value_has_no_stream(sample_template_with_image_field):
    # filling leaves such a field as it is
    assert (
        PdfWrapper(sample_template_with_image_field).widgets["image_1"].stream is None
    )
