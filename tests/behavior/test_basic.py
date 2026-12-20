# -*- coding: utf-8 -*-

import os
import pickle
import stat
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import pytest
from pikepdf import AcroFormField, Array, Dictionary, Name, Pdf, PdfError, String
from pypdf import PdfReader, PdfWriter
from pypdf.errors import FileNotDecryptedError, PdfReadError, PdfStreamError, PyPdfError
from typer.testing import CliRunner

from PyPDFForm import (
    CacheControl,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm.cli.root import cli_app
from PyPDFForm.lib import egress
from PyPDFForm.lib.constants import V
from PyPDFForm.lib.deprecation import deprecation_notice
from PyPDFForm.lib.egress import sync_acroform_fields
from PyPDFForm.lib.encryption import get_encryption
from PyPDFForm.lib.errors import name_field, translate
from tests.support.builders import (
    blank_pdf,
    damaged_lazy_object,
    edit_metadata,
    edit_pdf,
    group_fields,
    nest_fields,
    text_fields,
    with_encryption,
    with_escaped_encrypt_key,
    with_null_acroform,
    with_null_entry,
    with_parent_cycle,
    with_signature,
    with_xmp,
    without_default_appearance,
    without_identifiers,
)
from tests.support.checks import (
    assert_cli_error,
    assert_error_category,
    describe_encryption,
    get_metadata_entry,
    get_xmp,
)


def test_deprecation_warning():
    class MockClass:
        @deprecation_notice(to_replace="new_method")
        def old_method(self):
            return "result"

    obj = MockClass()
    with pytest.warns(
        DeprecationWarning,
        match="MockClass.old_method will be deprecated soon. Use MockClass.new_method instead.",
    ):
        assert obj.old_method() == "result"


def test_deprecation_warning_with_param():
    class MockClass:
        @deprecation_notice(to_replace="old_method.new_param", param="old_param")
        def old_method(self):
            return "result"

    obj = MockClass()
    with pytest.warns(
        DeprecationWarning,
        match="MockClass.old_method.old_param will be deprecated soon. Use MockClass.old_method.new_param instead.",
    ):
        assert obj.old_method() == "result"


def test_deprecation_warning_empty_replace():
    class MockClass:
        @deprecation_notice(to_replace="")
        def old_method(self):
            return "result"

    obj = MockClass()
    with pytest.warns(
        DeprecationWarning,
        match="MockClass.old_method will be deprecated soon.",
    ) as record:
        assert obj.old_method() == "result"
    assert "Use" not in str(record[0].message)


def test_deprecation_warning_direct_call():
    class MockClass:
        def my_method(self, use_legacy=False):
            if use_legacy:
                deprecation_notice(to_replace="", param="use_legacy").emit_notice(
                    self, "my_method"
                )
            return "result"

    obj = MockClass()
    assert obj.my_method(use_legacy=False) == "result"
    with pytest.warns(
        DeprecationWarning,
        match="MockClass.my_method.use_legacy will be deprecated soon.",
    ):
        assert obj.my_method(use_legacy=True) == "result"


def test_deprecation_warning_direct_call_with_replace():
    class MockClass:
        def my_method(self, use_legacy=False):
            if use_legacy:
                deprecation_notice(
                    to_replace="my_method.new_param", param="use_legacy"
                ).emit_notice(self, "my_method")
            return "result"

    obj = MockClass()
    with pytest.warns(
        DeprecationWarning,
        match="MockClass.my_method.use_legacy will be deprecated soon. Use MockClass.my_method.new_param instead.",
    ):
        assert obj.my_method(use_legacy=True) == "result"


def test_write(template_stream, tmp_path):
    destination = tmp_path / "sample_template.pdf"
    obj = PdfWrapper(template_stream).fill({"test": "transactional"})
    assert obj.write(str(destination)) is obj
    assert PdfWrapper(str(destination)).data["test"] == "transactional"
    fields = PdfReader(str(destination)).get_fields()
    assert fields is not None
    assert fields["test"][V] == "transactional"
    with Pdf.open(destination) as reopened:
        assert not reopened.check_pdf_syntax()
    if os.name != "nt":
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
        destination.chmod(0o640)

    expected = obj.read()
    assert obj.write(os.fsencode(destination)) is obj
    assert destination.read_bytes() == expected
    if os.name != "nt":
        assert stat.S_IMODE(destination.stat().st_mode) == 0o640
    with pytest.raises(OSError, match="regular file"):
        obj.write(tmp_path)
    assert set(tmp_path.iterdir()) == {destination}


@pytest.mark.parametrize("failure", ["hook", "appearance", "write", "close", "replace"])
@pytest.mark.parametrize(
    "operation",
    [
        "library",
        pytest.param("cli_in_place", marks=pytest.mark.cli_test),
        pytest.param("cli_output", marks=pytest.mark.cli_test),
    ],
)
def test_write_failure_preserves_destination(
    template_filled_stream, tmp_path, monkeypatch, failure, operation
):
    # "test" has a value, so the appearance generator draws it again
    source = tmp_path / "input.pdf"
    source.write_bytes(template_filled_stream)
    destination = source if operation == "cli_in_place" else tmp_path / "output.pdf"
    if destination != source:
        destination.write_bytes(b"existing output")
    original = destination.read_bytes()
    original_entries = set(tmp_path.iterdir())
    error = OSError(f"injected {failure} failure")

    def fail(*_args):
        raise error

    if failure == "hook":
        monkeypatch.setattr("PyPDFForm.lib.hooks.update_text_field_font_size", fail)
    elif failure == "appearance":
        CacheControl.clear()
        monkeypatch.setattr(AcroFormField, "generate_appearance", fail)
    elif failure in ("write", "close"):
        temporary_file = egress.NamedTemporaryFile

        @contextmanager
        def failing_temporary_file(**kwargs):
            with temporary_file(**kwargs) as temporary:
                if failure == "write":
                    real_write = temporary.write
                    monkeypatch.setattr(
                        temporary, "write", lambda content: real_write(content[:10])
                    )
                else:
                    monkeypatch.setattr(temporary.file, "flush", fail)
                yield temporary

        monkeypatch.setattr(egress, "NamedTemporaryFile", failing_temporary_file)
    else:
        monkeypatch.setattr(egress.os, "replace", fail)
        real_unlink = os.unlink

        def readonly_unlink(path):
            # Exercise cleanup when Windows treats the temporary file as read-only.
            monkeypatch.setattr(egress.os, "unlink", real_unlink)
            raise PermissionError(path)

        monkeypatch.setattr(egress.os, "unlink", readonly_unlink)

    if operation == "library":
        obj = PdfWrapper(template_filled_stream, generate_appearance_streams=True)
        widget = obj.widgets["test"]
        widget.font_size = 14
        state = widget.save_state()
        before = vars(obj)["_stream"]
        with pytest.raises(OSError, match="injected|incomplete"):
            obj.write(destination)
        assert vars(obj)["_stream"] is before
        assert obj.widgets["test"] is widget
        if failure == "hook":
            assert not widget.hooks_to_trigger
        else:
            assert widget.save_state() == state
            monkeypatch.undo()
            assert PdfWrapper(obj.read()).widgets["test"].font_size == 14
    else:
        args = [
            "--generate-appearance-streams",
            "update",
            "field",
            str(source),
            "--field",
            "test",
            "--font_size",
            "14",
        ]
        if operation == "cli_output":
            args.extend(["-o", str(destination)])
        result = CliRunner().invoke(cli_app, args)
        if failure == "write":
            # an OutputError, reported in one line
            assert_cli_error(
                result,
                "Error: The temporary PDF write was incomplete.",
                exit_code=1,
            )
        elif failure in ("close", "replace"):
            # an OSError while writing is an OutputError too
            assert_cli_error(
                result,
                f"Error: Cannot write the PDF: injected {failure} failure",
                exit_code=1,
            )
        else:
            # an error PyPDFForm doesn't raise, shown as it is
            assert result.exit_code == 1
            assert isinstance(result.exception, OSError)

    assert destination.read_bytes() == original
    assert source.read_bytes() == template_filled_stream
    assert set(tmp_path.iterdir()) == original_entries


def test_write_follows_symlink(template_stream, tmp_path):
    directory = tmp_path / "targets"
    directory.mkdir()
    target = directory / "output.pdf"
    symlink = tmp_path / "link.pdf"
    try:
        symlink.symlink_to("targets/output.pdf")
    except OSError:
        pytest.skip("Creating symlinks requires platform support and permissions")

    obj = PdfWrapper(template_stream).fill({"test": "first output"})
    obj.write(symlink)
    original = target.read_bytes()
    other_link = directory / "other.pdf"
    os.link(target, other_link)
    obj.fill({"test": "second output"}).write(symlink)

    assert symlink.is_symlink()
    assert os.readlink(symlink) == "targets/output.pdf"
    assert PdfWrapper(str(target)).data["test"] == "second output"
    assert other_link.read_bytes() == original
    assert not os.path.samefile(target, other_link)
    assert set(directory.iterdir()) == {target, other_link}


def test_write_io(template_stream):
    buff = BytesIO()
    obj = PdfWrapper(template_stream)
    obj.write(buff)
    buff.seek(0)

    assert PdfWrapper(buff.read()).widgets.keys() == obj.widgets.keys()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        (
            {"flatten": True},
            r"'flatten'\. It was removed in PyPDFForm 6\.0\.0\. Use readonly=True",
        ),
        ({"flatten": False}, r"'flatten'\. It was removed in PyPDFForm 6\.0\.0\."),
        ({"read_only": True}, r"'read_only'\. Supported keyword arguments: readonly\."),
    ],
)
def test_fill_rejects_unsupported_kwargs(template_stream, data_dict, kwargs, match):
    obj = PdfWrapper(template_stream)
    original = obj.read()
    original_data = obj.data

    with pytest.raises(TypeError, match=r"^PdfWrapper\.fill\(\) got .*" + match):
        obj.fill(data_dict, **kwargs)

    assert obj.read() == original
    assert obj.data == original_data
    assert not any(
        widget.readonly for widget in PdfWrapper(obj.read()).widgets.values()
    )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        (
            {"preserve_metadata": True},
            r"'preserve_metadata'\. It was removed in PyPDFForm 6\.0\.0\. Remove it",
        ),
        (
            {"use_full_widget_names": True},
            (
                r"'use_full_widget_names'\. Supported keyword arguments: "
                r"use_full_widget_name, need_appearances, generate_appearance_streams, title\."
            ),
        ),
    ],
)
def test_init_rejects_unsupported_kwargs(template_stream, kwargs, match):
    with pytest.raises(TypeError, match=r"^PdfWrapper\(\) got .*" + match):
        PdfWrapper(template_stream, **kwargs)


