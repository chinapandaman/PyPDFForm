# -*- coding: utf-8 -*-

import gc
import weakref
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from PyPDFForm import InvalidInputError, PdfWrapper, clear_caches, set_caching_enabled
from PyPDFForm.lib.cache import cache, cached
from PyPDFForm.lib.watermark import draw_image
from tests.support.builders import with_encryption
from tests.support.checks import describe_pdf


def test_shared_cache_budget(monkeypatch):
    # One key and its result fit, but not two, even across functions.
    clear_caches()
    monkeypatch.setattr("PyPDFForm.lib.cache._BYTE_LIMIT", 15000)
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
    clear_caches()


def test_cache_keeps_eight_most_recent_results():
    clear_caches()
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
    clear_caches()


def test_clear_during_cache_miss():
    @cached
    def build():
        clear_caches()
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
            set_caching_enabled(False)
        else:
            clear_caches()
        gc.collect()
        assert all(ref() is None for ref in refs)
        assert cache.size == 0
    finally:
        set_caching_enabled(True)


def test_caching_requires_boolean():
    with pytest.raises(InvalidInputError, match="enabled must be True or False") as exc:
        set_caching_enabled(1)  # type: ignore
    assert isinstance(exc.value, TypeError)


def test_cache_preserves_output(
    sample_template_with_image_field, sample_font_stream, image_samples
):
    # Include encryption and generated appearances. The encrypted bytes
    # vary on every write, so compare the decrypted PDF objects.
    source = with_encryption(sample_template_with_image_field)

    def fill():
        pdf = PdfWrapper(source, generate_appearance_streams=True)
        pdf.register_font("custom", sample_font_stream)
        pdf.widgets["test"].font = "custom"
        pdf.fill({"test": "filled", "image_1": Path(image_samples) / "small_icon.png"})
        output = pdf.read()
        reopened = PdfWrapper(output)
        assert reopened.data["test"] == "filled"
        assert "image_1" not in reopened.widgets
        return describe_pdf(output)

    clear_caches()
    expected = fill()
    assert fill() == expected
    assert cache.size > 0
    try:
        set_caching_enabled(False)
        assert fill() == expected
        assert not cache.entries
    finally:
        set_caching_enabled(True)


def test_cache_counts_decoded_image(monkeypatch, image_samples):
    clear_caches()
    stream = (Path(image_samples) / "small_icon.png").read_bytes()
    canvas = Mock()

    def draw():
        draw_image(canvas, stream=stream, x=0, y=0, width=48, height=48)
        return canvas.drawImage.call_args.args[0]

    reader = draw()
    assert draw() is reader
    # The encoded icon fits, but its decoded pixels alone exceed the limit.
    assert len(stream) < 6000 < len(reader.getRGBData()) <= cache.size
    clear_caches()
    monkeypatch.setattr("PyPDFForm.lib.cache._BYTE_LIMIT", 6000)
    assert draw() is not draw()
    assert cache.size == 0


def test_page_group_charges_source_once_and_skips_page_that_wont_fit(monkeypatch):
    clear_caches()
    monkeypatch.setattr("PyPDFForm.lib.cache._BYTE_LIMIT", 12000)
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
    clear_caches()


def test_clear_during_page_build():
    key = (object(), b"source", frozenset())

    def build():
        clear_caches()
        return b"second"

    cache.get_page(key, 0, lambda: b"first")
    assert cache.get_page(key, 1, build) == b"second"
    assert not cache.entries
    assert cache.size == 0
