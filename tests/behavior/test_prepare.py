import os
from collections import UserList
from io import BytesIO

import pytest
from pypdf import PdfReader

from PyPDFForm import (
    Annotations,
    BlankPage,
    Fields,
    InvalidInputError,
    PdfArray,
    PdfWrapper,
)
from PyPDFForm._lib.core.pdf_names import Annots, Subtype, Widget
from PyPDFForm._lib.model.widgets.checkbox import Checkbox
from PyPDFForm._lib.model.widgets.text import Text
from PyPDFForm._lib.operations.prepare.text import TextWidget
from tests.support.builders import nest_fields
from tests.support.checks import assert_error_category, get_widget_states


def test_create_checkbox_complex_fill(template_stream):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.CheckBoxField(
                name="foo",
                page_number=1,
                x=100,
                y=100,
                size=100,
                button_style="check",
                tick_color=(0, 1, 0),
                bg_color=(0, 0, 1),
                border_color=(1, 0, 0),
                border_width=5,
            )
        ]
    )
    obj.fill(obj.sample_data)

    assert obj.schema["properties"]["foo"]["type"] == ["boolean", "null"]


def test_create_text_alpha_bg_color(template_stream):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.TextField(
                name="foo",
                page_number=1,
                x=100,
                y=100,
                bg_color=(0, 0, 1, 0),
            )
        ]
    )
    assert obj.schema["properties"]["foo"]["type"] == ["string", "number", "null"]


def test_create_text_align_center(template_stream):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.TextField(
                name="foo",
                page_number=1,
                x=100,
                y=100,
                alignment=1,
            )
        ]
    )
    assert obj.schema["properties"]["foo"]["type"] == ["string", "number", "null"]


def test_create_text_multiline(template_stream):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.TextField(
                name="foo",
                page_number=1,
                x=100,
                y=100,
                multiline=True,
            )
        ]
    )
    assert obj.schema["properties"]["foo"]["type"] == ["string", "number", "null"]


def test_create_checkbox_persist_old_widgets_fill(template_stream):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].font_size = 30
    obj.widgets["test"].font_color = (0, 1, 0)
    obj.bulk_create_fields(
        [
            Fields.CheckBoxField(
                name="foo",
                page_number=1,
                x=100,
                y=100,
            )
        ]
    ).fill(obj.sample_data)
    assert obj.schema["properties"]["foo"]["type"] == ["boolean", "null"]


def test_create_widget_sejda_fill_readonly_before(sejda_template):
    obj = PdfWrapper(sejda_template)
    obj.fill(obj.sample_data, readonly=True).bulk_create_fields(
        [
            Fields.TextField(
                name="new_text_field_widget",
                page_number=1,
                x=72,
                y=730,
                width=120,
                height=40,
                max_length=6,
                font="Helvetica",
                font_size=20,
                font_color=(0, 0, 1),
            )
        ]
    ).fill(obj.sample_data)
    assert obj.schema["properties"]["new_text_field_widget"]["anyOf"][0] == {
        "type": "string",
        "maxLength": 6,
    }


def test_create_widget_sejda_fill_readonly_after(sejda_template):
    obj = PdfWrapper(sejda_template)
    obj.fill(obj.sample_data).bulk_create_fields(
        [
            Fields.TextField(
                name="new_text_field_widget",
                page_number=1,
                x=72,
                y=730,
                width=120,
                height=40,
                max_length=6,
                font="Helvetica",
                font_size=20,
                font_color=(0, 0, 1),
            )
        ]
    ).fill(obj.sample_data, readonly=True)
    assert obj.schema["properties"]["new_text_field_widget"]["anyOf"][0] == {
        "type": "string",
        "maxLength": 6,
    }


