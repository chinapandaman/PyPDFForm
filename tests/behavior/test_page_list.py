# -*- coding: utf-8 -*-

import copy
import gc
import operator
import threading
import weakref
from io import BytesIO

import pytest
from pikepdf import Pdf

from PyPDFForm import (
    PdfArray,
    PdfWrapper,
    UnsupportedFeatureError,
    clear_caches,
    set_caching_enabled,
)
from PyPDFForm.lib.utils import PageSplitter
from tests.support.builders import (
    build_cross_page_form,
    build_cross_page_reset_form,
    build_numbered_form,
    with_indirect_title,
    with_unreadable_catalog_version,
)
from tests.support.checks import (
    get_retained_content,
    record_page_builds,
    record_reads_and_writes,
)


@pytest.mark.parametrize("page_count", [10, 100])
def test_one_page_reads_pdf_once_and_writes_one_page(monkeypatch, page_count):
    stream = build_numbered_form(page_count)
    pdf = PdfWrapper(stream)
    counts = record_reads_and_writes(monkeypatch, stream)

    page = pdf.pages[0]

    assert counts == {"reads": 1, "writes": 1}
    output = page.read()
    with Pdf.open(BytesIO(output)) as reopened:
        assert len(reopened.pages) == 1
    markers = [f"PAGE_{number}_TEXT" for number in range(1, page_count + 1)]
    assert get_retained_content(output, markers) == {"PAGE_1_TEXT"}
    assert page.widgets.keys() == {"field_1"}


def test_splitter_leaves_unrelated_widgets_unread():
    splitter = PageSplitter(build_numbered_form(2))
    unrelated = splitter.reader.pages[1]["/Annots"][0]
    output = splitter.get_page_stream(0)
    assert (
        unrelated.generation,
        unrelated.idnum,
    ) not in splitter.reader.resolved_objects
    assert PdfWrapper(output).data == {"field_1": "value 1"}


def test_pages_build_only_the_pages_taken(monkeypatch):
    builds = record_page_builds(monkeypatch)
    pages = PdfWrapper(build_numbered_form(5)).pages

    assert len(pages) == 5
    assert builds == []

    third = pages[2]
    assert pages[2] is third
    assert pages[-1].widgets.keys() == {"field_5"}
    assert builds == [2, 4]

    merged = pages[0:2]
    assert merged.widgets.keys() == {"field_1", "field_2"}
    assert builds == [2, 4, 0, 1]

    assert third in pages
    assert next(iter(pages)) is pages[0]
    assert builds == [2, 4, 0, 1]


def test_pages_read_title_from_same_read(monkeypatch):
    stream = build_numbered_form(2, title="Numbered")
    pdf = PdfWrapper(stream)
    counts = record_reads_and_writes(monkeypatch, stream)

    page = pdf.pages[0]

    assert counts["reads"] == 1
    assert page.title == "Numbered"


def test_pages_read_title_of_subclass():
    class CopyTitle(PdfWrapper):
        @property
        def title(self):
            return f"{super().title} ({self.widgets['field_2'].value})"

        @title.setter
        def title(self, value):
            PdfWrapper.title.__set__(self, value)

    form = CopyTitle(build_numbered_form(2), title="Numbered")
    # The title needs an unchanged field alongside the one with queued edits.
    form.widgets["field_1"].tooltip = "tip"
    page = form.pages[0]
    assert page.widgets["field_1"].tooltip == "tip"

    # the page gets the title that the subclass reads
    assert PdfWrapper.title.__get__(page, PdfWrapper) == "Numbered (value 2)"


def test_pages_read_each_index_once():
    class Shifting:
        # 0 the first time it is read, then 1
        def __init__(self):
            super().__init__()
            self.reads = 0

        def __index__(self):
            self.reads += 1
            return self.reads - 1

    pages = PdfWrapper(build_numbered_form(3)).pages

    # like a list, which reads it once: [0, 1][Shifting()] is 0
    assert pages[Shifting()].widgets.keys() == {"field_1"}  # type: ignore
    assert pages[Shifting() : 1].widgets.keys() == {"field_1"}  # type: ignore


