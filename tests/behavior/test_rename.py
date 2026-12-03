# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Pdf, String

from PyPDFForm import Fields, InvalidInputError, PdfWrapper
from PyPDFForm.lib.middleware.checkbox import Checkbox
from PyPDFForm.lib.middleware.radio import Radio
from PyPDFForm.lib.middleware.text import Text
from tests.support.builders import (
    get_field,
    name_checkbox_like_radio_group,
    save,
    text_fields,
    under_parents,
    with_named_targets,
    with_split_widgets,
)
from tests.support.checks import (
    assert_error_category,
    get_named_targets,
    get_widget_states,
)


@pytest.mark.parametrize(
    ("index", "kept", "renamed"),
    [(0, (20, "pending"), (10, "first")), (1, (10, "first"), (20, "pending"))],
    ids=["first", "last"],
)
def test_rename_by_index(
    template_stream, index, kept, renamed, assert_widgets_match_output
):
    # two text fields named "test", with their own style, alignment, and value
    with Pdf.open(BytesIO(template_stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        first = next(field for field in fields if str(field.get("/T")) == "test")
        second = next(field for field in fields if str(field.get("/T")) == "test_2")
        first.DA = String("/Helv 10 Tf 0 g")
        first.Q = 0
        first.V = String("first")
        second.T = String("test")
        second.DA = String("/Cour 20 Tf 1 0 0 rg")
        second.Q = 2
        second.V = String("second")
        stream = save(pdf)

    obj = PdfWrapper(stream)
    # the key gives access to the last field, whose value isn't filled yet
    obj.widgets["test"].value = "pending"
    obj.update_widget_key("test", "renamed", index)
    obj.commit_widget_key_updates()

    # each key reads its field, and the value stays with the field it was set on
    for key, (font_size, value) in (("test", kept), ("renamed", renamed)):
        assert obj.widgets[key].font_size == font_size
        assert obj.widgets[key].value == value
    obj.fill({})
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    ("index", "kept", "renamed"),
    [
        (0, (("x", "y", "z"), 2), (("a", "b"), 0)),
        (1, (("a", "b"), 0), (("x", "y", "z"), 2)),
    ],
    ids=["first", "last"],
)
def test_rename_dropdown_by_index(
    template_stream, index, kept, renamed, assert_widgets_match_output
):
    # two dropdowns named "dropdown", with two and three choices
    stream = (
        PdfWrapper(template_stream)
        .bulk_create_fields(
            [
                Fields.DropdownField(
                    name="dropdown", page_number=1, x=100, y=100, options=["a", "b"]
                ),
                Fields.DropdownField(
                    name="other", page_number=1, x=300, y=100, options=["x", "y", "z"]
                ),
            ]
        )
        .read()
    )
    with Pdf.open(BytesIO(stream)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == "other":
                field.T = String("dropdown")
        stream = save(pdf)

    obj = PdfWrapper(stream)
    # the key gives access to the last dropdown, whose selection isn't filled yet
    obj.widgets["dropdown"].value = 2
    obj.update_widget_key("dropdown", "renamed", index)
    obj.commit_widget_key_updates()

    # the choices and the selection are those of one field
    for key, (choices, value) in (("dropdown", kept), ("renamed", renamed)):
        assert (obj.widgets[key].choices, obj.widgets[key].value) == (choices, value)
    obj.fill({"test": "foo"})
    assert_widgets_match_output(obj)


def test_rename_to_key_of_field_of_same_type(template_stream):
    obj = PdfWrapper(template_stream)
    obj.update_widget_key("test_2", "test").commit_widget_key_updates()

    # the text fields share the key, so they are filled together
    assert "test_2" not in obj.widgets
    filled = obj.fill({"test": "both"}).read()
    assert get_widget_states(filled, "test") == [[None, "both"], [None, "both"]]


def test_rename_swaps_keys_of_fields_of_different_types(
    template_stream, assert_widgets_match_output
):
    obj = PdfWrapper(template_stream)
    obj.widgets["check"].value = True
    # each key covers one field once both are renamed
    obj.update_widget_key("check", "test").update_widget_key("test", "check")
    obj.commit_widget_key_updates()

    assert type(obj.widgets["test"]) is Checkbox
    assert type(obj.widgets["check"]) is Text
    # the value not filled yet stays with the checkbox
    assert obj.widgets["test"].value is True
    obj.fill({})
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    "renames",
    [
        [("radio_1", "radio_2"), ("radio_2", "radio_1")],
        [("radio_1", "radio_2"), ("radio_2", "radio_3"), ("radio_3", "radio_1")],
    ],
    ids=["swap", "rotation"],
)
def test_rename_radio_groups_to_each_others_keys(
    template_with_radiobutton_stream, renames
):
    # a group's options share the field whose name is written, so the second
    # option doesn't rename it again with the key the first one gave it
    obj = PdfWrapper(template_with_radiobutton_stream)
    keys = ("radio_1", "radio_2", "radio_3")
    pages = {key: obj.widgets[key].page_number for key in keys}
    expected = dict(pages)
    for old_key, new_key in renames:
        obj.update_widget_key(old_key, new_key)
        expected[new_key] = pages[old_key]
    obj.commit_widget_key_updates()

    for widgets in (obj.widgets, PdfWrapper(obj.read()).widgets):
        assert {key: widgets[key].page_number for key in expected} == expected


def test_rename_superseded_by_later_rename_of_key(template_with_radiobutton_stream):
    # "group" already names a radio group and a checkbox; only the last rename
    # queued for "test" is made, so the first one's new key isn't checked
    stream = name_checkbox_like_radio_group(template_with_radiobutton_stream, "last")
    obj = PdfWrapper(stream)
    obj.update_widget_key("test", "group").update_widget_key("test", "fresh")
    obj.commit_widget_key_updates()

    assert type(obj.widgets["fresh"]) is Text
    assert type(obj.widgets["group"]) is Checkbox
    assert "test" not in PdfWrapper(obj.read()).widgets


@pytest.mark.parametrize(
    "renames",
    [
        [("first", 0), ("second", 1)],
        [("second", 1), ("first", 0)],
        # a later rename of the same index replaces an earlier one
        [("old", 0), ("second", 1), ("first", 0)],
    ],
    ids=["in_order", "reversed", "superseded"],
)
def test_rename_each_widget_of_key(
    template_stream, renames, assert_widgets_match_output
):
    # "test" on page 1 and "test_2" on page 2 share the short name "name"
    obj = PdfWrapper(under_parents(template_stream, ["test", "test_2"], "name"))
    # the key gives access to the last field, whose value isn't filled yet
    obj.widgets["name"].value = "pending"
    for new_key, index in renames:
        obj.update_widget_key("name", new_key, index)
    obj.commit_widget_key_updates()

    for widgets in (obj.widgets, PdfWrapper(obj.read()).widgets):
        assert {"name", "old"}.isdisjoint(widgets)
        assert widgets["first"].page_number == 1
        assert widgets["second"].page_number == 2
    # the value stays with the field it was set on
    assert obj.widgets["first"].value is None
    assert obj.widgets["second"].value == "pending"
    obj.fill({})
    assert_widgets_match_output(obj)


@pytest.mark.parametrize(
    ("template", "build", "key", "kind"),
    [
        (
            "template_stream",
            lambda s: with_split_widgets(s, "test", 2),
            "test",
            "Text",
        ),
        (
            # "group" gives access to the checkbox after the radio group's
            # two options, which are widgets 0 and 1
            "template_with_radiobutton_stream",
            lambda s: name_checkbox_like_radio_group(s, "last"),
            "group",
            "Radio",
        ),
    ],
    ids=["kids", "radio_options"],
)
def test_reject_renames_of_one_field_to_two_keys(request, template, build, key, kind):
    # the widgets share their field's name, so only one key could be kept
    obj = PdfWrapper(build(request.getfixturevalue(template)))
    keys = list(obj.widgets)
    output = obj.read()
    obj.update_widget_key(key, "first", 0).update_widget_key(key, "second", 1)

    with pytest.raises(InvalidInputError) as error:
        obj.commit_widget_key_updates()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        f"{kind} field '{key}' has widgets 0 and 1 in one field, so "
        "update_widget_key argument 'new_key' can't be both 'first' and 'second'."
    )
    assert list(obj.widgets) == keys
    assert obj.read() == output
    # the queue is kept
    with pytest.raises(InvalidInputError):
        obj.commit_widget_key_updates()


