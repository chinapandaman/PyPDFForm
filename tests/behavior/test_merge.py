# -*- coding: utf-8 -*-

import os

import pytest

from PyPDFForm import Fields, InvalidInputError, PdfArray, PdfWrapper
from PyPDFForm.lib.constants import DA, UNIQUE_SUFFIX_LENGTH, T, V
from PyPDFForm.lib.middleware.checkbox import Checkbox
from PyPDFForm.lib.template import get_widgets_by_page
from tests.support.builders import text_fields, under_parents, with_split_widgets
from tests.support.checks import assert_error_category, get_widget_states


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


@pytest.mark.parametrize(
    ("build_left", "build_right", "key", "widgets", "kept"),
    [
        (
            # "test" is one field with two widgets, so renaming widget 0 for
            # the collision replaces the pending rename of widget 1
            lambda s: s,
            lambda s: with_split_widgets(s, "test", 2),
            "test",
            2,
            False,
        ),
        (
            # "name" is two fields, so the pending rename of the second is made
            lambda s: under_parents(s, ["test"], "name"),
            lambda s: under_parents(s, ["test", "test_2"], "name"),
            "name",
            1,
            True,
        ),
    ],
    ids=["one_field", "two_fields"],
)
def test_merge_with_pending_rename_by_index(
    template_stream, build_left, build_right, key, widgets, kept
):
    left = PdfWrapper(build_left(template_stream))
    right = PdfWrapper(build_right(template_stream))
    right.update_widget_key(key, "manual", 1)
    merged = PdfWrapper((left + right).read())

    (suffixed,) = [each for each in right.widgets if each.startswith(f"{key}-")]
    assert key not in right.widgets
    assert len(get_widget_states(right.read(), suffixed)) == widgets
    for keys in (right.widgets, merged.widgets):
        assert ("manual" in keys) is kept
    assert {key, suffixed} <= set(merged.widgets)


def test_merge_suffixes_pending_rename_to_key_of_left(template_stream):
    left = PdfWrapper(text_fields(["name"])).bulk_create_fields(
        [Fields.CheckBoxField(name="manual", page_number=1, x=300, y=100)]
    )
    # "name" collides, and the pending rename of its second field gives that
    # field the key of the left-hand checkbox
    right = PdfWrapper(under_parents(template_stream, ["test", "test_2"], "name"))
    right.update_widget_key("name", "manual", 1)
    merged = PdfWrapper((left + right).read())

    (suffixed,) = [each for each in right.widgets if each.startswith("name-")]
    suffix = suffixed[len("name") :]
    assert right.widgets[suffixed].page_number == 1
    assert right.widgets[f"manual{suffix}"].page_number == 2
    assert "manual" not in right.widgets
    # the key still gives access to the checkbox
    assert type(merged.widgets["manual"]) is Checkbox
    assert merged.fill({"manual": True}).widgets["manual"].value is True


def test_merge_renames_through_update_widget_key():
    class Protected(PdfWrapper):
        def update_widget_key(self, old_key, new_key, index=0):
            if old_key == "test":
                msg = "'test' is protected"
                raise ValueError(msg)
            return super().update_widget_key(old_key, new_key, index)

    left = PdfWrapper(text_fields(["test"]))
    right = Protected(text_fields(["test"]))
    output = right.read()

    # the collision rename goes through the override, which rejects it
    with pytest.raises(ValueError, match="'test' is protected"):
        _ = left + right

    assert right.read() == output
    assert list(right.commit_widget_key_updates().widgets) == ["test"]


def test_merge_with_override_that_commits(template_stream):
    class CommitFirst(PdfWrapper):
        def update_widget_key(self, old_key, new_key, index=0):
            self.commit_widget_key_updates()
            return super().update_widget_key(old_key, new_key, index)

    left = PdfWrapper(text_fields(["name", "manual"]))
    # "name" is two fields, and the second is renamed to the colliding "manual"
    right = CommitFirst(under_parents(template_stream, ["test", "test_2"], "name"))
    right.update_widget_key("name", "manual", 1)
    # the override commits the pending rename before the collisions are queued
    _ = left + right

    (suffixed,) = [each for each in right.widgets if each.startswith("name-")]
    assert f"manual{suffixed[len('name') :]}" in right.widgets
    assert {"name", "manual"}.isdisjoint(right.widgets)


def test_failed_merge_with_override_that_commits(template_stream):
    class CommitFirst(PdfWrapper):
        def update_widget_key(self, old_key, new_key, index=0):
            self.commit_widget_key_updates()
            if old_key == "manual":
                msg = "'manual' is protected"
                raise ValueError(msg)
            return super().update_widget_key(old_key, new_key, index)

    left = PdfWrapper(text_fields(["name", "manual"]))
    right = CommitFirst(under_parents(template_stream, ["test", "test_2"], "name"))
    right.update_widget_key("name", "manual", 1)

    with pytest.raises(ValueError, match="'manual' is protected"):
        _ = left + right

    # the override committed the pending rename, so it isn't queued again
    keys = list(right.widgets)
    assert "manual" in keys
    assert list(right.commit_widget_key_updates().widgets) == keys


def test_merge_restores_pending_renames_when_commit_fails(template_stream):
    left = PdfWrapper(text_fields(["test"]))
    # "test" is one field with two widgets
    right = PdfWrapper(with_split_widgets(template_stream, "test", 2))
    output = right.read()
    # a text field can't take the key of a checkbox, so committing raises
    right.update_widget_key("test_2", "check")

    with pytest.raises(InvalidInputError):
        _ = left + right

    assert right.read() == output
    # the collision rename of "test" isn't queued anymore, so it doesn't
    # replace a rename queued after the merge
    right.update_widget_key("test_2", "corrected")
    right.update_widget_key("test", "manual", 1)
    right.commit_widget_key_updates()

    assert {"corrected", "manual"} <= set(right.widgets)
    assert not any(each.startswith("test-") for each in right.widgets)
    assert len(get_widget_states(right.read(), "manual")) == 2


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
