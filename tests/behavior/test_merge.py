# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Pdf

from PyPDFForm import (
    BlankPage,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    PdfArray,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm.lib.constants import DA, UNIQUE_SUFFIX_LENGTH, T, V
from PyPDFForm.lib.template import get_widgets_by_page
from tests.support.builders import (
    below_unnamed_parent,
    get_field,
    put_under_outer,
    save,
    under_parents,
    with_catalog_extras,
    with_key_in_two_trees,
)
from tests.support.checks import assert_error_category


def test_addition_operator_3_times(template_stream, data_dict):
    result = PdfWrapper()

    for _ in range(3):
        result += PdfWrapper(template_stream).fill(data_dict)

    assert len((result + PdfWrapper()).read()) == len(result.read())
    assert (result + PdfWrapper()).read() == result.read()
    assert len(result.pages) == len(PdfWrapper(template_stream).pages) * 3

    result_2 = PdfWrapper()

    for _ in range(3):
        result_2 += PdfWrapper(template_stream).fill(data_dict).pages

    assert len(result_2.pages) == len(result.pages)


def test_merging_unique_suffix(template_stream):
    result = PdfWrapper()

    for i in range(10):
        obj = PdfWrapper(
            PdfWrapper(template_stream).fill({"test": f"value-{i}"}).read()
        )
        result += obj

    merged = PdfWrapper(result.read())

    for page, widgets in get_widgets_by_page(result.read()).items():
        for widget in widgets:
            assert widget[T] in merged.widgets
            if widget[T] == "test":
                assert widget[V] == "value-0"
            elif V in widget and "value-" in widget[V]:
                assert widget[V] == f"value-{page // 3}"
                assert widget[T].split("-")[0] == "test"
                assert len(widget[T].split("-")[1]) == UNIQUE_SUFFIX_LENGTH


def test_merge_preserve_font_and_data(template_stream, sample_font_stream):
    result = PdfWrapper()

    for i in range(10):
        obj = PdfWrapper(template_stream).register_font("new_font", sample_font_stream)
        obj.widgets["test"].font = "new_font"
        result += obj.fill({"test": f"test_{i}"})

    for page, widgets in get_widgets_by_page(result.read()).items():
        for widget in widgets:
            if widget[T] == "test":
                assert widget[V] == "test_0"
                assert widget[DA].startswith("/F1")
            elif widget[T].startswith("test-"):
                assert widget[V] == f"test_{page // 3}"
                assert widget[DA].startswith("/F1")


def test_merge(template_stream):
    pdf_list = PdfArray()
    for i in range(20):
        pdf_list.append(
            PdfWrapper(template_stream).fill(
                {
                    "test": f"test_1_{i}",
                    "check": True,
                    "test_2": f"test_2_{i}",
                    "check_2": False,
                    "test_3": f"test_3_{i}",
                    "check_3": True,
                }
            )
        )

    result = pdf_list.merge()
    assert len(result.pages) == 60

    for page, fields in get_widgets_by_page(result.read()).items():
        for field in fields:
            key = field[T]
            if key.startswith("test-"):
                assert field[V] == f"test_1_{int(page / 3)}"
            elif key.startswith("test_2-"):
                assert field[V] == f"test_2_{int(page / 3)}"
            elif key.startswith("test_3-"):
                assert field[V] == f"test_3_{int(page / 3 - 0.5)}"


def test_merge_empty_and_one_item(template_stream, sample_font_stream, data_dict):
    result = PdfArray().merge()
    assert isinstance(result, PdfWrapper)
    assert result.read() == b""

    empty = PdfWrapper()
    result = PdfArray([empty]).merge()
    assert result is not empty
    assert result.read() == b""

    source = (
        PdfWrapper(template_stream, need_appearances=True)
        .register_font("new_font", sample_font_stream)
        .fill(data_dict)
    )
    for pdfs in ([source], [PdfWrapper(), source, PdfWrapper()]):
        result = PdfArray(pdfs).merge()
        assert result is not source
        assert getattr(result, "need_appearances")
        assert result.fonts == source.fonts
        assert result.read() == source.read()
        assert PdfArray([result]).merge().read() == source.read()
        assert result.data == source.data
        assert PdfWrapper(result.read()).data == PdfWrapper(source.read()).data
        assert len(result.pages) == len(source.pages)

        result.fill({"test": "changed"})
        assert source.data["test"] == data_dict["test"]

    source.update_widget_key("test_2", "renamed")
    result = PdfArray([source]).merge()
    result.commit_widget_key_updates()
    assert "renamed" in result.widgets
    assert "test_2" in source.widgets


@pytest.mark.parametrize("version", ["1.7", "2.0"])
@pytest.mark.parametrize("padded", [False, True])
def test_merge_copy_preserves_version(template_stream, version, padded):
    source = PdfWrapper(template_stream).change_version(version)
    source.widgets["test"].font_size = 18
    result = PdfArray([source, PdfWrapper()] if padded else [source]).merge()

    assert result.version == source.version == version
    assert result.read().startswith(f"%PDF-{version}".encode())
    assert result.read() == source.read()


def test_merge_copy_preserves_widget_settings(pdf_samples, image_samples, tmp_path):
    template = os.path.join(
        pdf_samples, "signature", "sample_template_with_signature_overlap.pdf"
    )
    image = os.path.join(image_samples, "small_icon.png")
    expected = PdfWrapper(template)
    expected.widgets["signature"].preserve_aspect_ratio = False
    expected = expected.fill({"signature": image}).read()

    source = PdfWrapper(template)
    source.widgets["signature"].preserve_aspect_ratio = False
    for pdfs in ([source], [source, PdfWrapper()]):
        result = PdfArray(pdfs).merge()
        assert result.widgets["signature"] is not source.widgets["signature"]
        assert result.widgets["signature"].preserve_aspect_ratio is False
        assert result.fill({"signature": image}).read() == expected
    assert "signature" in source.widgets

    script = tmp_path / "script.js"
    script.write_text('app.alert("hello");')
    with open(script) as f:
        source.widgets["signature"].on_hovered_over_javascript = f
        result = PdfArray([source]).merge()
    assert result.widgets["signature"].on_hovered_over_javascript is f


@pytest.mark.parametrize(
    ("merge", "message"),
    [
        (
            lambda obj: obj + 5,
            (
                "PdfWrapper + argument 'other' must be a PdfWrapper or a "
                "sequence of them, not int."
            ),
        ),
        (
            lambda obj: obj + [obj, "b"],
            "PdfWrapper + argument 'other' item 1 must be a PdfWrapper, not str.",
        ),
        (
            lambda obj: PdfArray([obj, 5]).merge(),
            "PdfArray item 1 must be a PdfWrapper, not int.",
        ),
        (
            lambda obj: PdfArray([obj, 5]).merge_forms(),
            "PdfArray item 1 must be a PdfWrapper, not int.",
        ),
        (
            lambda obj: PdfArray([obj]).merge_forms(collisions=None),  # type: ignore
            "PdfArray.merge_forms argument 'collisions' must be a string, not NoneType.",
        ),
    ],
)
def test_reject_merge_of_other_objects(template_stream, merge, message):
    with pytest.raises(InvalidInputError) as error:
        merge(PdfWrapper(template_stream))

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == message


def test_reject_merge_forms_policy(template_stream):
    with pytest.raises(InvalidInputError) as error:
        PdfArray([PdfWrapper(template_stream)]).merge_forms(collisions="random")

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge_forms argument 'collisions' must be one of 'rename' or "
        "'error', not 'random'."
    )


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
def test_merge_forms_renames_copies(
    template_stream, full, assert_catalog_fields, assert_page_ownership
):
    # three copies of a form with "outer.test" and five root fields
    test = "outer.test" if full else "test"
    others = ["check", "test_2", "check_2", "test_3", "check_3"]
    inputs = [
        PdfWrapper(
            put_under_outer(template_stream, ["test"], {}), use_full_widget_name=full
        ).fill({test: f"value {i}", "check": i == 1})
        for i in range(3)
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    pdf, names = PdfArray(inputs).merge_forms()

    # "outer" is renamed, so every full name is unique, and without full
    # names, so is "test", whose short name still collides
    assert names == [
        {test: test, **{key: key for key in others}},
        *(
            {
                test: f"outer-{n}.test" if full else f"test-{n}",
                **{key: f"{key}-{n}" for key in others},
            }
            for n in (1, 2)
        ),
    ]
    assert_catalog_fields(
        pdf.read(),
        [f"outer{suffix}.test{'' if full else suffix}" for suffix in ("", "-1", "-2")]
        + [f"{key}{suffix}" for key in others for suffix in ("", "-1", "-2")],
    )
    assert_page_ownership(pdf.read())
    reopened = PdfWrapper(pdf.read(), use_full_widget_name=full)
    for each, mapping in zip(inputs, names, strict=True):
        expected = PdfWrapper(each.read(), use_full_widget_name=full).data
        assert {key: reopened.data[new] for key, new in mapping.items()} == expected

    # the inputs don't change, and the result is a new wrapper
    assert [(list(each.widgets), each.read()) for each in inputs] == before
    assert all(pdf is not each for each in inputs)


@pytest.mark.parametrize(
    ("full", "expected"),
    [(True, {"p2.name": "p2.name"}), (False, {"name": "name-1"})],
    ids=["full", "short"],
)
def test_merge_forms_names_below_other_parents(full, expected):
    # "p1.name" and "p2.name" have the same short name and different full names
    inputs = [
        PdfWrapper(
            under_parents(
                PdfWrapper(BlankPage())
                .bulk_create_fields(
                    [Fields.TextField(name=parent, page_number=1, x=100, y=100)]
                )
                .fill({parent: parent})
                .read(),
                [parent],
                "name",
            ),
            use_full_widget_name=full,
        )
        for parent in ("p1", "p2")
    ]

    pdf, names = PdfArray(inputs).merge_forms(collisions="error" if full else "rename")

    assert names[1] == expected
    reopened = PdfWrapper(pdf.read(), use_full_widget_name=full)
    assert reopened.data == {
        next(iter(names[0])): "p1",
        **dict.fromkeys(expected.values(), "p2"),
    }


def test_merge_forms_renames_radio_group(template_with_radiobutton_stream):
    # without full names, "outer.radio_1" collides by its short name, and
    # its options are renamed once, as one field
    stream = put_under_outer(template_with_radiobutton_stream, ["radio_1"], {})
    inputs = [PdfWrapper(stream).fill({"radio_1": i}) for i in (0, 1)]

    pdf, names = PdfArray(inputs).merge_forms()

    assert names[1]["radio_1"] == "radio_1-1"
    reopened = PdfWrapper(pdf.read())
    assert (reopened.data["radio_1"], reopened.data["radio_1-1"]) == (0, 1)
    assert reopened.widgets["radio_1-1"].number_of_options == 2


def test_merge_forms_renames_key_below_unnamed_field(template_stream):
    # the full names of "test" and "test_2" start at "inner", below a field
    # without a name below "outer", so renaming "outer" doesn't change them
    stream = below_unnamed_parent(template_stream, ["test", "test_2"])
    inputs = [PdfWrapper(stream, use_full_widget_name=True) for _ in range(2)]
    assert "inner.test" in inputs[0].widgets

    pdf, names = PdfArray(inputs).merge_forms()

    assert (names[1]["inner.test"], names[1]["inner.test_2"]) == (
        "inner-1.test",
        "inner-1.test_2",
    )
    keys = [new for mapping in names for new in mapping.values()]
    assert sorted(PdfWrapper(pdf.read(), use_full_widget_name=True).widgets) == (
        sorted(keys)
    )


def test_merge_forms_skips_names_inputs_have(template_stream):
    # "check" of the first input is renamed "test-1", so the second input's
    # "test" becomes "test-2", and its "check" collides with nothing
    first = PdfWrapper(template_stream)
    first.update_widget_key("check", "test-1").commit_widget_key_updates()

    _, names = PdfArray([first, PdfWrapper(template_stream)]).merge_forms()

    assert (names[1]["test"], names[1]["check"]) == ("test-2", "check")


def test_merge_forms_fields_without_widget_or_name(template_stream):
    # each input has "hidden_business_id", which has no widget and which
    # merging doesn't keep, an unnamed root field that is its own kid, and
    # "test", which has no name and so is keyed None without full names
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        del get_field(pdf, "test")["/T"]
        unnamed = pdf.make_indirect(Dictionary())
        unnamed.Kids = Array([unnamed])
        pdf.Root.AcroForm.Fields.append(unnamed)
        stream = save(pdf)
    inputs = [PdfWrapper(stream).fill({None: f"value {i}"}) for i in range(2)]

    pdf, names = PdfArray(inputs).merge_forms()

    assert names[1][None] is None
    assert names[1]["test_2"] == "test_2-1"
    with Pdf.open(BytesIO(pdf.read())) as merged:
        roots = [str(each.get("/T", "")) for each in merged.Root.AcroForm.Fields]
    assert {"group-1", "submit_button-1"} <= set(roots)
    assert "hidden_business_id" not in roots


def test_merge_forms_raises_for_collisions(template_stream):
    other = PdfWrapper(BlankPage()).bulk_create_fields(
        [Fields.TextField(name="other", page_number=1, x=100, y=100)]
    )
    inputs = [PdfWrapper(template_stream), other, PdfWrapper(template_stream)]
    before = [(list(each.widgets), each.read()) for each in inputs]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge_forms(collisions="error")

    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge_forms argument 'collisions' is 'error', but fields "
        "collide with an earlier input's: input 2 has 'test', 'check', "
        "'test_2', 'check_2', 'test_3', 'check_3'."
    )
    assert [(list(each.widgets), each.read()) for each in inputs] == before


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
def test_merge_forms_raises_for_collisions_renaming_would_avoid(full):
    # renaming the second input's "a" also renames its field "a.x" to "a-1.x",
    # so the third input's "a.x" no longer collides; the error policy compares
    # the inputs as they are, so it reports both collisions
    inputs = [
        PdfWrapper(
            PdfWrapper(BlankPage())
            .bulk_create_fields(
                [
                    Fields.TextField(name=name, page_number=1, x=100, y=100 + 50 * i)
                    for i, name in enumerate(names)
                ]
            )
            .read(),
            use_full_widget_name=full,
        )
        for names in (["a"], ["a", "a.x"], ["a.x"])
    ]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge_forms(collisions="error")
    _, names = PdfArray(inputs).merge_forms()

    assert str(error.value) == (
        "PdfArray.merge_forms argument 'collisions' is 'error', but fields "
        "collide with an earlier input's: input 1 has 'a'; input 2 has 'a.x'."
    )
    assert names == [{"a": "a"}, {"a": "a-1", "a.x": "a-1.x"}, {"a.x": "a.x"}]


