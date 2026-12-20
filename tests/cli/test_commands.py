# -*- coding: utf-8 -*-

import json
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject
from typer.testing import CliRunner

from PyPDFForm import PdfWrapper
from PyPDFForm.cli.common import load_data_file
from PyPDFForm.cli.root import cli_app
from PyPDFForm.cli.schemas.update import RENAME_SCHEMA
from PyPDFForm.lib.constants import (
    DA,
    AcroForm,
    T,
)
from tests.support.builders import (
    get_field,
    page_annotations,
    save,
    text_fields,
    with_catalog_extras,
    without_default_appearance,
    without_test_name,
)
from tests.support.checks import (
    assert_cli_error,
    describe_catalog,
    get_named_targets,
    without_duplicate_keys,
)


@pytest.mark.cli_test
def test_cli_font_size_of_acroform_default_appearance(template_stream, tmp_path):
    # the field's /DA is the AcroForm default, which raised KeyError('/DA')
    writer = PdfWriter(BytesIO(template_stream))
    field = next(
        annot.get_object()
        for annot in page_annotations(writer.pages[0])
        if annot.get_object().get(T) == "test"
    )
    writer.root_object[AcroForm][NameObject(DA)] = field[DA]
    del field[DA]
    path = tmp_path / "input.pdf"
    with open(path, "wb") as f:
        writer.write(f)

    result = CliRunner().invoke(
        cli_app, ["update", "field", str(path), "--field", "test", "--font_size", "14"]
    )

    assert result.exit_code == 0, result.output
    reader = PdfReader(path)
    widget = next(
        annot.get_object()
        for annot in page_annotations(reader.pages[0])
        if annot.get_object().get(T) == "test"
    )
    assert widget[DA] == "/Arial 14 Tf 0 g"
    assert reader.root_object[AcroForm][DA] == "/Arial 0 Tf 0 g"


@pytest.mark.cli_test
def test_cli_font_size_without_default_appearance(template_stream, tmp_path):
    original = without_default_appearance(template_stream, "test")
    path = tmp_path / "input.pdf"
    path.write_bytes(original)

    result = CliRunner().invoke(
        cli_app, ["update", "field", str(path), "--field", "test", "--font_size", "14"]
    )

    assert_cli_error(
        result,
        "Error: Text field 'test': Cannot change /DA: neither the field nor the "
        "form sets one.",
        exit_code=1,
    )
    assert path.read_bytes() == original


@pytest.mark.cli_test
@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_cli_fill_with_sample_of_field_without_name(
    template_stream, tmp_path, use_full_widget_name
):
    # "test" has a null name, so it has none, and "test_2" is named "null"
    path = tmp_path / "input.pdf"
    path.write_bytes(without_test_name(template_stream, null=True))
    options = ["--use-full-widget-name"] if use_full_widget_name else []
    runner = CliRunner()

    # without full names, JSON can't name the field, so it is left out; with
    # them, its key is ""
    expected = {"check", "null", "check_2", "test_3", "check_3"} | (
        {""} if use_full_widget_name else set()
    )
    for command in ("schema", "data", "sample"):
        result = runner.invoke(cli_app, [*options, "inspect", command, str(path)])
        assert result.exit_code == 0, result.output
        output = json.loads(result.output, object_pairs_hook=without_duplicate_keys)
        assert set(output["properties"] if command == "schema" else output) == expected

    sample = tmp_path / "sample.json"
    sample.write_text(result.output)
    output_path = tmp_path / "output.pdf"
    result = runner.invoke(
        cli_app,
        [*options, "fill", str(path), "-f", str(sample), "-o", str(output_path)],
    )

    assert result.exit_code == 0, result.output
    data = PdfWrapper(str(output_path), use_full_widget_name=use_full_widget_name).data
    assert data["null"] == "null"
    assert data["test_3"] == "test_3"


@pytest.mark.cli_test
@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_cli_merge_names_of_field_without_name(
    template_stream, tmp_path, use_full_widget_name
):
    # "test" has no name, and "test_2" is named "null"
    path = tmp_path / "input.pdf"
    path.write_bytes(without_test_name(template_stream, null=False))
    options = ["--use-full-widget-name"] if use_full_widget_name else []

    result = CliRunner().invoke(
        cli_app,
        [*options, "create", "merge", str(path), str(path)]
        + ["-o", str(tmp_path / "output.pdf")],
    )

    # without full names, JSON can't name the field, so it is left out; with
    # them, its key is "" in both inputs, since it has no name to rename
    assert result.exit_code == 0, result.output
    names = json.loads(result.output, object_pairs_hook=without_duplicate_keys)
    assert names[1] == {
        **({"": ""} if use_full_widget_name else {}),
        "check": "check-1",
        "null": "null-1",
        "check_2": "check_2-1",
        "test_3": "test_3-1",
        "check_3": "check_3-1",
    }


