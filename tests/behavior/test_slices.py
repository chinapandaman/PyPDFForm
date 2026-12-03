# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pikepdf import Name, Pdf, String

from PyPDFForm import PdfArray, PdfWrapper
from PyPDFForm.lib.constants import PUSHBUTTON
from tests.support.builders import (
    change_widgets,
    put_under_outer,
    text_fields,
    under_parents,
    with_named_targets,
)
from tests.support.checks import get_named_targets


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
def test_slice_keeps_names_below_shared_parent(template_stream, full):
    # every page has fields below "outer", whose keys differ, so a slice keeps
    # their names, unlike merging, which renames a root field
    form = PdfWrapper(
        put_under_outer(template_stream, ["test", "test_2", "test_3"], {}),
        use_full_widget_name=full,
    ).fill({})

    result = form.pages[:]

    assert sorted(result.widgets) == sorted(form.widgets)
    assert sorted(PdfWrapper(result.read(), use_full_widget_name=True).widgets) == [
        "check",
        "check_2",
        "check_3",
        "outer.test",
        "outer.test_2",
        "outer.test_3",
    ]


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
def test_slice_renames_only_fields_with_colliding_keys(full):
    # "outer.x" collides, but its parent "outer", the field "outer.y" next to
    # it, and "z.x", which has the same last part, keep their names
    inputs = PdfArray(
        PdfWrapper(
            put_under_outer(text_fields(names), names[:2], {}),
            use_full_widget_name=full,
        )
        for names in (["x"], ["x", "y", "z.x"], ["x"])
    )
    key, other = ("outer.x", "outer.y") if full else ("x", "y")
    for i, each in enumerate(inputs):
        each.fill({key: f"value {i}"})
    before = [(list(each.widgets), each.read()) for each in inputs]

    result = inputs[:]

    assert result.data == {
        key: "value 0",
        f"{key}-1": "value 1",
        other: "",
        "z.x": "",
        f"{key}-2": "value 2",
    }
    assert PdfWrapper(result.read(), use_full_widget_name=full).data == result.data
    assert sorted(PdfWrapper(result.read(), use_full_widget_name=True).widgets) == [
        "outer.x",
        "outer.x-1",
        "outer.x-2",
        "outer.y",
        "z.x",
    ]
    assert [(list(each.widgets), each.read()) for each in inputs] == before


def test_slice_renames_names_with_only_periods():
    # the last part of "." is empty, and gets a number too
    inputs = PdfArray(PdfWrapper(text_fields(["."])) for _ in range(3))

    assert list(inputs[:].widgets) == [".", ".-1", ".-2"]


@pytest.mark.parametrize("dotted_first", [True, False])
def test_slice_renames_fields_with_colliding_full_names(dotted_first):
    # "a.b" and "b" below "a" have different keys and one full name
    inputs = [
        PdfWrapper(text_fields(["a.b"], {"a.b": "dotted"})),
        PdfWrapper(under_parents(text_fields(["a"], {"a": "nested"}), ["a"], "b")),
    ]
    result = PdfArray(inputs if dotted_first else inputs[::-1])[:]

    expected = ["dotted", "nested"] if dotted_first else ["nested", "dotted"]
    reopened = PdfWrapper(result.read(), use_full_widget_name=True)
    assert reopened.data == dict(zip(["a.b", "a.b-1"], expected, strict=True))


def test_slice_keeps_other_fields_of_key_with_colliding_full_name():
    # both fields of the second input have the key "b", and only one of them
    # has the full name of the first input's field
    nested = text_fields(["a", "z"], {"a": "A", "z": "Z"})
    inputs = PdfArray(
        [
            PdfWrapper(text_fields(["a.b"], {"a.b": "dotted"})),
            PdfWrapper(under_parents(nested, ["a", "z"], "b")),
        ]
    )

    reopened = PdfWrapper(inputs[:].read(), use_full_widget_name=True)

    assert reopened.data == {"a.b": "dotted", "a.b-1": "A", "z.b": "Z"}


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
@pytest.mark.parametrize(
    ("names", "expected"),
    [(["button"], ["x"]), (["x", "button"], ["x-1", "x-1"])],
    ids=["alone", "with_field"],
)
def test_slice_renames_push_button_only_with_field(full, names, expected):
    # the second page's push button "x" has the name of the first page's field,
    # and is renamed only with a field "x" of its own page
    def make_push_button(annot):
        annot.T = String("x")
        annot.FT = Name.Btn
        annot.Ff = PUSHBUTTON

    inputs = PdfArray(
        PdfWrapper(stream, use_full_widget_name=full)
        for stream in (
            text_fields(["x"]),
            change_widgets(text_fields(names), {"button": make_push_button}),
        )
    )

    with Pdf.open(BytesIO(inputs[:].read())) as pdf:
        assert [str(annot.T) for annot in pdf.pages[1].Annots] == expected


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
def test_slice_keeps_action_targets(full):
    form = put_under_outer(text_fields(["x", "y"]), ["x", "y"], {})
    inputs = PdfArray(
        PdfWrapper(stream, use_full_widget_name=full)
        for stream in (
            put_under_outer(text_fields(["x"]), ["x"], {}),
            with_named_targets(form, ["outer.x", "outer.y"], "outer.x", "outer"),
        )
    )

    # only "outer.x" is renamed, so the other names stay
    assert get_named_targets(inputs[:].read()) == [
        ["outer.x-1", "outer.y"],
        "outer.x-1",
        "outer",
    ]


def test_slice_empty_and_one_item(template_stream):
    inputs = PdfArray([PdfWrapper(template_stream)])

    assert inputs[1:] is None
    assert inputs[:] is inputs[0]