@pytest.mark.parametrize(
    ("full", "expected"),
    [
        (False, {"a.x": "a-1.x", "q": "q"}),
        (True, {"a.x": "a-1.x", "a.y.q": "a-1.y.q"}),
    ],
    ids=["short", "full"],
)
def test_merge_forms_reports_roots_with_part_of_a_key(full, expected):
    # both inputs have a field named "a.x" and a root "a.y" with the kid "p"
    # and then "q"; renaming "a" for the key "a.x" also renames "a.y", but the
    # error reports "a.y" too, since it isn't the start of "a.x"
    stream = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.TextField(name=name, page_number=1, x=100, y=100 + 50 * i)
                for i, name in enumerate(["a.x", "a.y"])
            ]
        )
        .read()
    )
    inputs = [
        PdfWrapper(under_parents(stream, ["a.y"], kid), use_full_widget_name=full)
        for kid in ("p", "q")
    ]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge_forms(collisions="error")
    _, names = PdfArray(inputs).merge_forms()

    assert str(error.value).endswith("input 1 has 'a.x', 'a.y'.")
    assert names[1] == expected


def test_reject_merge_forms_of_lookup_modes(template_stream):
    # a key can't always name the same fields in both modes, such as a short
    # name that fills "p1.name" and "p2.name"; an empty input has no keys
    inputs = [
        PdfWrapper(use_full_widget_name=True),
        PdfWrapper(template_stream),
        PdfWrapper(template_stream, use_full_widget_name=True),
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    with pytest.raises(InvalidInputError) as error:
        PdfArray(inputs).merge_forms()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge_forms needs one use_full_widget_name, but item 1 has "
        "False and item 2 has True."
    )
    assert [(list(each.widgets), each.read()) for each in inputs] == before


