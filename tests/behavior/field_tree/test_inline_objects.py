import pytest
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    FloatObject,
    IndirectObject,
    NullObject,
    NumberObject,
    PdfObject,
    TextStringObject,
)

from PyPDFForm._lib.pdf.fields import copy_finder
from PyPDFForm._lib.pdf.fields.copy_index import Bucket
from tests.support.builders import (
    build_inline_widgets,
    page_annotations,
    text_widget,
    with_inline_copies,
    with_inline_parent,
    with_large_unmatched_widget,
    with_long_value,
    with_parent_that_is_widget,
    with_rebuilt_groups,
    with_repeated_copy,
)
from tests.support.checks import count_calls, shared_inline


def test_share_inline_objects_repeated_entry():
    # /Fields lists the same widget many times, so its match isn't unique, and
    # each page widget becomes an object of its own
    writer = shared_inline(build_inline_widgets(50, "repeated"))

    annots = list(writer.pages[0]["/Annots"])
    fields = list(writer.root_object["/AcroForm"]["/Fields"])
    assert all(isinstance(annot, IndirectObject) for annot in annots)
    assert len({annot.idnum for annot in annots}) == 50
    assert fields == [fields[0]] * 50 + annots
    assert fields[0] not in annots


def test_share_inline_objects_shared_kids():
    # the inline parents are equal, so the first becomes an object of its own,
    # which the parents of the other widgets reuse
    writer = shared_inline(build_inline_widgets(50, "shared_kids"))

    annots = list(writer.pages[0]["/Annots"])
    (parent,) = writer.root_object["/AcroForm"]["/Fields"]
    assert all(annot.get_object().raw_get("/Parent") == parent for annot in annots)
    assert list(parent.get_object()["/Kids"])[50:] == annots


def test_share_inline_objects_copies():
    # each page widget reuses its copy, which takes the page widget's value
    writer = shared_inline(build_inline_widgets(50, "copies"))

    annots = list(writer.pages[0]["/Annots"])
    assert annots == list(writer.root_object["/AcroForm"]["/Fields"])
    assert all(annot.get_object()["/V"] == "new" for annot in annots)


@pytest.mark.parametrize(
    ("widget", "copies", "direct", "reused"),
    [
        (text_widget(NumberObject(5)), [text_widget(NumberObject(5))], [], 0),
        (text_widget(NumberObject(5)), [text_widget(NumberObject(6))], [], None),
        (
            text_widget(NumberObject(5), "new"),
            [text_widget(NumberObject(5), "old"), text_widget(NumberObject(5), "new")],
            [],
            1,
        ),
        (
            text_widget(ArrayObject([TextStringObject("a")])),
            [text_widget(ArrayObject([TextStringObject("a")]))],
            [],
            0,
        ),
        (
            text_widget("a", rect=(TextStringObject("nan"), 0, 10, 10)),
            [text_widget("a", rect=(TextStringObject("nan"), 0, 10, 10))],
            [],
            None,
        ),
        (text_widget("a"), [NumberObject(5), text_widget("a")], [text_widget("a")], 1),
        (
            text_widget("a", V=BooleanObject(True), MaxLen=NumberObject(5)),
            [
                text_widget("a", V=BooleanObject(True), MaxLen=FloatObject(5)),
                text_widget("a", "other"),
            ],
            [],
            0,
        ),
        (
            text_widget("a", "new"),
            [text_widget("a", "old"), text_widget("a", "new")],
            [],
            1,
        ),
        (
            text_widget("a", "new"),
            [text_widget("a", "new"), text_widget("a", "new")],
            [],
            None,
        ),
    ],
    ids=[
        # a /T that isn't a string matches an equal one only, and among those
        # the one equal to the widget
        "number_title",
        "other_number_title",
        "number_title_equal_copy",
        "array_title",
        # a /Rect with a value that isn't a number is equal to none
        "rect_not_a_number",
        # entries that can't be copies, such as a direct widget, are skipped
        "skipped_entries",
        # a boolean, and an integer and a float that are equal
        "number_values",
        # among copies with the same /T and /Rect, the one equal to the widget
        "one_equal_copy",
        "two_equal_copies",
    ],
)
def test_share_inline_widget_copy(widget, copies, direct, reused):
    writer = shared_inline(with_inline_copies(widget, copies, direct))

    (annot,) = page_annotations(writer.pages[0])
    fields = list(writer.root_object["/AcroForm"]["/Fields"])
    if reused is None:
        assert fields[:-1].count(annot) == 0
        assert fields[-1] == annot
    else:
        assert annot == fields[len(direct) + reused]


