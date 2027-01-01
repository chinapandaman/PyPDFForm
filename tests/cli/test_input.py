import json
import os

import pytest
import typer
import yaml
from pypdf import PdfReader
from typer.testing import CliRunner

from PyPDFForm import Annotations, Fields, InvalidInputError, PdfWrapper
from PyPDFForm._cli.common import load_data_options
from PyPDFForm._cli.root import cli_app
from PyPDFForm._cli.schemas.create import ANNOTATION_TYPES, FIELD_TYPES, RAW_TYPES
from PyPDFForm._cli.schemas.update import (
    WIDGET_TYPES,
    property_schemas,
    rename_options_schema,
)
from PyPDFForm._lib.core.rules.properties import Number, Page
from PyPDFForm._lib.wrapper.rename import RENAME_ARGUMENT_RULES
from tests.support.builders import change_widgets
from tests.support.checks import assert_cli_error, page_contents
from tests.support.cli import run_fill

runner = CliRunner()

# values at the boundaries of every kind of rule, as YAML gives them
CANDIDATES = [
    None, True, False, 0, 1, 2, 3, -1, 0.5, 1.0, 1.5, -0.5,
    float("inf"), float("-inf"), float("nan"), 10**400,
    "", "a", "1", "/Note", "/Approved", "check", "star", "square", "circle",
    [], [0], [0, 0], [0, 0, 0], [1, 0.5, 0], [0, 0, 0, 0], [0, 0, 0, 0, 0],
    [2, 0, 0], [-1, 0, 0], [0, 0, float("nan")], [True, 0, 0],
    ["a"], ["a", "b"], [["a", "b"]], [["a"]], [["a", "b", "c"]], [1], [None],
    {"a": 1},
]  # fmt: skip


def _cli_value(schema, value):
    # the value as the CLI gives it to the library, or None if it rejects it
    try:
        return load_data_options(
            ["--value", yaml.safe_dump(value)],
            {"type": "object", "properties": {"value": schema}},
            "value",
        )
    except typer.BadParameter:
        return None


def _rule_accepts(rule, value, nullable):
    if value is None:
        return nullable
    try:
        rule.check(value, "value")
    except InvalidInputError:
        return False
    return True


def _assert_agree(schema, rule, nullable):
    for value in CANDIDATES:
        accepted = _rule_accepts(rule, value, nullable)
        given = _cli_value(schema, value)
        # the CLI accepts what the library accepts, and also an integral
        # float, such as 1.0, which it gives as an int
        converted = isinstance(value, float) and value.is_integer()
        assert (given is not None) is accepted or converted, value
        # and the library accepts what the CLI gives it
        if given is not None:
            assert _rule_accepts(rule, given["value"], nullable), value


@pytest.mark.parametrize(
    "cls",
    [*FIELD_TYPES.values(), *RAW_TYPES.values(), *ANNOTATION_TYPES.values()],
    ids=lambda cls: cls.__name__,
)
def test_create_schemas_agree_with_rules(cls):
    # the CLI accepts exactly what the library accepts, argument by argument
    schema = cls.json_schema(3)

    assert set(schema["properties"]) == set(cls.ARGUMENT_RULES)
    for name, rule in cls.ARGUMENT_RULES.items():
        rule = Page(3) if name in cls.PAGE_ARGUMENTS else rule
        _assert_agree(schema["properties"][name], rule, name in cls.NULLABLE_ARGUMENTS)


def test_grid_margin_schema_agrees_with_rule():
    # the margin's rule, the only one with an exclusive minimum
    rule = Number(exclusive_minimum=0)

    assert rule.json_schema() == {"type": "number", "exclusiveMinimum": 0}
    _assert_agree(rule.json_schema(), rule, False)


def test_update_field_schema_agrees_with_rules():
    schemas = property_schemas()
    for cls in WIDGET_TYPES:
        for name, rule in cls.PROPERTY_RULES.items():
            if name in schemas:
                _assert_agree(schemas[name], rule, name in cls.CLEARABLE_PROPERTIES)


