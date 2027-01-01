import json
import os
import shutil

import pytest
import typer
from pikepdf import String
from typer.testing import CliRunner

from PyPDFForm import Fields, PdfWrapper
from PyPDFForm._cli.common import library_errors
from PyPDFForm._cli.root import cli_app
from PyPDFForm._lib.core.errors import (
    InvalidInputValueError,
    InvalidOperationValueError,
    OutputOSError,
    UnsupportedFeatureValueError,
    signed_pdf_error,
)
from tests.support.builders import (
    change_widgets,
    group_fields,
    make_batch_signed,
    make_signed,
    nest_fields,
    with_parent_cycle,
    with_value_above,
    without_default_appearance,
    write_invalid_json,
    write_invalid_yaml,
)
from tests.support.checks import assert_cli_error

runner = CliRunner()


@pytest.mark.cli_test
def test_root_command_no_arg_help():
    result = runner.invoke(cli_app)

    assert_cli_error(result, "Work with PDF forms from the command line.", "Usage:")
    assert "main" not in result.output


@pytest.mark.cli_test
def test_fill_nonexistent_input_pdf(json_samples):
    result = runner.invoke(
        cli_app,
        [
            "fill",
            "missing.pdf",
            "-f",
            os.path.join(json_samples, "test_fill_text_check.json"),
        ],
    )

    assert_cli_error(result, "does not exist")


@pytest.mark.cli_test
def test_fill_wrong_known_field_type(pdf_samples, tmp_path):
    data_path = write_invalid_json(tmp_path, '{"check": "yes"}')
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(result, "Invalid JSON file at check", output_path=output_path)


@pytest.mark.cli_test
def test_fill_malformed_yaml(pdf_samples, tmp_path):
    data_path = write_invalid_yaml(tmp_path, "test: [")
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(result, "Invalid YAML file", output_path=output_path)


@pytest.mark.cli_test
def test_fill_yaml_schema_error(pdf_samples, tmp_path):
    data_path = write_invalid_yaml(tmp_path, 'check: "yes"')
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(result, "Invalid YAML file at check", output_path=output_path)


@pytest.mark.cli_test
def test_fill_malformed_dynamic_options(pdf_samples):
    for options in (("--check",), ("xxcheck", "true")):
        result = runner.invoke(
            cli_app,
            [
                "fill",
                os.path.join(pdf_samples, "sample_template.pdf"),
                *options,
            ],
        )

        assert_cli_error(result, "Invalid value for form field options")