@pytest.mark.cli_test
@pytest.mark.parametrize("hidden_in_group", [False, True], ids=["root", "in_group"])
def test_cli_merge_names_of_widget_keys(template_stream, tmp_path, hidden_in_group):
    # The push button and catalog-only field survive both inputs. Neither
    # has a widget key to print, even when the field is a root.
    path = tmp_path / "input.pdf"
    path.write_bytes(with_catalog_extras(template_stream, hidden_in_group))
    output_path = tmp_path / "output.pdf"

    result = CliRunner().invoke(
        cli_app,
        ["create", "merge", str(path), str(path), "-o", str(output_path)],
    )

    assert result.exit_code == 0, result.output
    keys = sorted(PdfWrapper(str(path)).widgets)
    assert [sorted(each) for each in json.loads(result.output)] == [keys, keys]
    with Pdf.open(output_path) as pdf:
        roots = {str(field.get("/T")): field for field in pdf.Root.AcroForm.Fields}
        assert {"submit_button", "submit_button-1"} <= set(roots)
        if hidden_in_group:
            hidden = [
                str(kid.V)
                for name in ("group", "group-1")
                for kid in roots[name].Kids
                if str(kid.get("/T")) == "hidden_business_id"
            ]
        else:
            hidden = [
                str(roots[name].V)
                for name in ("hidden_business_id", "hidden_business_id-1")
            ]
        assert hidden == ["12345", "12345"]


@pytest.mark.cli_test
def test_cli_merge_fail_on_duplicate_names_without_duplicates(
    template_stream, tmp_path
):
    paths = [tmp_path / "first.pdf", tmp_path / "second.pdf"]
    paths[0].write_bytes(text_fields(["other"]))
    paths[1].write_bytes(template_stream)
    output_path = tmp_path / "output.pdf"

    result = CliRunner().invoke(
        cli_app,
        ["create", "merge", *map(str, paths), "-o", str(output_path)]
        + ["--fail-on-duplicate-names"],
    )

    assert result.exit_code == 0, result.output
    keys = [list(PdfWrapper(str(path)).widgets) for path in paths]
    assert json.loads(result.output) == [{key: key for key in each} for each in keys]
    assert sorted(PdfWrapper(str(output_path)).widgets) == sorted([*keys[0], *keys[1]])


@pytest.mark.cli_test
def test_cli_extract_keeps_action_targets(template_stream, tmp_path):
    # the field "shared" has a widget on each page, and the second page resets
    # it, so its widget and the action's target get the same new name
    source = PdfWrapper(template_stream)
    with Pdf.open(BytesIO(source.read())) as pdf:
        kids = [get_field(pdf, "test"), get_field(pdf, "test_2")]
        shared = pdf.make_indirect(
            Dictionary({"/T": String("shared"), "/FT": Name.Tx, "/Kids": Array(kids)})
        )
        for kid in kids:
            del kid["/T"]
            kid.Parent = shared
        pdf.Root.AcroForm.Fields = Array(
            [each for each in pdf.Root.AcroForm.Fields if each not in kids] + [shared]
        )
        kids[1].A = Dictionary(S=Name.ResetForm, Fields=Array([String("shared")]))
        path = tmp_path / "input.pdf"
        path.write_bytes(save(pdf))
    output_path = tmp_path / "output.pdf"

    result = CliRunner().invoke(
        cli_app,
        ["--use-full-widget-name", "create", "extract", str(path)]
        + ["--start", "1", "--end", "2", "-o", str(output_path)],
    )

    assert result.exit_code == 0, result.output
    keys = PdfWrapper(str(output_path), use_full_widget_name=True).widgets
    assert {"shared", "shared-1"} <= set(keys)
    assert get_named_targets(output_path.read_bytes()) == [["shared-1"]]


@pytest.mark.cli_test
def test_remove_fields_cli_without_widgets_on_pages(template_stream, tmp_path):
    source = tmp_path / "input.pdf"
    source.write_bytes(with_catalog_extras(template_stream))
    output = tmp_path / "output.pdf"

    result = CliRunner().invoke(
        cli_app,
        [
            "remove",
            "field",
            str(source),
            "--field",
            "hidden_business_id",
            "-o",
            str(output),
        ],
    )

    assert result.exit_code == 0
    fields = describe_catalog(output.read_bytes())["fields"]
    assert "hidden_business_id" not in fields
    assert "test" in fields

    result = CliRunner().invoke(
        cli_app,
        ["remove", "field", str(source), "--field", "missing_name", "-o", str(output)],
    )

    assert result.exit_code == 2
    assert "Form field 'missing_name' does not exist" in result.output