@pytest.mark.parametrize(
    ("cls", "name"),
    [(cls, name) for cls in WIDGET_TYPES for name in sorted(cls.CLEARABLE_PROPERTIES)],
)
def test_clearable_property_queues_null_from_cli(cls, name):
    widget = cls("field")
    given = _cli_value(property_schemas()[name], None)

    assert given is not None
    assert given["value"] is None
    setattr(widget, name, given["value"])

    assert getattr(widget, name) is None
    assert widget.hooks_to_trigger == [(widget.SET_ATTR_TRIGGER_HOOK_MAP[name], None)]


def test_rename_schema_agrees_with_rules():
    schema = rename_options_schema()["properties"]
    for name, rule in RENAME_ARGUMENT_RULES.items():
        _assert_agree(schema[name], rule, False)


@pytest.mark.parametrize(
    ("cls", "arguments", "valid"),
    [
        (Fields.TextField, {"comb": True}, False),
        (Fields.TextField, {"comb": True, "max_length": None}, False),
        (Fields.TextField, {"comb": True, "max_length": 4}, True),
        (Fields.TextField, {"comb": False}, True),
        (Annotations.LinkAnnotation, {}, False),
        (Annotations.LinkAnnotation, {"uri": "u", "page": 1}, False),
        (Annotations.LinkAnnotation, {"uri": "u", "page": None}, True),
        (Annotations.LinkAnnotation, {"uri": None, "page": 2}, True),
    ],
)
def test_create_schema_combinations_agree(cls, arguments, valid):
    # what check_combination requires, which the schema's conditions say
    base = {"page_number": 1, "x": 1, "y": 1}
    if cls is Fields.TextField:
        base["name"] = "new"
    obj = cls(**base, **arguments)
    try:
        obj.check_arguments(0, 3)
        accepted = True
    except InvalidInputError:
        accepted = False

    assert accepted is valid
    assert (_cli_value(cls.json_schema(3), {**base, **arguments}) is not None) is valid


def _run(*args):
    # wide enough that messages aren't wrapped
    return runner.invoke(cli_app, [str(each) for each in args], env={"COLUMNS": "250"})


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("args", "messages"),
    [
        # the library fills numbers, which the schema rejected
        (["--test", "100"], None),
        (["--check", "1"], ["check: 1 is not of type 'boolean'"]),
        (["--check", "yes"], None),  # YAML reads yes as true
        (["--test", ".nan"], ["test: nan is not of type 'string', 'number'"]),
    ],
)
def test_fill_values_follow_rules(template_stream, tmp_path, args, messages):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)
    output = tmp_path / "output.pdf"

    result = _run("fill", pdf, *args, "-o", output)

    if messages is None:
        assert result.exit_code == 0, result.output
        key = args[0][2:]
        assert PdfWrapper(str(output)).data[key] == {"test": "100", "check": True}[key]
    else:
        assert_cli_error(result, *messages, output_path=str(output))


@pytest.mark.cli_test
def test_fill_text_longer_than_max_length(
    sample_template_with_max_length_text_field, tmp_path
):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(sample_template_with_max_length_text_field)
    output = tmp_path / "output.pdf"

    result = _run("fill", pdf, "--LastName", "XXXXXXXXX", "-o", output)

    assert_cli_error(
        result, "LastName: 'XXXXXXXXX' is too long", output_path=str(output)
    )


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("field", "options", "expected"),
    [
        # a property is cleared with null
        ("test", ["--tooltip", "null"], ("tooltip", None)),
        ("test", ["--alignment", "null"], ("alignment", None)),
    ],
)
def test_update_field_clears_property(
    template_stream, tmp_path, field, options, expected
):
    pdf = tmp_path / "input.pdf"
    obj = PdfWrapper(template_stream)
    obj.widgets[field].tooltip = "tip"
    obj.widgets[field].alignment = 1
    pdf.write_bytes(obj.read())
    output = tmp_path / "output.pdf"

    result = _run("update", "field", pdf, "--field", field, *options, "-o", output)

    assert result.exit_code == 0, result.output
    name, value = expected
    assert getattr(PdfWrapper(str(output)).widgets[field], name) == value