def test_rename_widgets_of_one_field_to_one_key(template_stream):
    obj = PdfWrapper(with_split_widgets(template_stream, "test", 2))
    obj.update_widget_key("test", "renamed", 0).update_widget_key("test", "renamed", 1)
    obj.commit_widget_key_updates()

    assert "test" not in obj.widgets
    assert len(get_widget_states(obj.read(), "renamed")) == 2


@pytest.mark.parametrize(
    ("renames", "message"),
    [
        (
            [("check", "test")],
            (
                "update_widget_key argument 'new_key' of Checkbox field 'check' "
                "must not be the key of a field of another type, such as Text "
                "field 'test'."
            ),
        ),
        (
            # each new key is free, but the renames give it to both fields
            [("check", "new"), ("test", "new")],
            (
                "update_widget_key argument 'new_key' of Checkbox field 'check' "
                "must not be the key of a field of another type, such as Text "
                "field 'new'."
            ),
        ),
    ],
)
def test_reject_rename_to_key_of_field_of_another_type(
    template_stream, renames, message
):
    # the key would give access to only one of the fields
    obj = PdfWrapper(template_stream)
    obj.widgets["check"].value = True
    keys = list(obj.widgets)
    output = obj.read()
    for old_key, new_key in renames:
        obj.update_widget_key(old_key, new_key)

    with pytest.raises(InvalidInputError) as error:
        obj.commit_widget_key_updates()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == message
    assert list(obj.widgets) == keys
    assert obj.widgets["check"].value is True
    assert obj.read() == output
    # the queue is kept
    with pytest.raises(InvalidInputError):
        obj.commit_widget_key_updates()