def test_create_widget_sejda_schema(sejda_template):
    obj = PdfWrapper(sejda_template)
    old_schema = obj.schema
    schema = (
        PdfWrapper(sejda_template)
        .bulk_create_fields(
            [
                Fields.TextField(
                    name="new_text_field_widget",
                    page_number=1,
                    x=72,
                    y=730,
                    width=120,
                    height=40,
                    max_length=6,
                    font="Helvetica",
                    font_size=20,
                    font_color=(0, 0, 1),
                )
            ]
        )
        .schema
    )

    assert schema["properties"]["new_text_field_widget"]
    assert len(schema["properties"]) == len(old_schema["properties"]) + 1


def test_create_radio_complex(template_stream):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.RadioGroup(
                name="radio",
                page_number=2,
                x=[50, 100, 150],
                y=[50, 100, 150],
                size=50,
                button_style="check",
                shape="circle",
                tick_color=(0, 1, 0),
                bg_color=(0, 0, 1, 1),
                border_color=(1, 0, 0),
                border_width=5,
            )
        ]
    )
    assert obj.schema["properties"]["radio"]["type"] == ["integer", "null"]


@pytest.mark.slow
def test_bulk_create_fields_stress_max(pdf_samples):
    fields = []
    x = 0
    y = 0
    margin = 25
    while x <= 575:
        while y <= 625:
            fields.append(
                Fields.TextField(f"text_{x}_{y}", 1, x, y, width=margin, height=margin)
            )
            fields.append(Fields.CheckBoxField(f"check_{x}_{y}", 2, x, y, size=margin))
            fields.append(
                Fields.DropdownField(
                    f"dropdown_{x}_{y}",
                    3,
                    x,
                    y,
                    width=margin,
                    height=margin,
                    options=["foo", "bar"],
                )
            )
            fields.append(
                Fields.RadioGroup(
                    f"radio_{x}_{y}", 4, [x, x + 12.5], [y, y + 12.5], size=12.5
                )
            )
            fields.append(
                Fields.ImageField(
                    f"image_{x}_{y}", 5, x, y, width=margin, height=margin
                )
            )
            fields.append(
                Fields.SignatureField(
                    f"signature_{x}_{y}", 6, x, y, width=margin, height=margin
                )
            )
            y += margin
        y = 0
        x += margin

    obj, _ = PdfArray(
        PdfWrapper(os.path.join(pdf_samples, "dummy.pdf")) for _ in range(6)
    ).merge()
    obj.bulk_create_fields(fields)

    prefix_to_page = {
        "text_": 1,
        "check_": 2,
        "dropdown_": 3,
        "radio_": 4,
        "image_": 5,
        "signature_": 6,
    }

    for k, v in obj.widgets.items():
        assert k is not None
        for each, page in prefix_to_page.items():
            if k.startswith(each):
                assert v.page_number == page
                break


def test_bulk_create_fields_does_not_duplicate_widgets():
    wrapper = PdfWrapper(BlankPage() * 2)

    fields = []
    y = 760.0
    for i in range(35):
        fields.append(
            Fields.TextField(
                f"p1_field_{i}",
                1,
                50.0,
                y,
                width=220.0,
                height=16.0,
                font_size=9.0,
            )
        )
        y -= 20.0

    y = 760.0
    for i in range(4):
        fields.append(
            Fields.TextField(
                f"p2_field_{i}",
                2,
                50.0,
                y,
                width=220.0,
                height=16.0,
                font_size=9.0,
            )
        )
        y -= 24.0

    output = wrapper.bulk_create_fields(fields).read()
    reader = PdfReader(BytesIO(output))

    widget_count = 0
    for page in reader.pages:
        annots = page.get(Annots) or []
        for annot_ref in annots:
            annot = annot_ref.get_object()
            if str(annot.get(Subtype)) == Widget:
                widget_count += 1

    assert widget_count == len(fields)