@pytest.mark.cli_test
def test_update_field_empty_choices(sample_template_with_dropdown, tmp_path):
    # the library supports a dropdown without choices, which the schema rejected
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(sample_template_with_dropdown)
    output = tmp_path / "output.pdf"

    result = _run(
        "update", "field", pdf, "--field", "dropdown_1", "--choices", "[]", "-o", output
    )

    assert result.exit_code == 0, result.output
    assert PdfWrapper(str(output)).widgets["dropdown_1"].choices == ()


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("command", "data", "check"),
    [
        # arguments the library takes, which the CLI didn't
        (
            "annotation",
            {
                "highlight": [
                    {
                        "page_number": 1,
                        "x": 1,
                        "y": 1,
                        "width": 9,
                        "height": 9,
                        "contents": "note",
                    }
                ]
            },
            lambda output: _last_annotation(output)["/Contents"] == "note",
        ),
        (
            "annotation",
            {"text": [{"page_number": 1, "x": 1, "y": 1, "width": 30, "height": 40}]},
            lambda output: (
                [float(each) for each in _last_annotation(output)["/Rect"]]
                == [1, 1, 31, 41]
            ),
        ),
        # null leaves an argument at its default
        (
            "field",
            {
                "text": [
                    {
                        "name": "new",
                        "page_number": 1,
                        "x": 1,
                        "y": 1,
                        "font": None,
                        "tooltip": None,
                    }
                ]
            },
            lambda output: "new" in PdfWrapper(str(output)).widgets,
        ),
    ],
)
def test_create_accepts_what_library_accepts(
    template_stream, tmp_path, command, data, check
):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)
    data_path = tmp_path / "data.json"
    data_path.write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "output.pdf"

    result = _run("create", command, pdf, "-f", data_path, "-o", output)

    assert result.exit_code == 0, result.output
    assert check(output)


def _last_annotation(path):
    return PdfReader(str(path)).pages[0]["/Annots"][-1].get_object()


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("data", "messages"),
    [
        # a comb field needs a maximum length, which the library rejected after
        (
            {"text": [{"name": "c", "page_number": 1, "x": 1, "y": 1, "comb": True}]},
            ["text.0: 'max_length' is a required property"],
        ),
        # crashed with an OverflowError traceback when the field was written
        (
            {"text": [{"name": "c", "page_number": 1, "x": 10**400, "y": 1}]},
            ["text.0.x:"],
        ),
        # one y for each x, which JSON Schema can't compare, so the library checks it
        (
            {"radio": [{"name": "r", "page_number": 1, "x": [1, 2], "y": [1, 2, 3]}]},
            ["'x' and 'y' must have the same number of items, not 2 and 3."],
        ),
    ],
)  # fmt: skip
def test_create_field_rejects_what_library_rejects(
    template_stream, tmp_path, data, messages
):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)
    data_path = tmp_path / "data.yaml"
    data_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    output = tmp_path / "output.pdf"

    result = _run("create", "field", pdf, "-f", data_path, "-o", output)

    assert_cli_error(
        result, "Invalid value for --file", *messages, output_path=str(output)
    )


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("args", "messages"),
    [
        # options without a range reach the library, which rejects them
        (
            ["create", "blank", "--height", "inf", "-o", "{output}"],
            ["Invalid value: BlankPage argument 'height' must be finite, not inf."],
        ),
        (
            [
                "update",
                "bounds",
                "{input}",
                "--field",
                "test",
                "--x",
                "inf",
                "-o",
                "{output}",
            ],
            ["Invalid value", "must be finite, not inf."],
        ),
        (
            [
                "update",
                "bounds",
                "{input}",
                "--field",
                "test",
                "--y",
                "nan",
                "-o",
                "{output}",
            ],
            ["Invalid value", "must be finite, not nan."],
        ),
    ],
)
def test_non_finite_options(template_stream, tmp_path, args, messages):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)
    output = tmp_path / "output.pdf"

    result = _run(*(each.format(input=pdf, output=output) for each in args))

    assert_cli_error(result, *messages, output_path=str(output))


