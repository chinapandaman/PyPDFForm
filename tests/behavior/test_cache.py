import gc
import weakref
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from pikepdf import Pdf
from reportlab.pdfgen.canvas import Canvas

from PyPDFForm import CacheControl, PdfWrapper
from PyPDFForm._lib.backends.reportlab.drawing import draw_image
from PyPDFForm._lib.core.cache import cache, cached
from tests.support.builders import with_encryption
from tests.support.checks import describe_pdf, record_reads_and_writes


def test_shared_cache_budget(monkeypatch):
    # One key and its result fit, but not two, even across functions.
    CacheControl.clear()
    monkeypatch.setattr("PyPDFForm._lib.core.cache._BYTE_LIMIT", 15000)
    calls = []

    @cached
    def first(key):
        calls.append("first")
        return bytes(5000)

    @cached
    def second(key):
        calls.append("second")
        return {"data": bytes(5000)}

    key = (("font", bytes(5000)),)
    first(key)
    first(key)
    second(key)
    second(key)
    first(key)
    # Oversized entries don't evict entries that fit.
    second(bytes(20000))
    second(bytes(20000))
    first(key)
    assert calls == ["first", "second", "first", "second", "second"]
    assert 10000 <= cache.size <= 15000
    CacheControl.clear()


def test_cache_keeps_eight_most_recent_results():
    CacheControl.clear()
    calls = []

    @cached
    def record(index):
        calls.append(index)

    for index in range(8):
        record(index)
    record(0)
    record(8)
    record(0)
    record(1)
    assert calls == [*range(9), 1]
    CacheControl.clear()


def test_clear_during_cache_miss():
    @cached
    def build():
        CacheControl.clear()
        return b"outstanding"

    assert build() == b"outstanding"
    assert not cache.entries
    assert cache.size == 0


@pytest.mark.parametrize("disable", [False, True])
def test_cache_releases_keys_and_results(disable):
    @cached
    def build(key):
        return BytesIO(key.getvalue())

    key = BytesIO(b"data")
    result = build(key)
    refs = weakref.ref(key), weakref.ref(result)
    del key, result
    gc.collect()
    assert all(ref() is not None for ref in refs)
    try:
        if disable:
            CacheControl.disable()
        else:
            CacheControl.clear()
        gc.collect()
        assert all(ref() is None for ref in refs)
        assert cache.size == 0
    finally:
        CacheControl.enable()


def test_cache_control_preserves_setting_on_clear():
    assert CacheControl.is_enabled() is True
    CacheControl.clear()
    assert CacheControl.is_enabled() is True
    try:
        CacheControl.disable()
        assert CacheControl.is_enabled() is False
        CacheControl.clear()
        assert CacheControl.is_enabled() is False
    finally:
        CacheControl.enable()
    assert CacheControl.is_enabled() is True


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
def test_cache_preserves_output(
    sample_template_with_image_field, sample_font_stream, image_samples, draw_on_page
):
    # Include encryption and generated appearances. The encrypted bytes
    # vary on every write, so compare the decrypted PDF objects.
    source = with_encryption(sample_template_with_image_field)

    def fill():
        pdf = PdfWrapper(source, generate_appearance_streams=True)
        pdf.register_font("custom", sample_font_stream)
        pdf.widgets["test"].font = "custom"
        pdf.widgets["image_1"].draw_on_page = draw_on_page
        pdf.fill({"test": "filled", "image_1": Path(image_samples) / "small_icon.png"})
        output = pdf.read()
        reopened = PdfWrapper(output)
        assert reopened.data["test"] == "filled"
        # the image is shown in the field, or drawn in place of it
        assert ("image_1" in reopened.widgets) is not draw_on_page
        return describe_pdf(output)

    CacheControl.clear()
    expected = fill()
    assert fill() == expected
    assert cache.size > 0
    try:
        CacheControl.disable()
        assert fill() == expected
        assert not cache.entries
    finally:
        CacheControl.enable()


def test_cache_counts_decoded_image(monkeypatch, image_samples):
    CacheControl.clear()
    stream = (Path(image_samples) / "small_icon.png").read_bytes()
    canvas = Canvas(BytesIO())
    # draws the image and records the reader it was given
    canvas.drawImage = Mock(wraps=canvas.drawImage)

    def draw():
        draw_image(canvas, stream=stream, x=0, y=0, width=48, height=48)
        return canvas.drawImage.call_args.args[0]

    reader = draw()
    assert draw() is reader
    # The encoded icon fits, but its decoded pixels alone exceed the limit.
    assert len(stream) < 6000 < len(reader.getRGBData()) <= cache.size
    CacheControl.clear()
    monkeypatch.setattr("PyPDFForm._lib.core.cache._BYTE_LIMIT", 6000)
    assert draw() is not draw()
    assert cache.size == 0


