# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Dictionary, Name, Pdf
from pypdf.generic import NameObject

from PyPDFForm import Annotations, Fields, PdfArray, PdfWrapper
from PyPDFForm.lib.utils import get_catalog_version
from tests.support.builders import (
    blank_pdf,
    pdf_with_catalog_version,
    save,
    text_fields,
    with_catalog_reference,
    with_extensions,
    with_null_acroform,
    with_transparent_centered_field,
)
from tests.support.checks import get_extensions


@pytest.mark.parametrize(
    "versions", [("1.4", "2.0"), ("2.0", "1.4")], ids=["newest-last", "newest-first"]
)
def test_merge_takes_newest_version(versions):
    # the merged PDF has every input's content, so it needs every input's version
    merged = PdfArray([PdfWrapper(blank_pdf(each)) for each in versions]).merge().pdf

    assert merged.version == "2.0"
    assert merged.read().startswith(b"%PDF-2.0")


def test_merge_takes_version_raised_for_added_feature():
    # the comb field raises the first input from 1.1 to 1.5, in its own read()
    # and in the merged PDF
    raised = PdfWrapper(blank_pdf("1.1")).bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
    )
    merged = PdfArray([raised, PdfWrapper(blank_pdf("1.4"))]).merge().pdf

    assert merged.read().startswith(b"%PDF-1.5")


def test_merge_keeps_newest_catalog_version():
    # a catalog /Version overrides an older header, so the merged PDF keeps
    # the newest one in its catalog
    merged = (
        PdfArray(
            [
                PdfWrapper(pdf_with_catalog_version("1.1", NameObject("/1.6"))),
                PdfWrapper(pdf_with_catalog_version("1.4", NameObject("/1.5"))),
            ]
        )
        .merge()
        .pdf
    )

    output = merged.read()
    assert output.startswith(b"%PDF-1.4")
    assert get_catalog_version(output) == "1.6"
    # a page has no catalog, so the override moves to its header
    assert merged.pages[0].read().startswith(b"%PDF-1.6")


def test_merge_keeps_version_that_understates_content(pdf_samples):
    # the first input declares 1.0 but has an AcroForm and constant opacity
    # (1.4); its own read() keeps 1.0, and so does the merged PDF
    merged = (
        PdfArray(
            [
                PdfWrapper(os.path.join(pdf_samples, "versions", "1.0.pdf")),
                PdfWrapper(blank_pdf("1.0")),
            ]
        )
        .merge()
        .pdf
    )

    assert merged.read().startswith(b"%PDF-1.0")


@pytest.mark.parametrize(
    ("lowered", "expected"),
    [
        ([True, False], "1.5"),
        ([False, True], "1.5"),
        ([True, True], "1.4"),
    ],
    ids=["lowered-first", "lowered-second", "both-lowered"],
)
def test_merge_keeps_raise_beside_lowered_version(lowered, expected):
    # each input has a comb field (1.5); change_version keeps 1.4 for it, but
    # an input without that change still writes 1.5, and so does the merge
    inputs = []
    for i, lower in enumerate(lowered):
        obj = PdfWrapper(blank_pdf("1.4")).bulk_create_fields(
            [Fields.TextField(f"name{i}", 1, 50, 50, max_length=4, comb=True)]
        )
        inputs.append(obj.change_version("1.4") if lower else obj)

    merged = PdfArray(inputs).merge().pdf
    assert merged.read().startswith(f"%PDF-{expected}".encode())