def test_template_inputs(template_stream, pdf_samples, tmp_path):
    expected = PdfWrapper(template_stream).read()
    obj = PdfWrapper(Path(pdf_samples) / "sample_template.pdf")
    assert obj.read() == expected
    assert obj.widgets.keys() == PdfWrapper(template_stream).widgets.keys()

    for obj in (PdfWrapper(), PdfWrapper(b""), PdfWrapper(BytesIO())):
        assert obj.read() == b""
        assert obj.widgets == {}

    for missing in (str(tmp_path / "missing.pdf"), tmp_path / "missing.pdf"):
        with pytest.raises(FileNotFoundError):
            PdfWrapper(missing)
    # Windows reports opening a directory as PermissionError
    with pytest.raises((IsADirectoryError, PermissionError)):
        PdfWrapper(str(tmp_path))
    for unsupported in (None, 123):
        with pytest.raises(TypeError, match="readable binary stream, got"):
            PdfWrapper(unsupported)


def test_register_bad_fonts(tmp_path):
    assert not PdfWrapper().register_font("foo", b"foo").read()
    with pytest.raises(FileNotFoundError):
        PdfWrapper().register_font("foo", str(tmp_path / "missing.ttf"))

    obj = PdfWrapper().register_font("foo", b"foo")
    assert "foo" not in obj.fonts