@pytest.mark.parametrize("collisions", ["rename", "error"])
def test_merge_forms_keeps_queued_changes(template_stream, collisions):
    # the second input has a queued tooltip, which the merged PDF gets and the
    # input keeps queued, also when merging raises; committing would clear it
    first = PdfWrapper(template_stream)
    second = PdfWrapper(template_stream)
    second.widgets["test"].tooltip = "queued"
    queued = list(second.widgets["test"].hooks_to_trigger)

    if collisions == "error":
        with pytest.raises(InvalidOperationError):
            PdfArray([first, second]).merge_forms(collisions=collisions)
    else:
        pdf, names = PdfArray([first, second]).merge_forms()
        assert PdfWrapper(pdf.read()).widgets[names[1]["test"]].tooltip == "queued"
        assert PdfWrapper(pdf.read()).widgets["test"].tooltip is None

    assert second.widgets["test"].hooks_to_trigger == queued

    # a single input is copied with the change
    pdf, _ = PdfArray([second]).merge_forms()
    assert second.widgets["test"].hooks_to_trigger == queued
    assert PdfWrapper(pdf.read()).widgets["test"].tooltip == "queued"
    # and reading the input still writes it
    assert PdfWrapper(second.read()).widgets["test"].tooltip == "queued"


@pytest.mark.parametrize("earlier", ["key", "root"])
def test_merge_forms_keeps_fields_of_a_key_together(template_stream, earlier):
    # the second input's root "test" and "test_2.test" are text fields that the
    # short name "test" fills together; the first input has the key "test", or
    # a root "test" whose field has the short name "x"
    first = PdfWrapper(
        template_stream
        if earlier == "key"
        else under_parents(template_stream, ["test"], "x")
    )
    second = PdfWrapper(under_parents(template_stream, ["test_2"], "test"))

    pdf, names = PdfArray([first, second]).merge_forms()

    assert names[1]["test"] == "test-1"
    filled = PdfWrapper(pdf.read()).fill({"test-1": "both"})
    data = PdfWrapper(filled.read(), use_full_widget_name=True).data
    assert (data["test-1"], data["test_2-1.test-1"]) == ("both", "both")


