# -*- coding: utf-8 -*-

import os
from io import BytesIO, StringIO

import pytest
from jsonschema import validate
from pikepdf import Pdf, String
from PIL import UnidentifiedImageError

from PyPDFForm import InvalidInputError, PdfWrapper
from PyPDFForm.lib.middleware.rules import is_finite_number
from tests.support.builders import save
from tests.support.checks import assert_error_category

TEXT = "Text field 'test' value"
LAST_NAME = "Text field 'LastName' value"

REJECTED_VALUES = [
    # a text field takes a string, or a finite integer or float
    ("template_stream", "test", True, TypeError, f"{TEXT} must be a string, integer, or float, not bool."),
    ("template_stream", "test", b"x", TypeError, f"{TEXT} must be a string, integer, or float, not bytes."),
    ("template_stream", "test", ["a"], TypeError, f"{TEXT} must be a string, integer, or float, not list."),
    ("template_stream", "test", float("nan"), ValueError, f"{TEXT} must be finite, not nan."),
    ("template_stream", "test", 10**400, ValueError, f"{TEXT} must be finite, not an integer too large for a float."),
    # a checkbox takes True or False only
    ("template_stream", "check", "yes", TypeError, "Checkbox field 'check' value must be True or False, not str."),
    ("template_stream", "check", 1, TypeError, "Checkbox field 'check' value must be True or False, not int."),
    ("template_stream", "check", 2.0, TypeError, "Checkbox field 'check' value must be True or False, not float."),
    # a radio group takes the index of an option
    ("template_with_radiobutton_stream", "radio_1", 1.0, TypeError, "Radio field 'radio_1' value must be an integer, not float."),
    ("template_with_radiobutton_stream", "radio_1", "1", TypeError, "Radio field 'radio_1' value must be an integer, not str."),
    ("template_with_radiobutton_stream", "radio_1", True, TypeError, "Radio field 'radio_1' value must be an integer, not bool."),
    # a dropdown takes the index of an option or a string
    ("sample_template_with_dropdown", "dropdown_1", 1.0, TypeError, "Dropdown field 'dropdown_1' value must be an integer or a string, not float."),
    ("sample_template_with_dropdown", "dropdown_1", True, TypeError, "Dropdown field 'dropdown_1' value must be an integer or a string, not bool."),
    ("sample_template_with_dropdown", "dropdown_1", b"foo", TypeError, "Dropdown field 'dropdown_1' value must be an integer or a string, not bytes."),
    # with a maximum length, the text can't be longer, and a number is an integer
    ("sample_template_with_max_length_text_field", "LastName", "X" * 9, ValueError, f"{LAST_NAME} must have at most 8 characters, not 9."),
    ("sample_template_with_max_length_text_field", "LastName", 123456789, ValueError, f"{LAST_NAME} must have at most 8 characters, not 9."),
    ("sample_template_with_max_length_text_field", "LastName", -12345678, ValueError, f"{LAST_NAME} must have at most 8 characters, not 9."),
    ("sample_template_with_max_length_text_field", "LastName", 1.5, TypeError, f"{LAST_NAME} must be a string or an integer, since the field has a maximum length, not float."),
    ("sample_template_with_comb_text_field", "LastName", "X" * 10, ValueError, f"{LAST_NAME} must have at most 7 characters, not 10."),
    ("sample_template_with_paragraph_max_length", "paragraph", "Lorem ipsum dolor sit amet, consectetur adipiscing elit", ValueError, "Text field 'paragraph' value must have at most 30 characters, not 55."),
    # an image takes bytes, a path, or a readable object
    ("sample_template_with_image_field", "image_1", 5, TypeError, "Image field 'image_1' value must be bytes, a file path, or a readable file object, not int."),
]  # fmt: skip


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
        obj.fill([("test", "a")])  # type: ignore[arg-type]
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
):
    obj = PdfWrapper(sample_template_with_image_field)
    obj.widgets["image_1"].preserve_aspect_ratio = preserve_aspect_ratio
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
def test_reject_image_stream_without_bytes(
    sample_template_with_image_field, value, read
):
    obj = PdfWrapper(sample_template_with_image_field)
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