@pytest.mark.parametrize(
    "failing",
    [
        Fields.TextField("new_text", 1, "100", 100),
        # rejected when it is applied to the created field
        Fields.TextField("new_text", 1, 100, 100, alignment=1.5),
    ],
)
def test_bulk_create_fields_failure_creates_nothing(
    template_stream, failing, assert_widgets_match_output
):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].x = 200
    original = obj.read()
    widgets = dict(obj.widgets)

    # the image field is created before the text field fails
    with pytest.raises(TypeError):
        obj.bulk_create_fields([Fields.ImageField("new_image", 1, 100, 100), failing])

    assert obj.widgets == widgets
    assert obj.read() == original
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    ("field", "builtin", "message"),
    [
        (
            Fields.TextField("new", 0, 100, 100),
            ValueError,
            (
                "Text field 'new' argument 'page_number' must be a page of the PDF, "
                "from 1 to 3, not 0"
            ),
        ),
        (
            Fields.TextField("new", 4, 100, 100),
            ValueError,
            (
                "Text field 'new' argument 'page_number' must be a page of the PDF, "
                "from 1 to 3, not 4"
            ),
        ),
        (
            Fields.TextField("new", 1.0, 100, 100),
            TypeError,
            "Text field 'new' argument 'page_number' must be an integer, not float",
        ),
        (
            Fields.TextField("new", True, 100, 100),
            TypeError,
            "Text field 'new' argument 'page_number' must be an integer, not bool",
        ),
        (
            Fields.TextField("new", None, 100, 100),
            TypeError,
            "Text field 'new' argument 'page_number' cannot be None",
        ),
        (
            Fields.TextField(5, 1, 100, 100),
            TypeError,
            "Text field '5' argument 'name' must be a string, not int",
        ),
        (
            Fields.TextField("new", 1, True, 100),
            TypeError,
            "Text field 'new' argument 'x' must be an integer or float, not bool",
        ),
        (
            Fields.TextField("new", 1, 100, float("inf")),
            ValueError,
            "Text field 'new' argument 'y' must be finite, not inf",
        ),
        (
            Fields.TextField("new", 1, 100, 100, width=-1),
            ValueError,
            "Text field 'new' argument 'width' must be at least 0, not -1",
        ),
        (
            Fields.TextField("new", 1, 100, 100, font_size="12"),
            TypeError,
            (
                "Text field 'new' argument 'font_size' must be an integer or float, "
                "not str"
            ),
        ),
        (
            Fields.TextField("new", 1, 100, 100, font_color=(1, 0, 0, 1)),
            ValueError,
            "Text field 'new' argument 'font_color' must have three components, not 4",
        ),
        (
            Fields.TextField("new", 1, 100, 100, bg_color=(1, 0, 0, 1, 1)),
            ValueError,
            (
                "Text field 'new' argument 'bg_color' must have three or four "
                "components, not 5"
            ),
        ),
        (
            Fields.TextField("new", 1, 100, 100, border_color=(0, 0, 2)),
            ValueError,
            (
                "Text field 'new' argument 'border_color' component 2 must be from 0 "
                "to 1, not 2"
            ),
        ),
        (
            Fields.TextField("new", 1, 100, 100, border_width="2"),
            TypeError,
            (
                "Text field 'new' argument 'border_width' must be an integer or float, "
                "not str"
            ),
        ),
        (
            Fields.TextField("new", 1, 100, 100, max_length=0),
            ValueError,
            "Text field 'new' argument 'max_length' must be at least 1, not 0",
        ),
        (
            Fields.TextField("new", 1, 100, 100, required="yes"),
            TypeError,
            "Text field 'new' argument 'required' must be True or False, not str",
        ),
        (
            Fields.TextField("new", 1, 100, 100, tooltip=5),
            TypeError,
            "Text field 'new' argument 'tooltip' must be a string, not int",
        ),
        (
            Fields.TextField("new", 1, 100, 100, comb=True),
            ValueError,
            "Text field 'new' argument 'comb' requires 'max_length' to be set",
        ),
        (
            # checked once the field is created, inside the rollback
            Fields.TextField("new", 1, 100, 100, font="/NoSuchFont"),
            ValueError,
            (
                "Text field 'new' argument 'font' must be a registered font, a "
                "font of the PDF, or the resource name of a font of the PDF, not "
                "'/NoSuchFont'"
            ),
        ),
        (
            Fields.CheckBoxField("new", 1, 100, 100, button_style="square"),
            ValueError,
            (
                "Checkbox field 'new' argument 'button_style' must be one of 'check', "
                "'circle', 'cross', 'star', or 'diamond', not 'square'"
            ),
        ),
        (
            Fields.CheckBoxField("new", 1, 100, 100, button_style=1),
            TypeError,
            "Checkbox field 'new' argument 'button_style' must be a string, not int",
        ),
        (
            Fields.CheckBoxField("new", 1, 100, 100, tick_color=(0, 1, 0, 1)),
            ValueError,
            (
                "Checkbox field 'new' argument 'tick_color' must have three components, "
                "not 4"
            ),
        ),
        (
            Fields.RadioGroup("new", 1, [100], [100]),
            ValueError,
            "Radio field 'new' argument 'x' must have at least 2 items, not 1",
        ),
        (
            Fields.RadioGroup("new", 1, 100, [100, 200]),
            TypeError,
            (
                "Radio field 'new' argument 'x' must be a list, tuple, or other "
                "sequence of numbers, not int"
            ),
        ),
        (
            Fields.RadioGroup("new", 1, [100, 200], [100, "200"]),
            TypeError,
            (
                "Radio field 'new' argument 'y' item 1 must be an integer or float, "
                "not str"
            ),
        ),
        (
            Fields.RadioGroup("new", 1, [100, 200, 300], [100, 200]),
            ValueError,
            (
                "Radio field 'new' arguments 'x' and 'y' must have the same number of "
                "items, not 3 and 2"
            ),
        ),
        (
            Fields.RadioGroup("new", 1, [100, 200], [100, 200], shape="triangle"),
            ValueError,
            (
                "Radio field 'new' argument 'shape' must be one of 'circle' or "
                "'square', not 'triangle'"
            ),
        ),
        (
            Fields.DropdownField("new", 1, 100, 100),
            TypeError,
            "Dropdown field 'new' argument 'options' cannot be None",
        ),
        (
            Fields.DropdownField("new", 1, 100, 100, options=[]),
            ValueError,
            (
                "Dropdown field 'new' argument 'options' must have at least 1 choice, "
                "not 0"
            ),
        ),
        (
            Fields.SignatureField("new", 1, 100, 100, height=-1),
            ValueError,
            "Signature field 'new' argument 'height' must be at least 0, not -1",
        ),
        (
            Fields.ImageField("new", 1, 100, 100, width="5"),
            TypeError,
            "Image field 'new' argument 'width' must be an integer or float, not str",
        ),
        (
            # named by its position, since it has no name
            Fields.TextField("", 1, 100, 100),
            ValueError,
            "Text field at index 1 argument 'name' must not be empty",
        ),
    ],
)
def test_reject_field_argument(
    template_stream, field, builtin, message, assert_widgets_match_output
):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].x = 200
    original = obj.read()
    widgets = dict(obj.widgets)

    # a valid field before the invalid one isn't created either
    with pytest.raises(InvalidInputError) as error:
        obj.bulk_create_fields([Fields.TextField("valid", 1, 300, 300), field])

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"{message}."
    assert obj.widgets == widgets
    assert obj.read() == original
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    ("fields", "use_full_widget_name", "message"),
    [
        (
            [Fields.CheckBoxField("test", 1, 100, 100)],
            False,
            (
                "Checkbox field 'test' argument 'name' must not be the key of a "
                "field of another type, such as Text field 'test'."
            ),
        ),
        (
            # a created field's full name is its name
            [Fields.CheckBoxField("test", 1, 100, 100)],
            True,
            (
                "Checkbox field 'test' argument 'name' must not be the key of a "
                "field of another type, such as Text field 'test'."
            ),
        ),
        (
            # the fields before it are compared too
            [
                Fields.TextField("new", 1, 100, 100),
                Fields.ImageField("new", 1, 300, 300),
            ],
            False,
            (
                "Image field 'new' argument 'name' must not be the key of a "
                "field of another type, such as Text field 'new'."
            ),
        ),
    ],
)
def test_reject_field_name_of_another_type(
    template_stream, fields, use_full_widget_name, message
):
    # the key would give access to only one of the fields
    obj = PdfWrapper(template_stream, use_full_widget_name=use_full_widget_name)
    original = obj.read()
    widgets = dict(obj.widgets)

    with pytest.raises(InvalidInputError) as error:
        obj.bulk_create_fields(fields)

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == message
    assert obj.widgets == widgets
    assert obj.read() == original