@pytest.mark.cli_test
def test_create_extract_start_after_end(pdf_samples, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "extract",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "-o",
            output_path,
            "--start",
            "3",
            "--end",
            "1",
        ],
    )

    assert_cli_error(
        result,
        "End page must be greater than or equal to start",
        "page.",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_create_field_malformed_json(pdf_samples, tmp_path):
    data_path = write_invalid_json(tmp_path, '{"text": [')
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "field",
            os.path.join(pdf_samples, "dummy.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(result, "Invalid JSON file", output_path=output_path)


@pytest.mark.cli_test
def test_create_field_schema_error(pdf_samples, tmp_path):
    data_path = write_invalid_json(
        tmp_path,
        (
            '{"text": [{"name": "new_text", "page_number": 1, '
            '"x": 1, "y": 1, "alignment": 3}]}'
        ),
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "field",
            os.path.join(pdf_samples, "dummy.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(
        result,
        "Invalid JSON file at text.0.alignment",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_create_dynamic_options_require_supported_type(pdf_samples):
    result = runner.invoke(
        cli_app,
        [
            "create",
            "field",
            os.path.join(pdf_samples, "dummy.pdf"),
            "--type",
            "unsupported",
        ],
    )

    assert_cli_error(result, "Invalid value for")


@pytest.mark.cli_test
def test_create_raw_schema_error(pdf_samples, tmp_path):
    data_path = write_invalid_json(
        tmp_path,
        '{"text": [{"text": "hello", "page_number": "1", "x": 1, "y": 1}]}',
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "raw",
            os.path.join(pdf_samples, "dummy.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(
        result,
        "Invalid JSON file at text.0.page_number",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_create_annotation_rejects_multiple_link_destinations(pdf_samples, tmp_path):
    data_path = write_invalid_json(
        tmp_path,
        (
            '{"link": [{"page_number": 1, "x": 1, "y": 1, '
            '"width": 10, "height": 10, "uri": "https://example.com", "page": 2}]}'
        ),
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "annotation",
            os.path.join(pdf_samples, "dummy.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(result, "Invalid JSON file at link.0", output_path=output_path)


@pytest.mark.cli_test
@pytest.mark.parametrize("use_file", [False, True])
def test_create_annotation_link_page_out_of_range(pdf_samples, tmp_path, use_file):
    output_path = os.path.join(tmp_path, "output.pdf")
    link = {"page_number": 1, "x": 1, "y": 1, "width": 10, "height": 10, "page": 2}
    if use_file:
        data_path = tmp_path / "data.json"
        data_path.write_text(json.dumps({"link": [link]}), encoding="utf-8")
        args = ["-f", str(data_path)]
    else:
        args = ["--type", "link"]
        for k, v in link.items():
            args += [f"--{k}", str(v)]

    result = runner.invoke(
        cli_app,
        [
            "create",
            "annotation",
            os.path.join(pdf_samples, "dummy.pdf"),
            *args,
            "-o",
            output_path,
        ],
    )

    # the schema is made for the PDF, so it has its pages
    assert_cli_error(
        result,
        "Invalid value",
        "page: 2 is",
        "than the maximum of 1",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_create_grid_invalid_range(pdf_samples):
    result = runner.invoke(
        cli_app,
        ["create", "grid", os.path.join(pdf_samples, "dummy.pdf"), "--red", "2"],
    )

    # the range message itself depends on the installed Typer version
    assert_cli_error(result, "Invalid value for")


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("margin", "message"),
    [
        # a margin of 0 drew lines without end
        ("0", "greater than 0, not 0."),
        ("-5", "greater than 0, not -5."),
        ("-0.5", "greater than 0, not -0.5."),
        # too many labels to hold in memory
        ("0.125", "not 32,051,865."),
    ],
)
def test_create_grid_invalid_margin(pdf_samples, tmp_path, margin, message):
    output_path = os.path.join(tmp_path, "output.pdf")
    result = runner.invoke(
        cli_app,
        [
            "create",
            "grid",
            os.path.join(pdf_samples, "dummy.pdf"),
            "--margin",
            margin,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(
        result,
        "Invalid value for --margin",
        message,
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_create_field_page_out_of_range(pdf_samples, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")
    result = runner.invoke(
        cli_app,
        [
            "create",
            "field",
            os.path.join(pdf_samples, "dummy.pdf"),
            "--type",
            "text",
            "--name",
            "new",
            "--page_number",
            "2",
            "--x",
            "1",
            "--y",
            "1",
            "-o",
            output_path,
        ],
    )

    assert_cli_error(
        result,
        "Invalid value for field options",
        "Invalid CLI options at page_number: 2 is",
        "greater than the maximum of 1",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_inspect_location_unknown_field(pdf_samples):
    result = runner.invoke(
        cli_app,
        [
            "inspect",
            "location",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "--field",
            "missing_name",
        ],
    )

    assert_cli_error(result, "Form field 'missing_name' does not exist")


@pytest.mark.cli_test
def test_update_version_invalid_version(pdf_samples):
    result = runner.invoke(
        cli_app,
        [
            "update",
            "version",
            os.path.join(pdf_samples, "dummy.pdf"),
            "--version",
            "3.0",
        ],
    )

    assert_cli_error(result, "is not one of")


@pytest.mark.cli_test
def test_update_rename_rejects_full_widget_name_option(pdf_samples, tmp_path):
    data_path = write_invalid_json(
        tmp_path,
        '[{"Gain de 2 classes.0": {"new_key": "new_name"}}]',
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "--use-full-widget-name",
            "update",
            "rename",
            os.path.join(pdf_samples, "sample_template_with_full_key.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(
        result,
        "Renaming form fields",
        "supported when",
        output_path=output_path,
    )


@pytest.mark.cli_test
@pytest.mark.parametrize("subcommand", ["rename", "field"])
def test_update_dynamic_options_require_field(pdf_samples, subcommand):
    result = runner.invoke(
        cli_app,
        [
            "update",
            subcommand,
            os.path.join(pdf_samples, "sample_template.pdf"),
        ],
    )

    assert_cli_error(result, "Invalid value")


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("data", "path"),
    [
        ('{"test": {"alignment": 3}}', "test.alignment"),
        ('{"test": {"max_length": 0}}', "test.max_length"),
    ],
)
def test_update_field_schema_error(pdf_samples, tmp_path, data, path):
    data_path = write_invalid_json(tmp_path, data)
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "update",
            "field",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
        ],
    )

    assert_cli_error(result, f"Invalid JSON file at {path}", output_path=output_path)


@pytest.mark.cli_test
def test_update_field_unsupported_property_option(pdf_samples, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "update",
            "field",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "--field",
            "check",
            "--max_length",
            "5",
            "-o",
            output_path,
        ],
    )

    assert_cli_error(
        result,
        "Checkbox field 'check' does not support property",
        "'max_length'",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_update_field_unsupported_property_file(pdf_samples, font_samples, tmp_path):
    pdf_path = os.path.join(tmp_path, "sample_template.pdf")
    shutil.copyfile(os.path.join(pdf_samples, "sample_template.pdf"), pdf_path)
    with open(pdf_path, "rb") as f:
        expected = f.read()

    data = {
        "test": {
            "font": os.path.join(font_samples, "LiberationSerif-Regular.ttf"),
            "max_length": 2,
        },
        "check": {"size": 20, "max_length": 5},
    }
    data_path = tmp_path / "data.json"
    data_path.write_text(json.dumps(data), encoding="utf-8")

    result = runner.invoke(cli_app, ["update", "field", pdf_path, "-f", str(data_path)])

    assert_cli_error(
        result,
        "Checkbox field 'check' does not support property",
        "'max_length'",
    )
    with open(pdf_path, "rb") as f:
        assert f.read() == expected

    del data["check"]["max_length"]
    data_path.write_text(json.dumps(data), encoding="utf-8")

    result = runner.invoke(cli_app, ["update", "field", pdf_path, "-f", str(data_path)])

    assert result.exit_code == 0
    widgets = PdfWrapper(pdf_path).widgets
    assert widgets["test"].max_length == 2
    assert widgets["check"].width == widgets["check"].height == 20


@pytest.mark.cli_test
def test_update_script_invalid_event(pdf_samples, js_samples):
    result = runner.invoke(
        cli_app,
        [
            "update",
            "script",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "--script",
            os.path.join(js_samples, "test_file_path_scripts.js"),
            "--event",
            "close",
        ],
    )

    assert_cli_error(result)


@pytest.mark.cli_test
def test_update_field_invalid_operation(sample_template_with_dropdown, tmp_path):
    # the new choices clear the selection, which "outer", shared with other
    # fields, would still give "dropdown_1"
    pdf_path = tmp_path / "input.pdf"
    original = with_value_above(
        sample_template_with_dropdown, ("dropdown_1",), "foo", "bar"
    )
    pdf_path.write_bytes(original)
    data_path = tmp_path / "data.json"
    data_path.write_text(json.dumps({"dropdown_1": {"choices": ["foo", "x"]}}))

    result = runner.invoke(
        cli_app, ["update", "field", str(pdf_path), "-f", str(data_path)]
    )

    assert_cli_error(
        result,
        "Invalid value for --file: Dropdown field 'dropdown_1': Cannot remove /V:",
    )
    assert pdf_path.read_bytes() == original


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("build", "key"),
    [
        (lambda s: nest_fields(s, {"test": String("")}, "/Ff"), "test"),
        (lambda s: group_fields(s, ("check",), "/Ff", String("")), "check"),
    ],
    ids=["text", "checkbox"],
)
def test_inspect_unsupported_feature(template_stream, tmp_path, build, key):
    pdf_path = tmp_path / "input.pdf"
    pdf_path.write_bytes(build(template_stream))

    result = runner.invoke(cli_app, ["inspect", "data", str(pdf_path)])

    assert_cli_error(
        result,
        f"Error: Field '{key}': Cannot read the field flags: /Ff '' is not a number.",
        exit_code=1,
    )


@pytest.mark.cli_test
def test_fill_radio_option_without_on_state(template_with_radiobutton_stream, tmp_path):
    pdf_path = tmp_path / "input.pdf"
    pdf_path.write_bytes(
        change_widgets(
            template_with_radiobutton_stream,
            {
                "radio_1": lambda annot: (
                    delattr(annot, "AP") if "/1" in annot.AP.N else None
                )
            },
        )
    )
    output_path = tmp_path / "output.pdf"

    result = runner.invoke(
        cli_app, ["fill", str(pdf_path), "--radio_1", "1", "-o", str(output_path)]
    )

    # the schema leaves the option out, so it is rejected as invalid input
    assert_cli_error(
        result,
        "Invalid value for form field options",
        "Invalid CLI options at radio_1: 1 is",
        "not one of [0, None]",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_remove_field_unsupported_feature(template_stream, tmp_path):
    pdf_path = tmp_path / "input.pdf"
    original = with_parent_cycle(template_stream, "test")
    pdf_path.write_bytes(original)

    result = runner.invoke(
        cli_app, ["remove", "field", str(pdf_path), "--field", "test"]
    )

    assert_cli_error(
        result,
        "Error: Field 'test': Cannot remove the field: the /Parent chain",
        exit_code=1,
    )
    assert pdf_path.read_bytes() == original


@pytest.mark.cli_test
def test_unexpected_error_is_not_reported(pdf_samples, tmp_path, monkeypatch):
    error = RuntimeError("injected")

    def fail(*_args):
        raise error

    monkeypatch.setattr(
        "PyPDFForm._lib.operations.style.text.update_text_field_font_size", fail
    )
    output_path = tmp_path / "output.pdf"

    result = runner.invoke(
        cli_app,
        [
            "update",
            "field",
            os.path.join(pdf_samples, "sample_template.pdf"),
            "--field",
            "test",
            "--font_size",
            "14",
            "-o",
            str(output_path),
        ],
    )

    assert result.exit_code == 1
    assert result.exception is error
    assert not output_path.exists()


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("error", "reported", "param_hint"),
    [
        (InvalidInputValueError("input"), typer.BadParameter, "--file"),
        (InvalidOperationValueError("operation"), typer.BadParameter, "--operation"),
        (UnsupportedFeatureValueError("feature"), typer.Exit, None),
        (OutputOSError("output"), typer.Exit, None),
    ],
)
def test_library_errors_keep_cause(error, reported, param_hint):
    with pytest.raises(reported) as raised, library_errors("--file", "--operation"):
        raise error

    assert raised.value.__cause__ is error
    if reported is typer.BadParameter:
        assert raised.value.param_hint == param_hint
        assert raised.value.message == str(error)
    else:
        assert raised.value.exit_code == 1


@pytest.mark.cli_test
def test_cli_error_with_line_break_in_field_name(template_stream, tmp_path):
    # "Billing\naddress" has no /DA, so its font size can't change
    original = change_widgets(
        without_default_appearance(template_stream, "test"),
        {"test": lambda annot: setattr(annot, "T", String("Billing\naddress"))},
    )
    pdf_path = tmp_path / "input.pdf"
    pdf_path.write_bytes(original)
    data_path = tmp_path / "data.json"
    data_path.write_text(json.dumps({"Billing\naddress": {"font_size": 20}}))

    result = runner.invoke(
        cli_app, ["update", "field", str(pdf_path), "-f", str(data_path)]
    )

    assert result.exit_code == 1
    assert result.output == (
        "Error: Text field 'Billing\\naddress': Cannot change /DA: neither the "
        "field nor the form sets one.\n"
    )
    assert pdf_path.read_bytes() == original


@pytest.mark.cli_test
@pytest.mark.parametrize("line_break", list("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"))
def test_library_errors_escape_line_breaks(line_break, capsys):
    message = f"a{line_break}b"
    escaped = line_break.encode("unicode_escape").decode("ascii")

    with pytest.raises(typer.BadParameter) as raised, library_errors("--file"):
        raise InvalidInputValueError(message)
    assert raised.value.message == f"a{escaped}b"

    with pytest.raises(typer.Exit), library_errors():
        raise UnsupportedFeatureValueError(message)
    assert capsys.readouterr().err == f"Error: a{escaped}b\n"


@pytest.mark.cli_test
def test_library_errors_invalid_operation_defaults_to_input_hint():
    error = InvalidOperationValueError("operation")

    with pytest.raises(typer.BadParameter) as raised, library_errors("--file"):
        raise error

    assert raised.value.param_hint == "--file"


@pytest.mark.cli_test
def test_create_merge_errors(pdf_samples, tmp_path):
    template = os.path.join(pdf_samples, "sample_template.pdf")
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        ["create", "merge", template, template, "-o", output_path]
        + ["--fail-on-duplicate-names"],
    )

    assert_cli_error(
        result,
        "Invalid value for --fail-on-duplicate-names",
        "input 1 has 'test'",
        output_path=output_path,
    )


@pytest.mark.cli_test
def test_library_errors_signed_pdf_names_no_parameter():
    # the PDF can't change, whatever the options and the data file say
    error = signed_pdf_error("Cannot fill fields")

    with (
        pytest.raises(typer.BadParameter) as raised,
        library_errors("--file", "--fail-on-duplicate-names"),
    ):
        raise error

    assert raised.value.param_hint is None


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["create", "extract", "{pdf}"], "Cannot extract page 1"),
        (["create", "merge", "{pdf}", "{other}"], "Cannot merge PdfArray item 0"),
        (
            ["create", "merge", "{other}", "{pdf}", "--fail-on-duplicate-names"],
            "Cannot merge PdfArray item 1",
        ),
        (["create", "field", "{pdf}", "-f", "{empty}"], "Cannot create fields"),
        (["create", "raw", "{pdf}", "-f", "{empty}"], "Cannot draw on the pages"),
        (["create", "annotation", "{pdf}", "-f", "{empty}"], "Cannot add annotations"),
        (["create", "grid", "{pdf}"], "Cannot draw a coordinate grid"),
        (["fill", "{pdf}", "-f", "{data}"], "Cannot fill fields"),
        (["fill", "{pdf}", "-f", "{empty}"], "Cannot fill fields"),
        (["remove", "field", "{pdf}", "--field", "signature"], "Cannot remove fields"),
        (["update", "title", "{pdf}", "--title", ""], "Cannot set the title"),
        (
            ["update", "version", "{pdf}", "--version", "1.7"],
            "Cannot change the version",
        ),
        (
            ["update", "bounds", "{pdf}", "--field", "signature"],
            "Signature field 'signature' property 'x'",
        ),
        (
            ["update", "field", "{pdf}", "--field", "signature", "--readonly", "true"],
            "Cannot update fields",
        ),
        (["update", "field", "{pdf}", "--field", "signature"], "Cannot update fields"),
        (["update", "field", "{pdf}", "-f", "{empty}"], "Cannot update fields"),
        (["update", "field", "{pdf}", "-f", "{no_properties}"], "Cannot update fields"),
        (
            ["update", "field", "{pdf}", "--field", "missing", "--readonly", "true"],
            "Cannot update fields",
        ),
        (["update", "rename", "{pdf}", "-f", "{no_renames}"], "Cannot rename fields"),
        (
            ["update", "script", "{pdf}", "--script", "{script}"],
            "Cannot set the document-open JavaScript",
        ),
    ],
    ids=[
        "create-extract",
        "create-merge",
        "create-merge-fail-on-duplicate-names",
        "create-field-none",
        "create-raw-none",
        "create-annotation-none",
        "create-grid",
        "fill",
        "fill-none",
        "remove-field",
        "update-title-empty",
        "update-version",
        "update-bounds-none",
        "update-field",
        "update-field-no-option",
        "update-field-empty-file",
        "update-field-no-properties",
        "update-field-missing-field",
        "update-rename-none",
        "update-script",
    ],
)
@pytest.mark.parametrize("batch", [False, True], ids=["one", "batch"])
def test_signed_pdf_cli_changes(
    sample_template_with_signature, template_stream, tmp_path, command, message, batch
):
    # each command that writes a PDF, with the fewest arguments it takes,
    # exits with status 2 without naming an option, and writes nothing; the
    # PDF has one signature, or two that one fill made, as #2395 makes them
    signed = (
        make_batch_signed(
            PdfWrapper(sample_template_with_signature)
            .bulk_create_fields(
                [Fields.SignatureField("second", 1, 300, 50, width=200, height=60)]
            )
            .read()
        )
        if batch
        else make_signed(sample_template_with_signature)
    )
    paths = {"pdf": tmp_path / "signed.pdf", "other": tmp_path / "other.pdf"}
    paths["pdf"].write_bytes(signed)
    paths["other"].write_bytes(template_stream)
    for name, content in {
        "data": {"signature": None},
        "empty": {},
        "no_properties": {"signature": {}},
        "no_renames": [],
    }.items():
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(content))
    paths["script"] = tmp_path / "script.js"
    paths["script"].write_text("app.alert('hello');")
    output = tmp_path / "output.pdf"
    output.write_bytes(b"old")

    # wide enough that the message isn't wrapped
    result = runner.invoke(
        cli_app,
        [each.format(**paths) for each in command] + ["-o", str(output)],
        env={"COLUMNS": "250"},
    )

    assert_cli_error(result, f"Invalid value: {message}", "since the PDF is signed")
    assert output.read_bytes() == b"old"
    assert paths["pdf"].read_bytes() == signed