@pytest.mark.parametrize(
    ("radio_name", "new_key"),
    [
        ("radio", "group"),
        # "group" gives access to the checkbox, and index 0 is the radio
        # group's first option, so the error names the radio group
        ("group", "check_2"),
    ],
)
def test_reject_rename_of_radio_group_to_key_of_checkbox(
    template_with_radiobutton_stream, radio_name, new_key
):
    # the radio group "outer.<radio_name>" comes before the checkbox "group"
    stream = name_checkbox_like_radio_group(
        template_with_radiobutton_stream, "last", radio_name=radio_name
    )
    obj = PdfWrapper(stream)
    output = obj.read()

    with pytest.raises(InvalidInputError) as error:
        obj.update_widget_key(radio_name, new_key, 0).commit_widget_key_updates()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        f"update_widget_key argument 'new_key' of Radio field '{radio_name}' must "
        "not be the key of a field of another type, such as Checkbox field "
        f"'{new_key}'."
    )
    assert obj.read() == output


def test_rename_radio_group_keeps_field_of_another_type_with_its_key(
    template_with_radiobutton_stream,
):
    # the checkbox "group" comes before the radio group "outer.group", so the
    # key gives access to the radio group, whose options are renamed alone
    stream = name_checkbox_like_radio_group(template_with_radiobutton_stream, "first")
    obj = PdfWrapper(stream)
    obj.update_widget_key("group", "fresh").commit_widget_key_updates()

    for widgets in (obj.widgets, PdfWrapper(obj.read()).widgets):
        assert type(widgets["group"]) is Checkbox
        assert isinstance(widgets["fresh"], Radio)
        assert widgets["fresh"].number_of_options == 2


def test_commit_widget_key_updates_without_pdf():
    # a wrapper without a PDF has no fields to rename
    assert PdfWrapper().commit_widget_key_updates().widgets == {}
    obj = PdfWrapper().update_widget_key("a", "b")
    with pytest.raises(InvalidInputError) as error:
        obj.commit_widget_key_updates()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "update_widget_key argument 'old_key' must be the key of a field, not 'a'."
    )
    assert obj.widgets == {}