@pytest.mark.parametrize(
    ("key", "name", "value", "builtin", "message"),
    [
        ("test", "x", "1", TypeError, "Text field 'test' property 'x' must be"),
        ("test", "readonly", None, TypeError, "Text field 'test' property"),
        ("test", "alignment", 3, ValueError, "Text field 'test' property 'alignment'"),
        ("check", "max_length", 5, AttributeError, "Checkbox field 'check' does"),
    ],
)
def test_invalid_input_error(template_stream, key, name, value, builtin, message):
    obj = PdfWrapper(template_stream)
    original = obj.read()

    with pytest.raises(InvalidInputError) as error:
        setattr(obj.widgets[key], name, value)

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value).startswith(message)
    assert not obj.widgets[key].hooks_to_trigger
    assert obj.read() == original


def test_invalid_input_error_for_argument(template_stream):
    with pytest.raises(InvalidInputError) as error:
        PdfWrapper(template_stream, foo=True)  # pyright: ignore[reportCallIssue]

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value).startswith(
        "PdfWrapper() got an unexpected keyword argument 'foo'."
    )


def test_unsupported_feature_error_names_field(template_stream):
    obj = PdfWrapper(without_default_appearance(template_stream, "test"))
    original = obj.read()
    obj.widgets["test"].font_size = 20

    with pytest.raises(UnsupportedFeatureError) as error:
        obj.read()

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        "Text field 'test': Cannot change /DA: neither the field nor the form sets one."
    )
    assert obj.read() == original