def test_merge_forms_renames_a_name_throughout_an_input(template_stream):
    # the second input's "inner.test" fills "test" below an unnamed field and
    # the root "inner"'s "test"; renaming "inner" for the colliding
    # "inner.test_2" renames both fields named "inner", so it still fills both
    inputs = [
        PdfWrapper(
            below_unnamed_parent(template_stream, ["test_2"]),
            use_full_widget_name=True,
        ),
        PdfWrapper(with_key_in_two_trees(template_stream), use_full_widget_name=True),
    ]
    assert sorted(inputs[1].widgets) == sorted(
        ["inner.test", "inner.test_2", "check", "check_2", "check_3"]
    )

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge_forms(collisions="error")
    # the colliding keys, and then "outer", the root whose name collides
    assert str(error.value).endswith(
        "input 1 has 'check', 'inner.test_2', 'check_2', 'check_3', 'outer'."
    )

    pdf, names = PdfArray(inputs).merge_forms()

    assert names[1] == {
        "inner.test": "inner-1.test",
        "inner.test_2": "inner-1.test_2",
        "check": "check-1",
        "check_2": "check_2-1",
        "check_3": "check_3-1",
    }
    filled = PdfWrapper(pdf.read(), use_full_widget_name=True).fill(
        {"inner-1.test": "both"}
    )
    with Pdf.open(BytesIO(filled.read())) as merged:
        values = [
            str(annot.get("/V"))
            for page in merged.pages
            for annot in page.get("/Annots", [])
            if str(annot.get("/T")) == "test" and "/Parent" in annot
        ]
    # the two fields named "test" below the second input's "inner-1" fields
    assert values == ["both", "both"]