@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_create_field_with_key_of_field_of_same_type(
    template_stream, use_full_widget_name
):
    # text fields that share a key are filled together
    obj = PdfWrapper(
        template_stream, use_full_widget_name=use_full_widget_name
    ).bulk_create_fields(
        [Fields.TextField("test", 1, 100, 100), Fields.TextField("test", 1, 300, 300)]
    )

    filled = obj.fill({"test": "all"}).read()
    assert get_widget_states(filled, "test") == [[None, "all"]] * 3


def test_create_field_with_short_name_of_field_of_another_type(template_stream):
    # the text field "test" becomes "outer.inner.test"
    stream = nest_fields(template_stream, {})
    field = Fields.CheckBoxField("test", 1, 100, 100)

    with pytest.raises(InvalidInputError, match="such as Text field 'test'"):
        PdfWrapper(stream).bulk_create_fields([field])

    # full names tell them apart
    obj = PdfWrapper(stream, use_full_widget_name=True).bulk_create_fields([field])
    assert type(obj.widgets["test"]) is Checkbox
    assert type(obj.widgets["outer.inner.test"]) is Text


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            Fields.TextField("new", 1, 100, 100),
            (
                "bulk_create_fields argument 'fields' must be a list, tuple, or other "
                "iterable, not TextField"
            ),
        ),
        (
            "new",
            (
                "bulk_create_fields argument 'fields' must be a list, tuple, or other "
                "iterable, not str"
            ),
        ),
        (
            {"name": "new"},
            (
                "bulk_create_fields argument 'fields' must be a list, tuple, or other "
                "iterable, not dict"
            ),
        ),
        (
            [Fields.TextField("new", 1, 100, 100), {"name": "new"}],
            (
                "bulk_create_fields argument 'fields' item 1 must be a field, such as "
                "Fields.TextField, not dict"
            ),
        ),
        (
            [Annotations.TextAnnotation(1, 100, 100)],
            (
                "bulk_create_fields argument 'fields' item 0 must be a field, such as "
                "Fields.TextField, not TextAnnotation"
            ),
        ),
    ],
)
def test_reject_fields_argument(template_stream, fields, message):
    obj = PdfWrapper(template_stream)
    original = obj.read()

    with pytest.raises(InvalidInputError) as error:
        obj.bulk_create_fields(fields)

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == f"{message}."
    assert obj.read() == original