@pytest.mark.parametrize(
    ("build", "use_full_widget_name", "key"),
    [
        # the flags are on a field above "test", which names the widget's field
        (lambda s: nest_fields(s, {"outer": String("")}, "/Ff"), False, "test"),
        # a checkbox's flags are read to find its type, before it is built
        (lambda s: group_fields(s, ("check",), "/Ff", String("")), False, "check"),
        (lambda s: group_fields(s, ("check",), "/Ff", String("")), True, "group.check"),
    ],
    ids=["text", "checkbox", "checkbox-full-name"],
)
def test_unsupported_feature_error_on_open_names_field(
    template_stream, build, use_full_widget_name, key
):
    with pytest.raises(UnsupportedFeatureError) as error:
        PdfWrapper(build(template_stream), use_full_widget_name=use_full_widget_name)

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        f"Field '{key}': Cannot read the field flags: /Ff '' is not a number."
    )


def edit_test_rect(stream, change):
    def edit(pdf):
        field = next(
            field
            for field in pdf.Root.AcroForm.Fields
            if str(field.get("/T")) == "test"
        )
        change(field)

    return edit_pdf(stream, edit)


@pytest.mark.parametrize(
    ("build", "rect"),
    [
        (
            lambda stream: edit_test_rect(
                stream, lambda field: field.__delitem__("/Rect")
            ),
            "None",
        ),
        (lambda stream: with_null_entry(stream, "test", "/Rect"), "None"),
        (
            lambda stream: edit_test_rect(
                stream, lambda field: setattr(field, "Rect", Array([]))
            ),
            "[]",
        ),
        (
            lambda stream: edit_test_rect(
                stream, lambda field: setattr(field, "Rect", Array([0, 0, 100]))
            ),
            "[0, 0, 100]",
        ),
        (
            lambda stream: edit_test_rect(
                stream, lambda field: setattr(field, "Rect", Name("/Foo"))
            ),
            "'/Foo'",
        ),
        (
            lambda stream: edit_test_rect(
                stream, lambda field: setattr(field, "Rect", String("abc"))
            ),
            "'abc'",
        ),
        (
            lambda stream: edit_test_rect(
                stream,
                lambda field: setattr(field, "Rect", Dictionary({"/A": 1})),
            ),
            "{'/A': 1}",
        ),
        (
            lambda stream: edit_test_rect(
                stream, lambda field: setattr(field, "Rect", Array([0, 0, True, 20]))
            ),
            "[0, 0, True, 20]",
        ),
        (
            lambda stream: edit_test_rect(
                stream, lambda field: setattr(field, "Rect", Array([0, 0, None, 20]))
            ),
            "[0, 0, NullObject, 20]",
        ),
        (
            lambda stream: edit_test_rect(
                stream,
                lambda field: setattr(field, "Rect", Array([0, 0, Name("/X"), 20])),
            ),
            "[0, 0, '/X', 20]",
        ),
        (
            lambda stream: edit_test_rect(
                stream,
                lambda field: setattr(field, "Rect", Array([0, 0, String("10"), 20])),
            ),
            "[0, 0, '10', 20]",
        ),
    ],
    ids=[
        "missing",
        "null",
        "empty",
        "short",
        "name",
        "string",
        "dictionary",
        "boolean",
        "null-slot",
        "name-slot",
        "string-slot",
    ],
)
def test_unsupported_feature_error_on_open_with_malformed_rect(
    template_stream, build, rect
):
    with pytest.raises(UnsupportedFeatureError) as error:
        PdfWrapper(build(template_stream))

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        f"Field 'test': Cannot read the field rectangle: /Rect {rect} is not an "
        "array of four numbers."
    )


@pytest.mark.parametrize("indirect", [False, True], ids=["direct", "indirect"])
def test_valid_field_rect_opens_and_fills(template_stream, indirect):
    def change(pdf):
        field = next(
            field
            for field in pdf.Root.AcroForm.Fields
            if str(field.get("/T")) == "test"
        )
        rect = Array([10, 20, 110, 220])
        field.Rect = pdf.make_indirect(rect) if indirect else rect

    obj = PdfWrapper(edit_pdf(template_stream, change))
    widget = obj.widgets["test"]
    assert (widget.x, widget.y, widget.width, widget.height) == (
        10.0,
        20.0,
        100.0,
        200.0,
    )
    assert PdfWrapper(obj.fill({"test": "value"}).read()).data["test"] == "value"