def test_merge_forms_skips_new_names_in_dotted_names():
    # the first input has fields named "a" and "a-1.x", and the second's root
    # "a" has a kid "x", so renaming the root "a-1" would give the key "a-1.x"
    first = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.TextField(name=name, page_number=1, x=100, y=100 + 50 * i)
                for i, name in enumerate(["a", "a-1.x"])
            ]
        )
        .fill({"a": "root", "a-1.x": "dotted"})
    )
    second = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField(name="a", page_number=1, x=100, y=100)])
        .fill({"a": "nested"})
    )
    inputs = [
        PdfWrapper(first.read(), use_full_widget_name=True),
        PdfWrapper(under_parents(second.read(), ["a"], "x"), use_full_widget_name=True),
    ]

    pdf, names = PdfArray(inputs).merge_forms()

    assert names == [{"a": "a", "a-1.x": "a-1.x"}, {"a.x": "a-2.x"}]
    assert PdfWrapper(pdf.read(), use_full_widget_name=True).data == {
        "a": "root",
        "a-1.x": "dotted",
        "a-2.x": "nested",
    }


def test_merge_forms_renames_parts_of_dotted_names():
    # the second input's key "a.x" fills a field named "a.x" and "x" below a
    # root "a"; the first input's root "a" makes "a" collide, and it is
    # replaced in both names, so "a-1.x" still fills both
    first = PdfWrapper(BlankPage()).bulk_create_fields(
        [Fields.TextField(name="a", page_number=1, x=100, y=100)]
    )
    second = PdfWrapper(BlankPage()).bulk_create_fields(
        [
            Fields.TextField(name=name, page_number=1, x=100, y=100 + 50 * i)
            for i, name in enumerate(["a.x", "a"])
        ]
    )
    inputs = [
        PdfWrapper(first.read(), use_full_widget_name=True),
        PdfWrapper(under_parents(second.read(), ["a"], "x"), use_full_widget_name=True),
    ]
    assert list(inputs[1].widgets) == ["a.x"]

    pdf, names = PdfArray(inputs).merge_forms()

    assert names == [{"a": "a"}, {"a.x": "a-1.x"}]
    filled = PdfWrapper(pdf.read(), use_full_widget_name=True).fill({"a-1.x": "after"})
    with Pdf.open(BytesIO(filled.read())) as merged:
        widgets = [
            (str(annot.T), str(annot.get("/V", "")))
            for page in merged.pages
            for annot in page.Annots
        ]
    assert widgets == [("a", ""), ("a-1.x", "after"), ("x", "after")]


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
def test_merge_forms_renames_first_part_after_periods(full):
    # ".x" starts with an empty part, so its first part that isn't, "x", is
    # renamed
    inputs = [
        PdfWrapper(
            PdfWrapper(BlankPage())
            .bulk_create_fields(
                [Fields.TextField(name=".x", page_number=1, x=100, y=100)]
            )
            .fill({".x": value})
            .read(),
            use_full_widget_name=full,
        )
        for value in ("first", "second")
    ]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge_forms(collisions="error")
    assert str(error.value).endswith("input 1 has '.x'.")
    pdf, names = PdfArray(inputs).merge_forms()

    assert names == [{".x": ".x"}, {".x": ".x-1"}]
    assert PdfWrapper(pdf.read(), use_full_widget_name=full).data == {
        ".x": "first",
        ".x-1": "second",
    }


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
@pytest.mark.parametrize("shape", ["field", "root"])
def test_reject_merge_forms_of_names_with_only_periods(full, shape):
    # a field named ".", or a root "." with the kid "a" and then "b", which
    # has no part to rename
    stream = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField(name=".", page_number=1, x=100, y=100)])
        .read()
    )
    inputs = [
        PdfWrapper(
            under_parents(stream, ["."], kid) if shape == "root" else stream,
            use_full_widget_name=full,
        )
        for kid in ("a", "b")
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge_forms(collisions="error")
    assert str(error.value).endswith("input 1 has '.'.")
    with pytest.raises(UnsupportedFeatureError) as error:
        PdfArray(inputs).merge_forms()

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge_forms can't rename a name or key with only periods, "
        "but these collide with an earlier input's: input 1 has '.'."
    )
    assert [(list(each.widgets), each.read()) for each in inputs] == before


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
def test_merge_forms_pages_of_nested_form(template_stream, full):
    # the stored PDF of a page has no /AcroForm, so the root "outer" of each
    # page's fields is found from its widgets
    form = PdfWrapper(
        put_under_outer(template_stream, ["test", "test_2"], {}),
        use_full_widget_name=full,
    )
    pages = [form.pages[0], form.pages[1]]

    with pytest.raises(InvalidOperationError):
        PdfArray(pages).merge_forms(collisions="error")
    pdf, names = PdfArray(pages).merge_forms()

    test_2 = "outer.test_2" if full else "test_2"
    assert names[1] == {
        test_2: "outer-1.test_2" if full else "test_2",
        "check_2": "check_2",
    }
    with Pdf.open(BytesIO(pdf.read())) as merged:
        roots = [str(each.get("/T")) for each in merged.Root.AcroForm.Fields]
    assert roots == ["outer", "check", "outer-1", "check_2"]