def test_page_group_charges_source_once_and_skips_page_that_wont_fit(monkeypatch):
    CacheControl.clear()
    monkeypatch.setattr("PyPDFForm._lib.core.cache._BYTE_LIMIT", 12000)
    key = (object(), bytes(6000), frozenset())
    builds = []

    def build(index):
        builds.append(index)
        return bytes(2500)

    for index in (0, 1, 2, 0, 1, 2):
        assert cache.get_page(key, index, partial(build, index)) == bytes(2500)
    # One source and two pages fit. Only the third page is built twice.
    assert builds == [0, 1, 2, 2]
    assert 11000 <= cache.size <= 12000
    CacheControl.clear()


def test_clear_during_page_build():
    key = (object(), b"source", frozenset())

    def build():
        CacheControl.clear()
        return b"second"

    cache.get_page(key, 0, lambda: b"first")
    assert cache.get_page(key, 1, build) == b"second"
    assert not cache.entries
    assert cache.size == 0


@pytest.mark.parametrize(
    ("need", "generate"), [(False, False), (True, False), (True, True)]
)
def test_repeated_output_reuses_wrapper_bytes(
    monkeypatch, template_stream, need, generate
):
    form = PdfWrapper(
        template_stream, need_appearances=need, generate_appearance_streams=generate
    )
    counts = record_reads_and_writes(monkeypatch, vars(form)["_stream"])
    first = form.read()
    assert counts["writes"] > 0
    counts.clear()

    assert form.read() == first
    destination = BytesIO()
    form.write(destination)
    assert destination.getvalue() == first
    assert not counts

    CacheControl.clear()
    assert form.read() == first
    assert counts["writes"] > 0
    try:
        CacheControl.disable()
        for _ in range(2):
            counts.clear()
            assert form.read() == first
            assert counts["writes"] > 0
    finally:
        CacheControl.enable()


@pytest.mark.parametrize("write", [False, True])
def test_bulk_outputs_keep_template_cached(monkeypatch, template_stream, write):
    CacheControl.clear()
    PdfWrapper(template_stream)
    entries = list(cache.entries)
    charge = cache.size
    # The template fits, but a synchronized output would evict it.
    monkeypatch.setattr(
        "PyPDFForm._lib.core.cache._BYTE_LIMIT", charge + len(template_stream)
    )
    for row in range(5):
        form = PdfWrapper(template_stream).fill({"test": str(row)})
        output = form.read()
        if write:
            destination = BytesIO()
            form.write(destination)
            assert destination.getvalue() == output
        assert list(cache.entries) == entries
        assert cache.size == charge


def test_staged_output_belongs_to_one_wrapper(monkeypatch, template_stream):
    form = PdfWrapper(template_stream)
    form.widgets["test"].font_size = 17
    counts = record_reads_and_writes(monkeypatch, template_stream)
    first = form.read()
    counts.clear()
    assert form.read() == first
    assert not counts
    other = PdfWrapper(vars(form)["_stream"])
    counts.clear()
    other.read()
    assert counts["writes"] > 0


def test_clear_during_write_prevents_output_reuse(monkeypatch, template_stream):
    form = PdfWrapper(template_stream)
    counts = record_reads_and_writes(monkeypatch, template_stream)
    destination = BytesIO()
    monkeypatch.setattr(destination, "write", lambda _: CacheControl.clear())
    form.write(destination)
    counts.clear()
    form.read()
    assert counts["writes"] > 0


def test_wrapper_releases_output(template_stream):
    form = PdfWrapper(template_stream)
    form.read()
    output = weakref.ref(vars(form)["_last_output"])
    form.fill({"test": "changed"})
    gc.collect()
    assert output() is None
    form.read()
    output = weakref.ref(vars(form)["_last_output"])
    del form
    gc.collect()
    assert output() is None


def test_repeated_output_tracks_edits_and_settings(template_stream):
    form = PdfWrapper(template_stream)
    saved = form.pages
    original = form.read()
    form.widgets["test"].font_size = 17
    styled = form.read()
    assert PdfWrapper(styled).widgets["test"].font_size == 17
    assert form.read() == styled
    form.fill({"test": "changed"})
    filled = form.read()
    assert PdfWrapper(filled).data["test"] == "changed"
    form.need_appearances = True
    with Pdf.open(BytesIO(form.read())) as output:
        assert output.Root.AcroForm.NeedAppearances
    form.need_appearances = False
    assert form.read() == filled
    form.change_version("2.0")
    assert form.read().startswith(b"%PDF-2.0")
    assert PdfWrapper(saved[0].read()).data["test"] == PdfWrapper(original).data["test"]


def test_repeated_output_encrypts_each_write(template_stream):
    form = PdfWrapper(with_encryption(template_stream)).fill({"test": "changed"})
    first = form.read()
    second = form.read()
    assert first != second
    with Pdf.open(BytesIO(second), password="owner") as output:
        assert output.is_encrypted
        assert output.owner_password_matched
        assert not output.allow.extract
    assert describe_pdf(first) == describe_pdf(second)
    assert PdfWrapper(second).data["test"] == "changed"