def test_unsupported_feature_error_on_remove_names_field(template_stream):
    obj = PdfWrapper(with_parent_cycle(template_stream, "test"))
    original = obj.read()

    with pytest.raises(UnsupportedFeatureError) as error:
        obj.remove_fields(["test"])

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        "Field 'test': Cannot remove the field: the /Parent chain of the field "
        "has a cycle."
    )
    assert obj.read() == original


@pytest.mark.parametrize(
    ("template", "key", "count"),
    [
        ("sample_template_with_dropdown", "dropdown_1", 4),
        ("template_with_radiobutton_stream", "radio_1", 2),
    ],
)
@pytest.mark.parametrize(
    "assign",
    [
        lambda obj, key, value: obj.fill({key: value}),
        lambda obj, key, value: setattr(obj.widgets[key], "value", value),
    ],
    ids=["fill", "value"],
)
def test_invalid_choice_names_field(request, template, key, count, assign):
    obj = PdfWrapper(request.getfixturevalue(template))
    original = obj.read()
    widget = obj.widgets[key]

    with pytest.raises(InvalidInputError) as error:
        assign(obj, key, count)

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        f"{type(widget).__name__} field '{key}': Choice index {count} must "
        f"satisfy 0 <= index < {count}."
    )
    assert obj.read() == original


def test_ambiguous_dropdown_value_names_field(sample_template_with_dropdown):
    widget = PdfWrapper(sample_template_with_dropdown).widgets["dropdown_1"]
    widget.choices = [("Pear", "P"), ("Grape", "G"), ("Grape", "R")]

    with pytest.raises(InvalidInputError) as error:
        widget.value = "Grape"

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "Dropdown field 'dropdown_1': Value 'Grape' matches the options at "
        "indices [1, 2]; use an option index instead."
    )


def test_error_keeps_its_cause(template_stream):
    obj = PdfWrapper(with_parent_cycle(template_stream, "test"))
    obj.widgets["test"].alignment = None

    with pytest.raises(UnsupportedFeatureError) as error:
        obj.read()

    assert str(error.value) == (
        "Text field 'test': Cannot remove /Q: the /Parent chain of the field has "
        "a cycle."
    )
    cause = error.value.__cause__
    assert_error_category(cause, UnsupportedFeatureError, ValueError)
    assert (
        str(cause) == "Cannot resolve /Q: the /Parent chain of the field has a cycle."
    )


@pytest.mark.parametrize("method", ["update_widget_key", "commit_widget_key_updates"])
def test_invalid_operation_error_for_full_names(template_stream, method):
    obj = PdfWrapper(template_stream, use_full_widget_name=True)
    args = ("test", "new_test") if method == "update_widget_key" else ()

    with pytest.raises(InvalidOperationError) as error:
        getattr(obj, method)(*args)

    assert_error_category(error.value, InvalidOperationError, NotImplementedError)
    assert str(error.value) == (
        "Renaming form fields is not supported when use_full_widget_name is True."
    )


def test_invalid_operation_error_names_field(template_stream):
    # "group", which "test_2" shares, sets the alignment of "test"
    obj = PdfWrapper(group_fields(template_stream, ("test", "test_2"), "/Q", 1))
    original = obj.read()
    obj.widgets["test"].alignment = None

    with pytest.raises(InvalidOperationError) as error:
        obj.read()

    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert str(error.value) == (
        "Text field 'test': Cannot remove /Q: a parent field shared with other "
        "fields sets it."
    )
    assert obj.read() == original


def test_output_error(template_stream, tmp_path):
    with pytest.raises(OutputError) as error:
        PdfWrapper(template_stream).write(tmp_path)

    assert_error_category(error.value, OutputError, OSError)
    assert str(error.value) == "The output destination must be a regular file."