def test_merge_forms_pages(template_stream, sample_font_stream, data_dict):
    form = (
        PdfWrapper(template_stream, need_appearances=True)
        .register_font("new_font", sample_font_stream)
        .fill(data_dict)
    )
    pages = form.pages

    # the pages have different fields, and the result has the first one's
    # user parameters and fonts
    pdf, names = pages.merge_forms()
    assert names == [{key: key for key in page.widgets} for page in pages]
    assert PdfWrapper(pdf.read()).data == PdfWrapper(form.read()).data
    assert getattr(pdf, "need_appearances")
    # merged pages don't keep the fonts of the form's /DR, only registered ones
    assert pdf.fonts == pages[0].fonts == ["new_font"]

    # the first page, and a slice merged with `+` that starts with it
    inputs = [pages[0], pages[0:2]]
    pdf, names = PdfArray(inputs).merge_forms()
    assert names[1] == {
        "test": "test-1",
        "check": "check-1",
        "test_2": "test_2",
        "check_2": "check_2",
    }
    reopened = PdfWrapper(pdf.read())
    for each, mapping in zip(inputs, names, strict=True):
        expected = PdfWrapper(each.read()).data
        assert {key: reopened.data[new] for key, new in mapping.items()} == expected


def test_merge_forms_empty_and_one_item(template_stream, sample_font_stream, data_dict):
    pdf, names = PdfArray().merge_forms()
    assert (pdf.read(), names) == (b"", [])

    empty = PdfWrapper()
    pdf, names = PdfArray([empty]).merge_forms()
    assert pdf is not empty
    assert (pdf.read(), names) == (b"", [{}])

    source = (
        PdfWrapper(template_stream, need_appearances=True)
        .register_font("new_font", sample_font_stream)
        .fill(data_dict)
    )
    for inputs in ([source], [PdfWrapper(), source, PdfWrapper()]):
        pdf, names = PdfArray(inputs).merge_forms()
        assert pdf is not source
        assert getattr(pdf, "need_appearances")
        assert pdf.fonts == source.fonts
        assert pdf.read() == source.read()
        assert names == [
            {key: key for key in each.widgets} if each is source else {}
            for each in inputs
        ]