def test_pages_loop_reaches_items_added_while_looping():
    pages = PdfWrapper(build_numbered_form(3)).pages
    items = [0, 1, 2]
    expected_iterator = iter(items)
    iterator = iter(pages)

    next(expected_iterator)
    next(iterator)
    items.append(3)
    pages.append(None)

    # like a list's iterator, it yields what was added
    rest = list(iterator)
    assert len(rest) == len(list(expected_iterator))
    assert rest[-1] is None


def test_pages_build_in_order_of_use(monkeypatch):
    builds = record_page_builds(monkeypatch)
    pages = PdfWrapper(build_numbered_form(4)).pages

    backwards = list(reversed(pages))

    assert builds == [3, 2, 1, 0]
    assert [page.widgets.keys() for page in backwards] == [
        {f"field_{number}"} for number in (4, 3, 2, 1)
    ]
    assert list(pages) == backwards[::-1]
    assert list(reversed(pages)) == backwards


@pytest.mark.parametrize("backwards", [False, True])
def test_pages_stop_looping_like_list_when_shortened(backwards):
    pages = PdfWrapper(build_numbered_form(4)).pages
    items = list(range(4))

    def loop(sequence):
        seen = []
        for item in reversed(sequence) if backwards else sequence:
            seen.append(item)
            del sequence[:2]
        return seen

    seen = loop(pages)

    # a page is reached only if the list still has its position
    assert len(seen) == len(loop(items))
    assert all(isinstance(page, PdfWrapper) for page in seen)


def test_pages_raise_only_for_page_taken():
    pages = PdfWrapper(build_cross_page_reset_form()).pages

    assert len(pages) == 3
    assert pages[1].read()
    assert pages[1:3].read()
    for take in (lambda: pages[0], lambda: pages[0:2], lambda: list(pages)):
        with pytest.raises(UnsupportedFeatureError, match="^Cannot copy page 1:"):
            take()


def test_pages_keep_wrapper_as_it_was():
    pdf = PdfWrapper(build_numbered_form(2), title="Before")
    pages = pdf.pages

    pdf.fill({"field_1": "changed", "field_2": "changed"})
    pdf.title = "After"
    pdf.use_full_widget_name = True

    for number, page in enumerate(pages, 1):
        assert page.title == "Before"
        assert page.widgets[f"field_{number}"].value == f"value {number}"
    assert pdf.pages[1].title == "After"
    assert pdf.pages[1].widgets["field_2"].value == "changed"


def test_pages_page_doesnt_depend_on_pages_built_before():
    # page 1 keeps only its part of fields shared with pages 2 and 3, so a
    # change to what was read would show in the pages built after it
    stream = build_cross_page_form()
    pages = PdfWrapper(stream).pages
    together = [page.read() for page in pages]

    alone = []
    for index in range(len(together)):
        clear_caches()
        alone.append(PdfWrapper(stream).pages[index].read())

    assert together == alone


def test_pages_work_as_list():
    pdf = PdfWrapper(build_numbered_form(3))
    pages = pdf.pages
    built = list(pdf.pages)

    assert type(pages) is PdfArray
    assert isinstance(pages, list)
    assert [page.widgets.keys() for page in pages + []] == [
        page.widgets.keys() for page in built
    ]
    assert len([*pdf.pages, *pdf.pages]) == 6
    assert len([None] + pdf.pages) == 4
    assert len(pdf.pages * 2) == 6
    assert pages == list(pages)
    assert pages.index(pages[1]) == 1
    assert pages.count(pages[2]) == 1
    assert repr(pages) == repr(list(pages))

    copied = copy.copy(pdf.pages)
    assert type(copied) is PdfArray
    assert all(isinstance(page, PdfWrapper) for page in copied)

    other = pdf.pages
    other.append(None)
    assert all(isinstance(page, PdfWrapper) for page in list(other)[:3])
    assert other[-1] is None