@pytest.mark.parametrize("name", ["p", NumberObject(5)], ids=["text", "number"])
def test_share_inline_parent_copy(name):
    # the inline parent reuses its copy, which lists the widget's copy in
    # /Kids, also when its /T isn't a string
    writer = shared_inline(with_inline_parent(name))

    (annot,) = page_annotations(writer.pages[0])
    assert (
        annot.get_object().raw_get("/Parent")
        == writer.root_object["/AcroForm"]["/Fields"][0]
    )


@pytest.mark.parametrize("shape", ["merged", "added"])
def test_share_inline_objects_parent_that_is_widget(shape):
    # once the parent named "x", which is also a widget annotation, is merged
    # or added, the last widget, which has its /T and /Rect, reuses it, as
    # comparing the widget with every entry of /Fields did
    writer = shared_inline(with_parent_that_is_widget(shape))

    _, second, last = page_annotations(writer.pages[0])
    assert last == second.get_object().raw_get("/Parent")


@pytest.mark.parametrize("shape", ["repeated", "shared_kids", "copies"])
def test_share_inline_objects_grows_linearly(monkeypatch, shape):
    # twice as many inline widgets take about twice as many lookups, rather
    # than four times as many, as comparing each widget with every entry of
    # its container did
    small = count_calls(
        monkeypatch, build_inline_widgets(100, shape), IndirectObject, "get_object"
    )
    large = count_calls(
        monkeypatch, build_inline_widgets(200, shape), IndirectObject, "get_object"
    )

    assert large <= 2.5 * small


def test_share_inline_objects_stops_at_limit(monkeypatch):
    # each inline parent named "p" is compared with the ones before it. Once
    # that reaches the limit, "last" becomes an object of its own, as when its
    # match isn't unique, and its copy stays as it was
    stream = build_inline_widgets(50, "same_name_parents")
    writer = shared_inline(stream)
    assert (
        writer.pages[0]["/Annots"][-1] == writer.root_object["/AcroForm"]["/Fields"][0]
    )

    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 100)
    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_PER_OBJECT", 1)
    writer = shared_inline(stream)

    annots = list(writer.pages[0]["/Annots"])
    fields = list(writer.root_object["/AcroForm"]["/Fields"])
    assert annots[-1] != fields[0]
    assert annots[-1] in fields
    assert fields[0].get_object()["/V"] == "old"
    assert annots[-1].get_object()["/V"] == "new"
    assert all(
        isinstance(annot.get_object().raw_get("/Parent"), IndirectObject)
        for annot in annots[:-1]
    )


@pytest.mark.parametrize(
    ("shape", "owner", "name"),
    [("long_arrays", NullObject, "__eq__"), ("long_rects", PdfObject, "get_object")],
    ids=["long_arrays", "long_rects"],
)
def test_share_inline_objects_counts_values_read(monkeypatch, shape, owner, name):
    # comparing two long arrays, or reading a long /Rect, counts each value
    # toward the limit, so the values read stay near the limit
    limits = vars(copy_finder)
    limit = limits["_MATCHING_WORK_FLOOR"] + 20 * limits["_MATCHING_WORK_PER_OBJECT"]

    assert count_calls(monkeypatch, build_inline_widgets(20, shape), owner, name) <= (
        2 * limit
    )