@pytest.mark.cli_test
def test_rename_index_follows_widgets(static_pdfs, tmp_path):
    # the index of one of the field's widgets, which was ignored when it wasn't
    output = tmp_path / "output.pdf"
    pdf = os.path.join(static_pdfs, "733.pdf")

    result = _run(
        "update", "rename", pdf, "--field", "Description[0]",
        "--new_key", "renamed", "--index", "10", "-o", output,
    )  # fmt: skip

    assert_cli_error(
        result, "index: 10 is greater than the maximum of 9", output_path=str(output)
    )

    result = _run(
        "update", "rename", pdf, "--field", "Description[0]",
        "--new_key", "renamed", "--index", "9", "-o", output,
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "renamed" in PdfWrapper(str(output)).widgets


@pytest.mark.cli_test
def test_fill_unreadable_image(sample_template_with_image_field, tmp_path):
    # a traceback before, without the field
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(sample_template_with_image_field)
    image = tmp_path / "image.png"
    image.write_bytes(b"not an image")
    output = tmp_path / "output.pdf"

    result = _run("fill", pdf, "--image_1", image, "-o", output)

    assert_cli_error(
        result,
        "Invalid value for form field options: Image field 'image_1':",
        "cannot identify image file",
        output_path=str(output),
    )


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("entry", "kept"),
    [
        ("plain", True),
        ({}, True),
        ({"draw_on_page": False}, True),
        ({"draw_on_page": True}, False),
        ({"draw_on_page": True, "preserve_aspect_ratio": True}, False),
    ],
    ids=["plain", "omitted", "false", "true", "true-with-aspect-ratio"],
)
@pytest.mark.parametrize("readonly", [False, True], ids=["editable", "readonly"])
def test_fill_image_draw_on_page(
    sample_template_with_image_field, image_samples, tmp_path, entry, kept, readonly
):
    # a plain path or an entry without draw_on_page keeps the image field,
    # which --readonly makes read-only, and draw_on_page: true draws it
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(sample_template_with_image_field)
    image = os.path.join(image_samples, "small_icon.png")
    data = tmp_path / "data.yaml"
    value = image if entry == "plain" else {"path": image, **entry}
    data.write_text(yaml.safe_dump({"image_1": value}))
    output = tmp_path / "output.pdf"

    flags = ["--readonly"] if readonly else []
    result = _run("fill", pdf, "-f", data, *flags, "-o", output)

    assert result.exit_code == 0, result.output
    expected = PdfWrapper(sample_template_with_image_field)
    if entry != "plain":
        for name, setting in entry.items():
            setattr(expected.widgets["image_1"], name, setting)
    expected.fill({"image_1": image}, readonly=readonly)
    filled = PdfWrapper(str(output))
    assert ("image_1" in filled.widgets) is kept
    assert page_contents(filled) == page_contents(expected)
    if kept:
        assert filled.widgets["image_1"].readonly is readonly
        assert filled.data["image_1"] is None


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("template", "key", "entry", "message"),
    [
        (
            "sample_template_with_image_field.pdf",
            "image_1",
            {"draw_on_page": 1},
            "image_1.draw_on_page: 1 is not of type 'boolean'",
        ),
        (
            "sample_template_with_image_field.pdf",
            "image_1",
            {"draw_on_page": "maybe"},
            "image_1.draw_on_page: 'maybe' is not of type 'boolean'",
        ),
        (
            "sample_template_with_image_field.pdf",
            "image_1",
            {"draw_on_page": None},
            "image_1.draw_on_page: None is not of type 'boolean'",
        ),
        (
            os.path.join("signature", "sample_template_with_signature.pdf"),
            "signature",
            {"draw_on_page": 1},
            # a signature field's entry shows none of its values
            "signature.draw_on_page: the value is not of type 'boolean'",
        ),
        (
            "sample_template.pdf",
            "test",
            {"draw_on_page": True},
            "Invalid YAML file at test:",
        ),
    ],
    ids=["number", "string", "null", "signature", "text"],
)
def test_fill_rejects_draw_on_page(
    pdf_samples, image_samples, tmp_path, template, key, entry, message
):
    # draw_on_page takes true or false, and only image and signature fields
    # take it
    data = tmp_path / "data.yaml"
    image = os.path.join(image_samples, "small_icon.png")
    data.write_text(yaml.safe_dump({key: {"path": image, **entry}}))
    output = tmp_path / "output.pdf"

    result = _run("fill", os.path.join(pdf_samples, template), "-f", data, "-o", output)

    assert_cli_error(result, message, output_path=str(output))


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ({"enum": ["a"]}, "Invalid CLI options at value: the value is not valid"),
        ({"type": "integer"}, "Invalid CLI options at value: the value is not of type"),
    ],
    ids=["no-type", "type"],
)
def test_hidden_entry_error_shows_no_value(schema, message):
    # an entry whose values errors don't show, such as a signature field's,
    # gets a message without them, even for a rule without a type
    with pytest.raises(typer.BadParameter) as error:
        load_data_options(
            ["--value", "EXAMPLE-VALUE"],
            {"type": "object", "properties": {"value": schema}},
            "value",
            signatures={"value"},
        )

    assert error.value.message.startswith(message)
    assert "EXAMPLE-VALUE" not in error.value.message
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