def test_merge_keeps_raise_from_read_beside_lowered_version():
    # need_appearances makes read() add an AcroForm (1.2) to the first input;
    # the squiggly annotation (1.4) of the lowered second input doesn't hide it
    first = PdfWrapper(blank_pdf("1.1"), need_appearances=True)
    second = PdfWrapper(blank_pdf("1.1")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.1")
    assert first.read().startswith(b"%PDF-1.2")
    assert second.read().startswith(b"%PDF-1.1")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/NeedAppearances" in merged
    assert merged.startswith(b"%PDF-1.2")


@pytest.mark.parametrize("lowered", [False, True], ids=["usual", "lowered-first"])
def test_merge_skips_settings_it_does_not_use(lowered):
    # the merged PDF uses the first input's settings, so the second input's
    # need_appearances adds no AcroForm (1.2) and doesn't raise the version
    first = PdfWrapper(blank_pdf("1.1"))
    if lowered:
        first.annotate([Annotations.SquigglyAnnotation(1, 10, 10)])
        first.change_version("1.1")
    second = PdfWrapper(blank_pdf("1.1"), need_appearances=True)
    assert second.version == "1.2"

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/AcroForm" not in merged
    assert merged.startswith(b"%PDF-1.1")


@pytest.mark.parametrize("first_sets_it", [False, True], ids=["second", "first"])
def test_merge_with_null_acroform_beside_lowered_version(first_sets_it):
    # the lowered first input makes the merge check each input; the second
    # input's /AcroForm is null, which counts as none
    first = PdfWrapper(blank_pdf("1.1"), need_appearances=first_sets_it)
    first.annotate([Annotations.SquigglyAnnotation(1, 10, 10)])
    first.change_version("1.1")
    second = PdfWrapper(
        with_null_acroform(blank_pdf("1.1")), need_appearances=not first_sets_it
    )

    merged = PdfArray([first, second]).merge().pdf.read()
    # the merged PDF uses the first input's settings
    assert (b"/NeedAppearances" in merged) == first_sets_it


def test_merge_keeps_font_metrics_with_their_input(sample_font_stream):
    # the lowered first input's registered font gets metrics only in its own
    # PDF; the blank second input has no form to add them to
    first = PdfWrapper(blank_pdf("1.1")).register_font("new_font", sample_font_stream)
    first.need_appearances = True
    first.change_version("1.1")

    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf
    assert merged.read().startswith(b"%PDF-1.1")


def test_merge_keeps_version_set_for_first_input_settings():
    # the first input set 1.1 although need_appearances adds a form (1.2)
    first = PdfWrapper(blank_pdf("1.1"), need_appearances=True).change_version("1.1")

    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf.read()
    assert b"/NeedAppearances" in merged
    assert merged.startswith(b"%PDF-1.1")


def test_merge_skips_open_action_it_drops():
    # the merged PDF has no open action (JavaScript, 1.3), so the first
    # input's doesn't raise the version beside a lowered second input
    first = PdfWrapper(blank_pdf("1.1"))
    first.on_open_javascript = "app.alert(1);"
    second = PdfWrapper(blank_pdf("1.1")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.1")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/JavaScript" not in merged
    assert merged.startswith(b"%PDF-1.1")


@pytest.mark.parametrize("on_page", [False, True], ids=["annotation", "page"])
def test_merge_remaps_catalog_reference(on_page):
    # The old catalog's opening script (1.3) no longer contributes to the
    # version, even beside an input with a deliberately lowered version.
    first = PdfWrapper(with_catalog_reference(blank_pdf("1.1"), on_page))
    first.on_open_javascript = "app.alert(1);"
    second = PdfWrapper(blank_pdf("1.1")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.1")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/JavaScript" not in merged
    assert merged.startswith(b"%PDF-1.1")
    with Pdf.open(BytesIO(merged)) as pdf:
        page = pdf.pages[0].obj
        owner = page if on_page else page.Annots[0]
        assert owner.Custom.objgen == pdf.Root.objgen


def test_merge_keeps_lowered_version_of_catalog_only_field():
    with Pdf.open(BytesIO(blank_pdf("1.1"))) as pdf:
        calculation = Dictionary(S=Name.JavaScript, JS="event.value = 1")
        field = pdf.make_indirect(
            Dictionary(FT=Name.Tx, T="total", AA=Dictionary(C=calculation))
        )
        pdf.Root.AcroForm = Dictionary(Fields=[field], CO=[field])
        first = PdfWrapper(save(pdf)).change_version("1.1")

    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf
    output = merged.read()
    assert b"/JavaScript" in output
    assert output.startswith(b"%PDF-1.1")


def test_merge_skips_appearance_that_read_removes():
    # generated appearances remove the filled centered field's transparent
    # one (1.4), so it doesn't count beside a lowered second input
    first = PdfWrapper(
        with_transparent_centered_field(text_fields(["a"]), "a"),
        generate_appearance_streams=True,
    ).fill({"a": "centered"})
    first.change_version("1.2")
    second = PdfWrapper(blank_pdf("1.2"))
    second.on_open_javascript = "app.alert(1);"
    second.change_version("1.2")
    assert first.read().startswith(b"%PDF-1.2")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/ca 0.5" not in merged
    assert merged.startswith(b"%PDF-1.2")


def test_merge_counts_first_input_title():
    # the merged PDF keeps the first input's title (1.1), even beside a
    # lowered second input
    first = PdfWrapper(blank_pdf("1.0"), title="Quarterly report")
    second = PdfWrapper(blank_pdf("1.0")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.0")

    merged = PdfArray([first, second]).merge().pdf
    assert merged.title == "Quarterly report"
    assert merged.read().startswith(b"%PDF-1.1")


def test_merged_baseline_skips_content_it_drops():
    # the first input's open action (1.3) set its baseline, but the merged
    # PDF drops it, so a field added later (1.2) still raises the version
    first = PdfWrapper(blank_pdf("1.1"))
    first.on_open_javascript = "app.alert(1);"
    first.change_version("1.1")
    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf
    assert merged.read().startswith(b"%PDF-1.1")

    merged.bulk_create_fields([Fields.TextField("name", 1, 50, 50)])
    assert merged.read().startswith(b"%PDF-1.2")


def test_merged_version_raised_for_added_feature():
    merged = (
        PdfArray([PdfWrapper(blank_pdf("1.1")), PdfWrapper(blank_pdf("1.1"))])
        .merge()
        .pdf
    )
    assert merged.read().startswith(b"%PDF-1.1")

    merged.bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
    )
    assert merged.read().startswith(b"%PDF-1.5")


ADOBE_3 = {"/BaseVersion": "/1.7", "/ExtensionLevel": 3}
ADOBE_8 = {"/BaseVersion": "/1.7", "/ExtensionLevel": 8}
ADOBE_9 = {"/BaseVersion": "/1.7", "/ExtensionLevel": 9}
ADOBE_2_0 = {"/BaseVersion": "/2.0", "/ExtensionLevel": 1}
ISO_32003 = {"/BaseVersion": "/2.0", "/ExtensionLevel": 32003}
ISO_24064 = {"/BaseVersion": "/2.0", "/ExtensionLevel": 24064}


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ({"/ADBE": ADOBE_3}, {"/ADBE": ADOBE_8}, {"/ADBE": ADOBE_8}),
        ({"/ADBE": ADOBE_8}, {"/ADBE": ADOBE_3}, {"/ADBE": ADOBE_8}),
        # an extension for PDF 2.0 is separate from older ones
        ({"/ADBE": ADOBE_2_0}, {"/ADBE": ADOBE_8}, {"/ADBE": [ADOBE_2_0, ADOBE_8]}),
        (
            {"/ADBE": {**ADOBE_8, "/Marker": "/first"}},
            {"/ADBE": {**ADOBE_8, "/Marker": "/second"}},
            {"/ADBE": {**ADOBE_8, "/Marker": "/first"}},
        ),
        # in PDF 2.0, an array lists separate extensions, which are all kept
        (
            {"/ISO_": [ISO_32003]},
            {"/ISO_": [ISO_24064]},
            {"/ISO_": [ISO_32003, ISO_24064]},
        ),
        (
            {"/ISO_": [ISO_24064]},
            {"/ISO_": [ISO_32003]},
            {"/ISO_": [ISO_24064, ISO_32003]},
        ),
        ({"/ISO_": ISO_32003}, {"/ISO_": ISO_24064}, {"/ISO_": [ISO_32003, ISO_24064]}),
        (
            {"/ISO_": [ISO_32003]},
            {"/ISO_": [{**ISO_32003, "/Marker": "/second"}]},
            {"/ISO_": [ISO_32003]},
        ),
        ({"/ISO_": [ISO_32003]}, None, {"/ISO_": [ISO_32003]}),
        # older extensions in an array are still one extension
        ({"/ADBE": [ADOBE_3, ADOBE_9]}, {"/ADBE": ADOBE_8}, {"/ADBE": [ADOBE_9]}),
        # entries without a level or a base version, or that aren't
        # dictionaries, are the lowest
        ({"/ADBE": {"/BaseVersion": "/1.7"}}, {"/ADBE": ADOBE_3}, {"/ADBE": ADOBE_3}),
        ({"/ADBE": {"/ExtensionLevel": 9}}, {"/ADBE": ADOBE_3}, {"/ADBE": ADOBE_3}),
        (
            {"/ADBE": {"/BaseVersion": "/x", "/ExtensionLevel": 9}},
            {"/ADBE": ADOBE_3},
            {"/ADBE": ADOBE_3},
        ),
        ({"/ADBE": 5}, {"/ADBE": ADOBE_3}, {"/ADBE": ADOBE_3}),
        (
            {"/ADBE": ADOBE_3, "/XYZ": ADOBE_9},
            {"/ADBE": ADOBE_8},
            {"/ADBE": ADOBE_8, "/XYZ": ADOBE_9},
        ),
        (None, {"/ADBE": ADOBE_8}, {"/ADBE": ADOBE_8}),
        (None, None, None),
    ],
    ids=[
        "higher-level-second",
        "higher-level-first",
        "pdf-2.0-and-older",
        "equal-keeps-first",
        "pdf-2.0-arrays",
        "pdf-2.0-arrays-other-order",
        "pdf-2.0-dictionaries",
        "pdf-2.0-same-level",
        "pdf-2.0-array-of-one",
        "older-array",
        "without-level",
        "without-base-version",
        "base-version-not-a-number",
        "not-a-dictionary",
        "other-prefixes",
        "only-second",
        "neither",
    ],
)
def test_merge_keeps_extensions(first, second, expected):
    # the merged PDF has every input's content, so it keeps every extension
    # of any input; of the levels of one extension, the highest
    inputs = [
        stream if extensions is None else with_extensions(stream, extensions)
        for stream, extensions in (
            (text_fields(["a"]), first),
            (text_fields(["b"]), second),
        )
    ]

    merged = PdfArray([PdfWrapper(each) for each in inputs]).merge().pdf.read()
    assert get_extensions(merged) == expected