def test_create_field_font_not_available(template_stream):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].tooltip = "queued"
    widgets = dict(obj.widgets)

    # checked when the operation applies it, not later by read()
    with pytest.raises(InvalidInputError) as error:
        obj.bulk_create_fields(
            [
                Fields.TextField("valid", 1, 300, 300),
                Fields.TextField("new", 1, 100, 100, font="missing"),
            ]
        )

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value).startswith(
        "Text field 'new': Cannot change the font: 'missing' is not a registered font"
    )
    assert obj.widgets == widgets
    # a change queued before the operation is kept
    assert PdfWrapper(obj.read()).widgets["test"].tooltip == "queued"


def test_create_field_argument_boundaries(template_stream):
    fields = [
        Fields.TextField(
            "text",
            3,
            -10,
            0,
            width=0,
            max_length=1,
            alignment=2,
            font_size=0,
            bg_color=(0, 0, 1, 0),
            border_color=[1, 0, 0],
            required=False,
            tooltip="",
        ),
        Fields.CheckBoxField("star", 1, 10, 10, button_style="star"),
        Fields.CheckBoxField(
            "diamond", 1, 50, 10, button_style="diamond", tick_color=[0, 1, 0]
        ),
        Fields.RadioGroup("radio", 2, (10, 50), [10, 10], shape="square"),
        Fields.DropdownField("dropdown", 1, 100, 100, options=[("A", "a")]),
        # passed on as the rule gives it, a tuple
        Fields.DropdownField(
            "user_list", 1, 300, 100, options=[UserList(["Label", "value"])]
        ),
        Fields.TextField("resource", 1, 400, 400, font="/Arial"),
        Fields.SignatureField("signature", 1, 200, 200, width=0, height=0),
    ]
    # any iterable of fields
    obj = PdfWrapper(template_stream).bulk_create_fields(iter(fields))
    reopened = PdfWrapper(obj.read())

    assert {each.name for each in fields} <= set(reopened.widgets)
    assert reopened.widgets["text"].max_length == 1
    assert reopened.widgets["text"].alignment == 2
    assert reopened.widgets["dropdown"].choices == (("A", "a"),)
    assert reopened.widgets["user_list"].choices == (("Label", "value"),)
    assert reopened.widgets["resource"].font == "/Arial"