@pytest.mark.parametrize("reopen", [False, True], ids=["filled", "read"])
@pytest.mark.parametrize(
    ("template", "key", "filled", "assigned"),
    [
        ("template_stream", "test", "kept", "pending"),
        ("template_stream", "check", True, False),
        ("template_with_radiobutton_stream", "radio_1", 1, 0),
        ("sample_template_with_dropdown", "dropdown_1", 2, 0),
    ],
)
def test_assigning_none_puts_back_pdf_value(
    request, template, key, filled, assigned, reopen, assert_widgets_match_output
):
    # the wrapper read None, while the PDF kept its value, which this wrapper
    # filled, or which it read when it was opened
    obj = PdfWrapper(request.getfixturevalue(template)).fill({key: filled})
    if reopen:
        obj = PdfWrapper(obj.read())
    obj.widgets[key].value = assigned
    obj.widgets[key].value = None

    assert obj.data[key] == filled
    obj.fill({})
    assert obj.data[key] == PdfWrapper(obj.read()).data[key] == filled
    assert_widgets_match_output(obj)


def test_assigning_none_to_field_without_value(template_stream):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].value = "pending"
    obj.widgets["test"].value = None
    obj.fill({})

    assert obj.data["test"] is PdfWrapper(obj.read()).data["test"] is None


def test_assigning_none_cancels_pending_image(
    sample_template_with_image_field, image_samples
):
    obj = PdfWrapper(sample_template_with_image_field)
    obj.widgets["image_1"].value = os.path.join(image_samples, "sample_image.jpg")
    obj.widgets["image_1"].value = None
    obj.fill({})

    # not drawn, so the field is still there
    assert "image_1" in PdfWrapper(obj.read()).widgets


def test_failed_choices_keep_pdf_selection(sample_template_with_dropdown, monkeypatch):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    error = RuntimeError("injected")

    def fail(*_args):
        raise error

    monkeypatch.setattr("PyPDFForm.lib.hooks.update_dropdown_choices", fail)
    widget = obj.widgets["dropdown_1"]
    # moves the selection, and the one the PDF holds, which a failed write reverts
    widget.choices = ["foobar", "x"]
    with pytest.raises(RuntimeError):
        obj.read()
    monkeypatch.undo()
    widget.value = None

    assert widget.choices == ("foo", "bar", "foobar", " ")
    assert obj.data["dropdown_1"] == PdfWrapper(obj.read()).data["dropdown_1"] == 2


def test_assigning_none_after_new_choices(
    sample_template_with_dropdown, assert_widgets_match_output
):
    # the PDF's selection, "foobar", moves with the choices before they're written
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.choices = ["foobar", "x"]
    widget.value = 1
    widget.value = None

    assert widget.value == 0
    assert PdfWrapper(obj.read()).data["dropdown_1"] == 0
    assert_widgets_match_output(obj)