@pytest.mark.parametrize(
    ("args", "builtin", "message"),
    [
        ((5, "x"), TypeError, "argument 'old_key' must be a string, not int."),
        (("test", 5), TypeError, "argument 'new_key' must be a string, not int."),
        (("test", ""), ValueError, "argument 'new_key' must not be empty."),
        (("test", "x", "0"), TypeError, "argument 'index' must be an integer, not str."),
        (("test", "x", True), TypeError, "argument 'index' must be an integer, not bool."),
        (("test", "x", -1), ValueError, "argument 'index' must be at least 0, not -1."),
    ],
)  # fmt: skip
def test_reject_update_widget_key_arguments(template_stream, args, builtin, message):
    obj = PdfWrapper(template_stream)

    with pytest.raises(InvalidInputError) as error:
        obj.update_widget_key(*args)

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"update_widget_key {message}"
    # nothing was queued
    obj.commit_widget_key_updates()
    assert list(obj.widgets) == list(PdfWrapper(template_stream).widgets)


@pytest.mark.parametrize(
    ("template", "old_key", "index", "message"),
    [
        (
            "sample_template.pdf",
            "nope",
            0,
            (
                "update_widget_key argument 'old_key' must be the key of a "
                "field, not 'nope'."
            ),
        ),
        (
            "sample_template.pdf",
            "test",
            1,
            (
                "Text field 'test' has 1 widget with its key, so "
                "update_widget_key argument 'index' must be 0, not 1."
            ),
        ),
        (
            "733.pdf",
            "Description[0]",
            10,
            (
                "Text field 'Description[0]' has 10 widgets with its key, so "
                "update_widget_key argument 'index' must be from 0 to 9, not 10."
            ),
        ),
    ],
)
def test_reject_rename_of_missing_widget(
    static_pdfs, template, old_key, index, message
):
    # which was ignored
    path = os.path.join(static_pdfs, template)
    obj = PdfWrapper(path)
    keys = list(obj.widgets)
    output = obj.read()
    other = next(key for key in keys if key != old_key)
    # a rename that is allowed comes first, and isn't made either
    obj.update_widget_key(other, "renamed").update_widget_key(old_key, "new", index)

    with pytest.raises(InvalidInputError) as error:
        obj.commit_widget_key_updates()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == message
    assert list(obj.widgets) == keys
    assert obj.read() == output


def test_rename_radio_group_with_any_index(template_with_radiobutton_stream):
    # a radio group renames all its options, whatever the index
    obj = PdfWrapper(template_with_radiobutton_stream)
    obj.update_widget_key("radio_1", "renamed", index=5).commit_widget_key_updates()

    assert obj.widgets["renamed"].number_of_options == 2
    assert "radio_1" not in PdfWrapper(obj.read()).widgets


@pytest.mark.parametrize(
    ("renames", "expected"),
    [
        ([("x", "new", 0)], [["new", "y", "unknown"], "new"]),
        # the fields swap their names
        ([("x", "y", 0), ("y", "x", 0)], [["y", "x", "unknown"], "y"]),
    ],
    ids=["one", "swap"],
)
def test_rename_keeps_action_targets(renames, expected):
    obj = PdfWrapper(
        with_named_targets(text_fields(["x", "y"]), ["x", "y", "unknown"], "x")
    )
    for old_key, new_key, index in renames:
        obj.update_widget_key(old_key, new_key, index)
    obj.commit_widget_key_updates()

    assert get_named_targets(obj.read()) == expected


def test_rename_one_of_two_fields_keeps_action_targets():
    # both fields are named "x", so the action acts on both
    stream = with_named_targets(text_fields(["x", "y"]), "x")
    with Pdf.open(BytesIO(stream)) as pdf:
        get_field(pdf, "y").T = String("x")
        stream = save(pdf)
    obj = PdfWrapper(stream).update_widget_key("x", "new", 1)

    (names,) = get_named_targets(obj.commit_widget_key_updates().read())
    assert sorted(names) == ["new", "x"]