def test_create_field_font_it_uses():
    # a blank PDF has no font resources; the created field's own appearance
    # provides the font it uses
    obj = PdfWrapper(BlankPage()).bulk_create_fields(
        [Fields.TextField("new", 1, 100, 100, font="/Helv")]
    )

    assert PdfWrapper(obj.read()).widgets["new"].font == "/Helv"

    with pytest.raises(InvalidInputError, match=r"not '/Arial'\.$"):
        PdfWrapper(BlankPage()).bulk_create_fields(
            [Fields.TextField("new", 1, 100, 100, font="/Arial")]
        )


def test_create_field_registered_font_alias(template_stream, sample_font_stream):
    # a registered name starting with a slash is the registered font's name
    obj = PdfWrapper(template_stream).register_font("/Alias", sample_font_stream)
    obj.bulk_create_fields([Fields.TextField("new", 1, 100, 100, font="/Alias")]).fill(
        {"new": "filled"}
    )

    reopened = PdfWrapper(obj.read())
    assert reopened.widgets["new"].font != "/Alias"
    assert reopened.widgets["new"].value == "filled"


def test_create_fields_iterable_by_index(template_stream):
    fields = [Fields.TextField("by_index", 1, 100, 100)]
    # iterable through __getitem__ only, as iter() accepts
    by_index = type("ByIndex", (), {"__getitem__": lambda _, i: fields[i]})()

    obj = PdfWrapper(template_stream).bulk_create_fields(by_index)

    assert "by_index" in PdfWrapper(obj.read()).widgets


def test_create_field_subclass(template_stream):
    # a subclass of a field type is created by its type's builder
    class Choice(Fields.DropdownField):
        pass

    obj = PdfWrapper(template_stream).bulk_create_fields(
        [Choice("choice", 1, 100, 100, options=["a", "b"])]
    )

    assert PdfWrapper(obj.read()).widgets["choice"].choices == ("a", "b")


def test_create_field_widget_class(template_stream):
    # a builder given in _widget_class creates the field instead
    built = []

    class Builder(TextWidget):
        def field_parameters(self):
            built.append(self.name)
            return super().field_parameters()

    obj = PdfWrapper(template_stream).bulk_create_fields(
        [Fields.TextField("built", 1, 100, 100, _widget_class=Builder)]
    )

    assert built == ["built"]
    assert isinstance(PdfWrapper(obj.read()).widgets["built"], Text)