def test_assigning_none_after_choices_select_pdf_value(sample_template_with_dropdown):
    # the PDF's value matches no option, so nothing is selected, until new
    # choices have it, which reading the PDF back finds
    with Pdf.open(BytesIO(sample_template_with_dropdown)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == "dropdown_1":
                field.V = String("zzz")
        stream = save(pdf)
    obj = PdfWrapper(stream)
    widget = obj.widgets["dropdown_1"]
    assert widget.value is None
    widget.choices = ["a", "zzz"]
    obj.read()
    widget.value = 0
    widget.value = None

    assert widget.value == PdfWrapper(obj.read()).data["dropdown_1"] == 1


@pytest.mark.parametrize(
    ("assigned", "expected"),
    [
        # None, the PDF's "foobar", which the new choices moved to 4
        (None, 2),
        # an index of the new choices, as on 6411dc95, is dropped, so the
        # pending selection from before them stays
        (4, 0),
        (1, 0),
    ],
    ids=["none", "moved", "new_option"],
)
def test_failed_write_restores_selection(
    sample_template_with_dropdown, assigned, expected
):
    # the selection stayed an index of the new choices, outside the restored
    # ones, so filling again raised
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.value = 0
    widget.choices = ["foo", "a", "b", "c", "foobar"]
    widget.value = assigned
    widget.font = "/NoSuchFont"
    with pytest.raises(InvalidInputError):
        obj.read()

    assert widget.choices == ("foo", "bar", "foobar", " ")
    assert widget.value == expected
    assert PdfWrapper(obj.read()).data["dropdown_1"] == 2
    obj.fill({})


def test_failed_write_restores_selection_sharing_export(
    sample_template_with_dropdown,
):
    # matching by export value selected "A" for "B", which the next fill wrote
    obj = PdfWrapper(sample_template_with_dropdown)
    widget = obj.widgets["dropdown_1"]
    widget.choices = [("A", "shared"), ("B", "shared"), "unrelated"]
    obj.fill({"dropdown_1": 1})
    widget.choices = [("A", "shared"), "unrelated"]
    widget.value = None
    widget.font = "/NoSuchFont"
    with pytest.raises(InvalidInputError):
        obj.read()

    assert widget.value == PdfWrapper(obj.read()).data["dropdown_1"] == 1
    obj.fill({})
    assert PdfWrapper(obj.read()).data["dropdown_1"] == 1


def test_failed_write_keeps_pending_selection(sample_template_with_dropdown):
    # the new choices cleared the pending "bar", which came back as the PDF's
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.value = 1
    widget.choices = ["foobar", "x"]
    widget.font = "/NoSuchFont"
    with pytest.raises(InvalidInputError):
        obj.read()

    assert widget.value == 1
    assert PdfWrapper(obj.fill({}).read()).data["dropdown_1"] == 1


ORIGINAL_CHOICES = ("foo", "bar", "foobar", " ")


@pytest.mark.parametrize(
    ("steps", "choices", "value", "unchanged"),
    [
        ([("value", "temporary option")], ORIGINAL_CHOICES, 2, True),
        ([("value", "a"), ("value", "b")], ORIGINAL_CHOICES, 2, True),
        # choices assigned before or after the option was added are kept
        ([("choices", ["foobar", "x"]), ("value", "a")], ("foobar", "x"), 0, False),
        ([("value", "a"), ("choices", ["foobar", "a"])], ("foobar", "a"), 0, False),
        # even the list the value left, which was dropped
        (
            [("value", "a"), ("choices", [*ORIGINAL_CHOICES, "a"])],
            (*ORIGINAL_CHOICES, "a"),
            2,
            False,
        ),
        # other changes stay queued
        ([("value", "a"), ("font_size", 9)], ORIGINAL_CHOICES, 2, False),
    ],
    ids=[
        "one",
        "two",
        "choices_before",
        "choices_after",
        "same_choices_after",
        "other_change",
    ],
)
def test_assigning_none_cancels_added_options(
    sample_template_with_dropdown, steps, choices, value, unchanged
):
    # the option that a string value added was still written
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    output = obj.read()
    widget = obj.widgets["dropdown_1"]
    for name, assigned in steps:
        setattr(widget, name, assigned)
    widget.value = None
    reopened = PdfWrapper(obj.read()).widgets["dropdown_1"]

    assert (widget.choices, widget.value) == (reopened.choices, reopened.value)
    assert (widget.choices, widget.value) == (choices, value)
    assert (obj.read() == output) is unchanged


def test_added_options_written_are_kept(sample_template_with_dropdown):
    # once written, the PDF holds the added option, which None doesn't remove
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.value = "added"
    obj.read()
    widget.value = None

    assert widget.choices == (*ORIGINAL_CHOICES, "added")
    assert widget.value == PdfWrapper(obj.read()).data["dropdown_1"] == 2


def test_failed_write_after_written_none(sample_template_with_dropdown):
    # None with new choices was written, so it doesn't decide a later rollback
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.choices = ["foo", "bar", "foobar", " ", "x"]
    widget.value = None
    obj.read()
    widget.value = 1
    widget.choices = ["foobar", "x"]
    widget.font = "/NoSuchFont"
    with pytest.raises(InvalidInputError):
        obj.read()

    assert widget.value == 1


@pytest.mark.parametrize(
    ("explicit", "expected"),
    [
        # the cancelled option's choices change kept the selection before it,
        # 2, which the failed read restored over the 1 assigned since
        (False, 1),
        # explicit new choices are still queued, so the rollback discards them
        # and the 1 assigned since, which referred to them
        (True, 2),
    ],
    ids=["only_cancelled", "explicit_queued"],
)
def test_failed_write_after_cancelled_option(
    sample_template_with_dropdown, explicit, expected
):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    if explicit:
        widget.choices = [*ORIGINAL_CHOICES, "x"]
    widget.value = "temporary option"
    widget.value = None
    widget.value = 1
    widget.font = "/NoSuchFont"
    with pytest.raises(InvalidInputError):
        obj.read()

    assert widget.choices == ORIGINAL_CHOICES
    assert widget.value == expected
    assert PdfWrapper(obj.fill({}).read()).data["dropdown_1"] == expected


def test_image_field_without_value_has_no_stream(sample_template_with_image_field):
    # filling leaves such a field as it is
    assert (
        PdfWrapper(sample_template_with_image_field).widgets["image_1"].stream is None
    )