def test_pages_raise_list_errors():
    pages = PdfWrapper(build_numbered_form(2)).pages

    with pytest.raises(IndexError, match="^list index out of range$"):
        pages[2]  # noqa: B018 # pylint: disable=W0104
    with pytest.raises(IndexError, match="^list index out of range$"):
        pages[-3]  # noqa: B018 # pylint: disable=W0104
    with pytest.raises(TypeError, match="^list indices must be integers or slices"):
        pages["0"]  # type: ignore # noqa: B018 # pylint: disable=W0104
    assert pages[True].widgets.keys() == {"field_2"}
    assert pages[2:] is None


def test_pages_free_pdf_once_built(monkeypatch):
    splitters = []
    init = PageSplitter.__init__

    def record(self, *args, **kwargs):
        splitters.append(weakref.ref(self))
        init(self, *args, **kwargs)

    monkeypatch.setattr(PageSplitter, "__init__", record)
    pages = PdfWrapper(build_numbered_form(2)).pages

    pages[0]  # noqa: B018 # pylint: disable=W0104
    gc.collect()
    assert splitters[0]() is not None

    pages[1]  # noqa: B018 # pylint: disable=W0104
    gc.collect()
    assert splitters[0]() is None


def test_pages_threads_build_page_once(monkeypatch):
    builds = record_page_builds(monkeypatch, delay=0.05)
    pages = PdfWrapper(build_numbered_form(2)).pages
    taken = []
    threads = [
        threading.Thread(target=lambda: taken.append(pages[0])) for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(taken) == 4
    assert all(page is taken[0] for page in taken)
    assert builds == [0]


def test_pages_with_unreadable_catalog_version():
    # the version comes from the header, as when the catalog has none
    page = PdfWrapper(with_unreadable_catalog_version()).pages[0]

    assert page.version == "1.3"
    with Pdf.open(BytesIO(page.read())) as pdf:
        assert len(pdf.pages) == 1


def test_pages_lists_of_same_pdf_build_page_once(monkeypatch):
    builds = record_page_builds(monkeypatch, delay=0.05)
    stream = build_numbered_form(2)
    lists = [PdfWrapper(stream).pages for _ in range(4)]
    start = threading.Barrier(len(lists))
    taken = []

    def take(pages):
        start.wait()
        taken.append(pages[0].read())

    threads = [threading.Thread(target=take, args=(pages,)) for pages in lists]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert builds == [0]
    assert len(taken) == 4
    assert all(each == taken[0] for each in taken)


def test_pages_read_title_stored_as_object():
    pdf = PdfWrapper(with_indirect_title(build_numbered_form(2, title="Numbered")))

    assert pdf.title == "Numbered"
    assert pdf.pages[0].title == "Numbered"


def test_pages_build_themselves_when_list_is_read_directly(monkeypatch):
    builds = record_page_builds(monkeypatch)
    pages = PdfWrapper(build_numbered_form(3)).pages

    # the list's own code copies its items without taking them
    copied = operator.concat([], pages)
    also_copied = list.copy(pages)
    unbuilt = repr(copied[1])
    assert builds == []
    assert all(isinstance(page, PdfWrapper) for page in copied)

    # using a page builds it, and it becomes a PdfWrapper
    assert copied[1].widgets.keys() == {"field_2"}
    assert builds == [1]
    assert type(copied[1]) is PdfWrapper
    assert repr(copied[1]) == unbuilt
    assert also_copied[1] is copied[1] is pages[1]
    assert builds == [1]


def test_pages_raise_when_page_read_directly_is_used():
    page = operator.concat([], PdfWrapper(build_cross_page_reset_form()).pages)[0]

    # using it again raises again
    for _ in range(2):
        with pytest.raises(UnsupportedFeatureError, match="^Cannot copy page 1:"):
            page.read()


def test_pages_change_and_copy_page_read_directly():
    stream = build_numbered_form(3)
    first, second, third = operator.concat([], PdfWrapper(stream).pages)

    # each is built first, so it changes or copies like a built page
    first.need_appearances = True
    del second.use_full_widget_name
    copied = copy.deepcopy(third)

    assert first.need_appearances is True
    assert first.widgets.keys() == {"field_1"}
    assert getattr(second, "use_full_widget_name", None) is None
    assert copied.widgets.keys() == {"field_3"}


def test_pages_missing_attribute():
    with pytest.raises(
        AttributeError, match="^'PdfWrapper' object has no attribute 'missing'$"
    ):
        PdfWrapper().missing  # type: ignore # noqa: B018 # pylint: disable=E1101,W0104
    assert getattr(PdfWrapper(build_numbered_form(1)).pages[0], "missing", 1) == 1


def test_pages_slice_uses_length_after_reading_bounds():
    class Shrinking:
        # removes the last item when it is read, then reads as 0
        def __init__(self, items):
            super().__init__()
            self.items = items

        def __index__(self):
            self.items.pop()
            return 0

    items = [0, 1, 2]
    pages = PdfWrapper(build_numbered_form(3)).pages

    # like a list, which reads the bounds before the length
    assert items[Shrinking(items) : 3] == [0, 1]
    merged = pages[Shrinking(pages) : 3]  # type: ignore
    assert merged.widgets.keys() == {"field_1", "field_2"}


def test_pages_read_while_built_waits_for_whole_page(monkeypatch):
    pages = PdfWrapper(build_numbered_form(2)).pages
    page = list.copy(pages)[0]
    started = threading.Event()
    release = threading.Event()
    init_helper = PdfWrapper._init_helper  # type: ignore # noqa: SLF001

    def paused(self, *args, **kwargs):
        started.set()
        release.wait(5)
        return init_helper(self, *args, **kwargs)

    monkeypatch.setattr(PdfWrapper, "_init_helper", paused)
    builder = threading.Thread(target=lambda: pages[0])
    builder.start()
    assert started.wait(5)
    seen = []
    reader = threading.Thread(target=lambda: seen.append(dict(page.widgets)))
    reader.start()

    # the reader waits while the page is built, rather than reading part of it
    reader.join(0.2)
    assert reader.is_alive()
    release.set()
    builder.join()
    reader.join()
    assert list(seen[0]) == ["field_1"]


def test_pages_of_subclasses(monkeypatch):
    class OwnLookup(PdfWrapper):
        def __getattr__(self, name):
            if name == "extra":
                return "ready"
            raise AttributeError(name)

    class Slotted(PdfWrapper):
        __slots__ = ("extra",)

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.extra = "ready"

    class SlottedMixin:
        __slots__ = ("extra",)

        def __init__(self):
            super().__init__()
            self.extra = "ready"

    class Mixed(PdfWrapper, SlottedMixin):
        pass

    class Created(PdfWrapper):
        def __new__(cls, template, **kwargs):
            result = super().__new__(cls)
            result.extra = "ready"
            return result

    class ClassDefault(PdfWrapper):
        need_appearances = True

    cases = [
        (OwnLookup, {}, lambda page: page.extra == "ready"),
        (Slotted, {}, lambda page: page.extra == "ready"),
        (Mixed, {}, lambda page: page.extra == "ready"),
        (Created, {}, lambda page: page.extra == "ready"),
        (
            ClassDefault,
            {"need_appearances": False},
            lambda page: page.need_appearances is False,
        ),
    ]
    for page_class, kwargs, check in cases:
        builds = record_page_builds(monkeypatch)
        pages = page_class(build_numbered_form(2), **kwargs).pages

        # a subclass can read attributes in its own ways, so its pages are
        # built now, and each keeps what the subclass reads
        assert builds == [0, 1], page_class
        assert check(list.copy(pages)[1]), page_class


def test_missing_attribute_keeps_subclass_property():
    class Switched(PdfWrapper):
        @property
        def label(self):
            if not vars(self).get("label_on"):
                msg = "label is off"
                raise AttributeError(msg)
            return vars(self)["label"]

        @label.setter
        def label(self, value):
            vars(self)["label"] = value

    pdf = Switched(build_numbered_form(1))
    pdf.label = "stored"

    # the property raises its own error, so the stored value isn't read past it
    with pytest.raises(AttributeError, match="^label is off$"):
        pdf.label  # noqa: B018 # pylint: disable=W0104
    assert getattr(pdf, "label", None) is None
    vars(pdf)["label_on"] = True
    assert pdf.label == "stored"


def test_missing_attribute_keeps_subclass_lookup():
    class Hidden(PdfWrapper):
        def __getattribute__(self, name):
            if name == "secret":
                raise AttributeError(name)
            return super().__getattribute__(name)

    pdf = Hidden(build_numbered_form(1))
    pdf.secret = 1  # type: ignore # pylint: disable=W0201

    assert getattr(pdf, "secret", None) is None


def test_missing_attribute_of_page_keeps_property(monkeypatch):
    def get_label(self):
        if not vars(self).get("label_on"):
            msg = "label is off"
            raise AttributeError(msg)
        return vars(self)["label"]

    def set_label(self, value):
        vars(self)["label"] = value

    monkeypatch.setattr(
        PdfWrapper, "label", property(get_label, set_label), raising=False
    )
    page = list.copy(PdfWrapper(build_numbered_form(1)).pages)[0]
    page.label = "stored"  # type: ignore

    # the property raises its own error, so the stored value isn't read past it
    with pytest.raises(AttributeError, match="^label is off$"):
        page.label  # type: ignore # noqa: B018 # pylint: disable=W0104
    assert getattr(page, "label", None) is None
    vars(page)["label_on"] = True
    assert page.label == "stored"  # type: ignore


def test_pending_pages_respect_cache_controls(monkeypatch):
    builds = record_page_builds(monkeypatch)
    source = build_numbered_form(2)
    lists = [PdfWrapper(source).pages for _ in range(4)]
    page = lists[0][0]
    clear_caches()
    assert lists[1][0].data == page.data
    try:
        set_caching_enabled(False)
        for pages in lists[2:]:
            assert pages[0].data == page.data
            assert pages[0] is pages[0]
        assert builds == [0] * 4
    finally:
        set_caching_enabled(True)
    assert PdfWrapper(source).pages[0].data == page.data
    assert PdfWrapper(source).pages[0].data == page.data
    assert builds == [0] * 5


def test_repeated_split_reuses_all_nine_pages(monkeypatch):
    builds = record_page_builds(monkeypatch)
    source = build_numbered_form(9)
    first = [page.read() for page in PdfWrapper(source).pages]
    assert builds == list(range(9))

    builds.clear()
    assert [page.read() for page in PdfWrapper(source).pages] == first
    assert builds == []


def test_failed_eager_pages_keeps_queued_edits():
    class Form(PdfWrapper):
        pass

    form = Form(build_cross_page_reset_form())
    widget = form.widgets["shared"]
    widget.tooltip = "tip"
    before = vars(form)["_stream"]
    state = widget.save_state()

    with pytest.raises(UnsupportedFeatureError, match="^Cannot copy page 1:"):
        _ = form.pages

    assert vars(form)["_stream"] is before
    assert form.widgets["shared"] is widget
    assert widget.save_state() == state
    assert PdfWrapper(form.read()).widgets["shared"].tooltip == "tip"


def test_lazy_pages_commit_before_page_is_taken():
    form = PdfWrapper(build_cross_page_reset_form())
    widget = form.widgets["shared"]
    widget.tooltip = "tip"
    pages = form.pages
    assert not widget.hooks_to_trigger
    before = vars(form)["_stream"]
    assert PdfWrapper(before).widgets["shared"].tooltip == "tip"

    with pytest.raises(UnsupportedFeatureError, match="^Cannot copy page 1:"):
        _ = pages[0]

    assert vars(form)["_stream"] is before
    assert form.widgets["shared"] is widget
    assert not widget.hooks_to_trigger