def test_unexpected_error_is_not_changed(template_stream, monkeypatch):
    error = RuntimeError("injected")

    def fail(*_args):
        raise error

    monkeypatch.setattr("PyPDFForm.lib.hooks.update_text_field_font_size", fail)
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].font_size = 20

    with pytest.raises(RuntimeError) as raised:
        obj.read()

    assert raised.value is error
    assert str(error) == "injected"


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        # "no" enabled appearances
        ("need_appearances", "no", "must be True or False, not str."),
        ("generate_appearance_streams", 1, "must be True or False, not int."),
        ("use_full_widget_name", None, "must be True or False, not NoneType."),
        ("title", 5, "must be a string, not int."),
    ],
)
def test_reject_wrapper_options(template_stream, name, value, message):
    expected = f"PdfWrapper option '{name}' {message}"
    with pytest.raises(InvalidInputError) as error:
        PdfWrapper(template_stream, **{name: value})
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == expected

    # assigning the option later checks it too
    obj = PdfWrapper(template_stream)
    with pytest.raises(InvalidInputError) as error:
        setattr(obj, name, value)
    assert str(error.value) == expected
    assert getattr(obj, name) in (False, None)


def test_need_appearances_with_null_acroform():
    # a null /AcroForm counts as none, so need_appearances adds a new one
    stream = with_null_acroform(blank_pdf("1.1"))

    output = PdfWrapper(stream, need_appearances=True).read()
    assert PdfReader(BytesIO(output)).root_object["/AcroForm"]["/NeedAppearances"]


def test_title_none_keeps_title(template_stream):
    obj = PdfWrapper(template_stream, title="Title", need_appearances=True)
    obj.title = None

    assert PdfWrapper(obj.read(), title=None).title == "Title"


def test_template_path_error_is_invalid_input(tmp_path):
    # a backslash, which the message escapes, as in a Windows path
    path = tmp_path / "back\\slash" / "missing.pdf"

    with pytest.raises(InvalidInputError) as error:
        PdfWrapper(path)

    assert_error_category(error.value, InvalidInputError, OSError)
    assert isinstance(error.value, FileNotFoundError)
    assert isinstance(error.value.__cause__, FileNotFoundError)
    assert error.value.filename == str(path)
    # as the original formats the path, which escapes backslashes on Windows
    assert (
        str(error.value) == f"PdfWrapper argument 'template': {error.value.__cause__}"
    )
    assert "[Errno 2]" in str(error.value)


def test_reject_write_destination(template_stream):
    with pytest.raises(InvalidInputError) as error:
        PdfWrapper(template_stream).write(5)  # type: ignore[arg-type]

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        "write argument 'dest' must be a file path or a writable binary stream, "
        "not int."
    )


@pytest.mark.parametrize("to_stream", [False, True])
def test_write_os_error_is_output_error(
    template_stream, tmp_path, monkeypatch, to_stream
):
    # such as writing to a directory without permission
    error = PermissionError(13, "Permission denied", str(tmp_path / "x.pdf"))

    def fail(*_args, **_kwargs):
        raise error

    if to_stream:
        destination = BytesIO()
        monkeypatch.setattr(destination, "write", fail)
    else:
        destination = tmp_path / "output.pdf"
        monkeypatch.setattr(egress, "NamedTemporaryFile", fail)

    with pytest.raises(OutputError) as raised:
        PdfWrapper(template_stream).write(destination)

    assert_error_category(raised.value, OutputError, OSError)
    assert isinstance(raised.value, PermissionError)
    assert raised.value.__cause__ is error
    assert raised.value.errno == 13
    assert str(raised.value) == f"Cannot write the PDF: {error}"


def test_translated_error_can_be_pickled():
    error = translate(InvalidInputError, FileNotFoundError(2, "Missing", "a.png"), "x")
    name_field(error, "Image field 'image'")
    copied = pickle.loads(pickle.dumps(error))

    assert type(copied) is type(error)
    assert isinstance(copied, (InvalidInputError, FileNotFoundError))
    assert str(copied) == "Image field 'image': x"
    assert (copied.errno, copied.filename) == (2, "a.png")


def test_read_keeps_encryption_without_identifiers():
    # AES-256 doesn't make its key from the file identifiers, so an encrypted
    # PDF can do without them
    stream = without_identifiers(with_encryption(text_fields(["a"])))

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert describe_encryption(output) == describe_encryption(stream)
    assert PdfWrapper(output).data == {"a": "x"}


def test_read_doesnt_encrypt_pdf_that_names_encrypt():
    # a PDF that isn't encrypted, but has /Encrypt in its bytes
    stream = edit_pdf(
        text_fields(["a"]), lambda pdf: pdf.Root.__setitem__("/EncryptNote", True)
    )
    assert b"/Encrypt" in stream

    assert describe_encryption(PdfWrapper(stream).fill({"a": "x"}).read()) is None