@pytest.mark.cli_test
def test_write_failure_is_reported(template_stream, tmp_path, monkeypatch):
    # a traceback before
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)

    def fail(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", str(tmp_path))

    monkeypatch.setattr("PyPDFForm._lib.operations.output.NamedTemporaryFile", fail)
    result = _run("fill", pdf, "--test", "a")

    assert_cli_error(
        result, "Error: Cannot write the PDF: [Errno 13] Permission denied", exit_code=1
    )
    assert pdf.read_bytes() == template_stream


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("name", "shown"),
    [("a\nb", "'a\\nb'"), ("a\\nb", "'a\\\\nb'")],
    ids=["line-break", "backslash"],
)
def test_missing_field_name_is_one_line(template_stream, tmp_path, name, shown):
    # a name with a line break reads unlike one with a backslash and an "n"
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)

    result = _run("update", "field", pdf, "--field", name, "--required", "true")

    assert_cli_error(result, f"Form field {shown} does not exist.")


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("key", "shown"),
    [
        ("Review\nSignature", "Review\\nSignature"),
        ("Review\\nSignature", "Review\\\\nSignature"),
    ],
    ids=["line-break", "backslash"],
)
def test_schema_error_path_tells_look_alike_names_apart(
    tmp_path, look_alike_template, key, shown
):
    result = run_fill(
        tmp_path,
        look_alike_template,
        {key: {"path": "image.png", "draw_on_page": "yes"}},
    )

    assert_cli_error(
        result,
        f"Invalid YAML file at {shown}.draw_on_page: the value is not of type "
        "'boolean'",
        output_path=str(tmp_path / "output.pdf"),
    )


@pytest.mark.cli_test
def test_fill_skips_option_without_on_state_in_schema(
    template_with_radiobutton_stream, tmp_path
):
    # the schema leaves the option out, and offers the others
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(
        change_widgets(
            template_with_radiobutton_stream,
            {
                "radio_1": lambda annot: (
                    delattr(annot, "AP") if "/1" in annot.AP.N else None
                )
            },
        )
    )
    output = tmp_path / "output.pdf"

    result = _run("fill", pdf, "--radio_1", "0", "-o", output)

    assert result.exit_code == 0, result.output
    assert PdfWrapper(str(output)).data["radio_1"] == 0


@pytest.mark.cli_test
@pytest.mark.parametrize("use_file", [False, True])
def test_fill_null_leaves_value(template_stream, tmp_path, use_file):
    # None leaves a field as it is, which the schema rejected
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(PdfWrapper(template_stream).fill({"test": "kept"}).read())
    output = tmp_path / "output.pdf"
    if use_file:
        data_path = tmp_path / "data.json"
        data_path.write_text(json.dumps({"test": None, "test_2": "new"}))
        args = ["-f", data_path]
    else:
        args = ["--test", "null", "--test_2", "new"]

    result = _run("fill", pdf, *args, "-o", output)

    assert result.exit_code == 0, result.output
    data = PdfWrapper(str(output)).data
    assert (data["test"], data["test_2"]) == ("kept", "new")