@pytest.mark.parametrize(
    ("shape", "owner", "name"),
    [("rect", PdfObject, "get_object"), ("array", ArrayObject, "__iter__")],
    ids=["rect", "array"],
)
def test_share_inline_objects_stops_reading_long_value(monkeypatch, shape, owner, name):
    # a /Rect, or an inline widget that is measured to be compared, is read
    # only until it passes what is left of the limit
    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 1000)

    assert count_calls(monkeypatch, with_long_value(shape, 20_000), owner, name) < 5000


def test_share_inline_objects_counts_long_string(monkeypatch):
    # two copies have the widget's /T and /Rect, so the copy is picked by its
    # content, and the characters of the long /V count toward the limit when
    # the keys are built: with a low limit the widget doesn't reuse its copy
    stream = with_long_value("string", 64_000)
    writer = shared_inline(stream)
    assert (
        writer.pages[0]["/Annots"][0] == writer.root_object["/AcroForm"]["/Fields"][0]
    )

    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 500)
    writer = shared_inline(stream)

    assert (
        writer.pages[0]["/Annots"][0] != writer.root_object["/AcroForm"]["/Fields"][0]
    )


def test_share_inline_objects_unique_copies_with_long_values(monkeypatch):
    # each page widget has one copy with its /T, /Rect, and /P, so it reuses
    # the copy without reading its long /V, also when the limit has no floor
    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 0)

    writer = shared_inline(build_inline_widgets(10, "long_copies"))

    annots = list(writer.pages[0]["/Annots"])
    assert annots == list(writer.root_object["/AcroForm"]["/Fields"])


def test_share_inline_objects_large_field(monkeypatch):
    # the entries of the field's /Kids pay for grouping them, so each page
    # widget reuses its copy, also when the limit has no floor
    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 0)

    writer = shared_inline(build_inline_widgets(50, "shared_field"))

    annots = list(writer.pages[0]["/Annots"])
    (parent,) = writer.root_object["/AcroForm"]["/Fields"]
    assert annots == list(parent.get_object()["/Kids"])


@pytest.mark.parametrize("shape", ["content", "title", "parent_title"])
def test_share_inline_objects_skips_measuring_without_candidate(monkeypatch, shape):
    # no entry can be equal to the first widget, or have its /T or its
    # parent's, so its long value isn't measured, and "b" still reuses its
    # copy with a low limit
    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 1000)

    writer = shared_inline(with_large_unmatched_widget(shape, 20_000))

    first, second = page_annotations(writer.pages[0])
    fields = list(writer.root_object["/AcroForm"]["/Fields"])
    assert second == fields[2]
    assert first not in fields[:3]


@pytest.mark.parametrize("shape", ["widget", "parent"])
def test_share_inline_objects_skips_repeated_copy(monkeypatch, shape):
    # /Fields lists the first object's copy twice, so it isn't reused, and its
    # long /V isn't read to find out: "b" still reuses its copy with a low
    # limit
    monkeypatch.setattr(copy_finder, "_MATCHING_WORK_FLOOR", 1000)

    writer = shared_inline(with_repeated_copy(shape, 128_000))

    first, second = page_annotations(writer.pages[0])
    fields = list(writer.root_object["/AcroForm"]["/Fields"])
    assert second == fields[2]
    if shape == "widget":
        assert first not in fields[:2]
    else:
        assert first.get_object().raw_get("/Parent") not in fields[:2]


def test_share_inline_objects_releases_rebuilt_groups(monkeypatch):
    # each inline parent changes "x", so the groups of /Fields are built again
    # before the next widget named "x", whose lookup also groups the two
    # widgets at its /Rect by content. Using an entry for a page widget then
    # updates only the groups in use: the two of each copy and other widget,
    # and the three of each of the two
    discards = count_calls(monkeypatch, with_rebuilt_groups(30), Bucket, "discard")

    assert discards <= 4 * 30 + 2 * 3