def test_pdf_that_needs_password_raises_pypdf_error():
    stream = with_encryption(text_fields(["a"]), user="user")

    with pytest.raises(FileNotDecryptedError):
        PdfWrapper(stream)


def test_read_keeps_encryption_with_escaped_key():
    # /#45ncrypt is /Encrypt written with an escaped "E"
    stream = with_escaped_encrypt_key(with_encryption(text_fields(["a"])))
    assert b"/Encrypt" not in stream

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert describe_encryption(output) == describe_encryption(stream)


def test_read_keeps_xmp_version_of_encrypted_pdf():
    # the XMP metadata states the PDF version too, and keeps stating the
    # header's
    stream = with_encryption(
        with_xmp(text_fields(["a"]), {"pdf:PDFVersion": "2.0"}, version="2.0")
    )
    assert get_xmp(stream, "pdf:PDFVersion") == "2.0"

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert output.startswith(b"%PDF-2.0")
    assert get_xmp(output, "pdf:PDFVersion") == "2.0"


def test_read_keeps_signature_contents():
    # the spec says that a signature's /Contents isn't encrypted; pypdf read
    # it as if it were, which emptied it
    stream = with_encryption(with_signature(text_fields(["a"])))

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    with Pdf.open(BytesIO(output)) as pdf:
        assert bytes(pdf.Root.Perms.UR3.Contents) == bytes(range(32))


def test_read_keeps_unencrypted_metadata():
    # with /EncryptMetadata false, the XMP metadata isn't encrypted; pypdf
    # read it as if it were, which scrambled it
    stream = with_encryption(
        with_xmp(text_fields(["a"]), {"dc:title": "Title"}), metadata=False
    )
    assert get_xmp(stream, "dc:title") == "Title"

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert describe_encryption(output) == describe_encryption(stream)
    assert get_xmp(output, "dc:title") == "Title"


def test_read_keeps_metadata_with_indirect_names():
    # the XMP stream's /Type and /Subtype are objects of their own
    stream = with_encryption(
        edit_metadata(
            with_xmp(text_fields(["a"]), {"dc:title": "Title"}), indirect_names=True
        ),
        metadata=False,
    )
    assert get_xmp(stream, "dc:title") == "Title"

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert get_xmp(output, "dc:title") == "Title"


def test_read_encrypts_dictionary_of_unencrypted_metadata():
    # only the XMP data stays unencrypted; a string in the stream's
    # dictionary is encrypted as usual, which is how pikepdf reads it. pikepdf
    # can't write such a PDF, so PyPDFForm's own encryption writes the input,
    # and pikepdf checks it
    plain = edit_metadata(
        with_xmp(text_fields(["a"]), {"dc:title": "Title"}), note="Kept"
    )
    encrypted = with_encryption(plain, metadata=False)
    stream = sync_acroform_fields(plain, get_encryption(PdfReader(BytesIO(encrypted))))
    assert get_metadata_entry(stream, "/Note") == "Kept"
    assert get_xmp(stream, "dc:title") == "Title"

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert b"(Kept)" not in output
    assert get_metadata_entry(output, "/Note") == "Kept"
    assert get_xmp(output, "dc:title") == "Title"


def test_write_without_byte_count(template_stream, monkeypatch):
    form = PdfWrapper(template_stream)
    output = BytesIO()
    chunks = []
    monkeypatch.setattr(output, "write", chunks.append)

    assert form.write(output) is form
    assert chunks == [form.read()]


def test_write_calls_overridden_read(template_stream, monkeypatch):
    class Stamped(PdfWrapper):
        def read(self):
            return super().read() + b"%stamped\n"

    form = Stamped(template_stream)
    widget = form.widgets["test"]
    widget.font_size = 17
    before = vars(form)["_stream"]
    output = BytesIO()
    with monkeypatch.context() as patch:
        patch.setattr(output, "write", lambda data: len(data) - 1)
        with pytest.raises(OutputError, match="incomplete"):
            form.write(output)

    assert vars(form)["_stream"] is before
    assert widget.hooks_to_trigger
    form.write(output)
    assert output.getvalue().endswith(b"%stamped\n")
    assert PdfWrapper(output.getvalue()).widgets["test"].font_size == 17
    assert not widget.hooks_to_trigger