@pytest.mark.cli_test
def test_remove_fields_cli_widget_not_in_catalog(template_stream, tmp_path):
    # an unsupported widget on a page whose field isn't listed in /Fields
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        pdf.Root.AcroForm.Fields = Array(
            [field for field in pdf.Root.AcroForm.Fields if field.T != "submit_button"]
        )
        source = tmp_path / "input.pdf"
        pdf.save(source)
    output = tmp_path / "output.pdf"

    result = CliRunner().invoke(
        cli_app,
        ["remove", "field", str(source), "--field", "submit_button", "-o", str(output)],
    )

    assert result.exit_code == 0
    with Pdf.open(output) as pdf:
        assert all(
            annot.get("/T") != "submit_button"
            for page in pdf.pages
            for annot in page.get("/Annots", [])
        )


@pytest.mark.cli_test
@pytest.mark.parametrize(
    ("command", "data", "key", "name", "expected"),
    [
        (
            ["update", "field", "PDF", "--field", "test_1", "--alignment", "1.0"],
            None,
            "test_1",
            "alignment",
            1,
        ),
        (
            ["update", "field", "PDF"],
            {"test_1": {"max_length": 4.0}},
            "test_1",
            "max_length",
            4,
        ),
        (["fill", "PDF", "--radio_1", "1.0"], None, "radio_1", "value", 1),
        (["fill", "PDF", "--dropdown_1", "1.0"], None, "dropdown_1", "value", 1),
        (
            ["create", "field", "PDF"],
            {
                "text": [
                    {
                        "name": "new",
                        "page_number": 1.0,
                        "x": 9,
                        "y": 9,
                        "alignment": 1.0,
                    }
                ]
            },
            "new",
            "alignment",
            1,
        ),
    ],
)
def test_cli_integer_written_as_float(
    sample_template_with_dropdown, tmp_path, command, data, key, name, expected
):
    # JSON Schema accepts 1.0 as an integer, and the library only an int
    path = tmp_path / "input.pdf"
    path.write_bytes(sample_template_with_dropdown)
    output = tmp_path / "output.pdf"
    args = [str(path) if each == "PDF" else each for each in command]
    args += ["-o", str(output)]
    if data is not None:
        data_path = tmp_path / "data.json"
        data_path.write_text(json.dumps(data))
        args += ["-f", str(data_path)]

    result = CliRunner().invoke(cli_app, args)

    assert result.exit_code == 0, result.output
    assert getattr(PdfWrapper(str(output)).widgets[key], name) == expected


@pytest.mark.cli_test
def test_cli_integer_in_additional_properties(tmp_path):
    # renaming compares the index, so 1.0 already renamed the same widget,
    # but its schema gives the index under additionalProperties
    path = tmp_path / "data.json"
    path.write_text(json.dumps([{"test": {"new_key": "new", "index": 1.0}}]))

    data = load_data_file(path, RENAME_SCHEMA, "--file")

    assert data == [{"test": {"new_key": "new", "index": 1}}]
    assert type(data[0]["test"]["index"]) is int


@pytest.mark.cli_test
@pytest.mark.parametrize("button_style", ["star", "diamond"])
def test_cli_create_checkbox_button_style(template_stream, tmp_path, button_style):
    path = tmp_path / "input.pdf"
    path.write_bytes(template_stream)
    output = tmp_path / "output.pdf"

    result = CliRunner().invoke(
        cli_app,
        [
            "create",
            "field",
            str(path),
            "--type",
            "check",
            "--name",
            "new",
            "--page_number",
            "1",
            "--x",
            "9",
            "--y",
            "9",
            "--button_style",
            button_style,
            "-o",
            str(output),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "new" in PdfWrapper(str(output)).widgets


@pytest.mark.cli_test
def test_inspect_data_malformed_text_values(template_stream, tmp_path):
    path = tmp_path / "input.pdf"
    with Pdf.open(BytesIO(template_stream)) as pdf:
        get_field(pdf, "test").V = String(b"\x7f")
        get_field(pdf, "test_2").V = pdf.make_stream(b"\xfe\xff\xd8\x00")
        get_field(pdf, "test_3").V = String("Hello")
        pdf.save(path)

    result = CliRunner().invoke(cli_app, ["inspect", "data", str(path)])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["test"] is None
    assert data["test_2"] is None
    assert data["test_3"] == "Hello"


@pytest.mark.cli_test
@pytest.mark.parametrize(
    "value",
    [True, Array([String(b"\x7f")]), Array(["a", "b"]), Dictionary(A=1)],
    ids=["boolean", "byte-array", "string-array", "dictionary"],
)
def test_inspect_data_invalid_text_field_type(template_stream, tmp_path, value):
    path = tmp_path / "input.pdf"
    with Pdf.open(BytesIO(template_stream)) as pdf:
        get_field(pdf, "test").V = value
        get_field(pdf, "test_2").V = 42
        get_field(pdf, "test_3").V = 1.5
        pdf.save(path)

    result = CliRunner().invoke(cli_app, ["inspect", "data", str(path)])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["test"] is None
    assert data["test_2"] == "42"
    assert data["test_3"] == "1.5"
