# -*- coding: utf-8 -*-

import copy
import gc
import threading
import time
import weakref
from io import BytesIO

import pytest
from pikepdf import Dictionary, Name, Pdf

from PyPDFForm import PdfArray, PdfWrapper, UnsupportedFeatureError
from PyPDFForm.lib.utils import PageSplitter
from tests.support.builders import (
    build_cross_page_form,
    build_numbered_form,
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
            return f"{super().title} (copy)"

        @title.setter
        def title(self, value):
            PdfWrapper.title.__set__(self, value)

    page = CopyTitle(build_numbered_form(2), title="Numbered").pages[0]

    # the page gets the title that the subclass reads
    assert PdfWrapper.title.__get__(page, PdfWrapper) == "Numbered (copy)"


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
    with Pdf.open(BytesIO(build_cross_page_form())) as pdf:
        # page 1 resets a field on page 2
        pdf.pages[0].Annots[7].A = Dictionary(
            S=Name.ResetForm, Fields=[pdf.Root.AcroForm.Fields[2]]
        )
        stream = BytesIO()
        pdf.save(stream)

    pages = PdfWrapper(stream.getvalue()).pages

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
        PdfWrapper._get_page_stream_cache.cache_clear()  # type: ignore # noqa: SLF001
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
    builds = record_page_builds(monkeypatch)
    build = PageSplitter.get_page_stream

    def slow_build(self, index):
        time.sleep(0.05)
        return build(self, index)

    monkeypatch.setattr(PageSplitter, "get_page_stream", slow_build)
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
    builds = record_page_builds(monkeypatch)
    build = PageSplitter.get_page_stream

    def slow_build(self, index):
        time.sleep(0.05)
        return build(self, index)

    monkeypatch.setattr(PageSplitter, "get_page_stream", slow_build)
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