def test_read_override_failure_ends_write_deferral(template_stream):
    other = PdfWrapper(template_stream)
    other.widgets["test"].font_size = 12

    class Failing(PdfWrapper):
        def read(self):
            super().read()
            other.read()
            message = "stamp failed"
            raise RuntimeError(message)

    form = Failing(template_stream)
    widget = form.widgets["test"]
    widget.font_size = 17
    dest = BytesIO()
    with pytest.raises(RuntimeError, match="stamp failed"):
        form.write(dest)

    assert not dest.getvalue()
    assert not other.widgets["test"].hooks_to_trigger
    assert widget.hooks_to_trigger
    assert PdfWrapper(PdfWrapper.read(form)).widgets["test"].font_size == 17
    assert not widget.hooks_to_trigger


@pytest.mark.parametrize("change", ["title", "fill", "font_size", "value"])
def test_write_keeps_edits_after_overridden_read(template_stream, change):
    class Edited(PdfWrapper):
        def read(self):
            data = super().read()
            if change == "title":
                self.title = "revision 2"
            elif change == "fill":
                self.fill({"test": "after"})
            elif change == "font_size":
                self.widgets["test"].font_size = 20
            else:
                self.widgets["test"].value = "pending"
            return data

    form = Edited(template_stream)
    form.widgets["test"].font_size = 17
    dest = BytesIO()
    form.write(dest)

    written = PdfWrapper(dest.getvalue())
    assert written.widgets["test"].font_size == 17
    assert written.data["test"] is None
    assert written.title != "revision 2"

    if change == "value":
        assert form.widgets["test"].value == "pending"
        form.fill({})
    current = PdfWrapper(PdfWrapper.read(form))
    if change == "title":
        assert current.title == form.title == "revision 2"
    elif change == "font_size":
        assert current.widgets["test"].font_size == form.widgets["test"].font_size == 20
    else:
        expected = "after" if change == "fill" else "pending"
        assert current.data["test"] == form.data["test"] == expected


def test_truncated_pdf_preserves_backend_error():
    with pytest.raises(PdfStreamError) as caught:
        PdfWrapper(b"%PDF-1.7\n")
    assert isinstance(caught.value, UnsupportedFeatureError)
    assert type(caught.value.__cause__) is PdfStreamError
    assert str(caught.value).startswith("Cannot read PDF:")
    assert isinstance(pickle.loads(pickle.dumps(caught.value)), PdfStreamError)


@pytest.mark.parametrize(
    ("backend", "method", "error", "category"),
    [
        (
            AcroFormField,
            "generate_appearance",
            PdfError("invalid form"),
            UnsupportedFeatureError,
        ),
        (Pdf, "save", PdfError("save failed"), OutputError),
        (PdfWriter, "write", PyPdfError("write failed"), OutputError),
        (AcroFormField, "generate_appearance", KeyError("unexpected"), None),
    ],
)
def test_backend_failure_and_retry(
    template_filled_stream, monkeypatch, backend, method, error, category
):
    # "test" has a value, so the appearance generator draws it again
    form = PdfWrapper(template_filled_stream, generate_appearance_streams=True)
    widget = form.widgets["test"]
    widget.font_size = 17
    CacheControl.clear()

    def fail(*args, **kwargs):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(backend, method, fail)
        with pytest.raises(type(error)) as caught:
            form.read()
    if category is None:
        assert caught.value is error
    else:
        assert isinstance(caught.value, category)
        assert caught.value.__cause__ is error
    assert form.widgets["test"] is widget
    if backend is PdfWriter:
        # The first write applies a hook. A failed hook discards the batch.
        assert widget.font_size != 17
        widget.font_size = 17
    assert PdfWrapper(form.read()).widgets["test"].font_size == 17


@pytest.mark.parametrize(
    ("location", "read"),
    [
        ("info", lambda form: form.title),
        ("info", lambda form: form.pages[0]),
        ("open", lambda form: form.on_open_javascript),
        ("page", lambda form: form.pages[0]),
    ],
    ids=["title", "page-title", "opening-script", "page-copy"],
)
def test_lazy_read_error(location, read):
    form = PdfWrapper(damaged_lazy_object(location))
    with pytest.raises(UnsupportedFeatureError) as caught:
        read(form)
    assert isinstance(caught.value, PdfReadError)
    assert type(caught.value.__cause__) is PdfReadError


def test_page_write_error_keeps_output_category(template_stream, monkeypatch):
    pages = PdfWrapper(template_stream).pages
    CacheControl.clear()
    failure = PdfReadError("failed while saving")

    def fail(*args):
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(PdfWriter, "write", fail)
        with pytest.raises(OutputError) as caught:
            pages[0].read()
    assert caught.value.__cause__ is failure
    assert pages[0].read()
