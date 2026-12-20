# -*- coding: utf-8 -*-

import pytest

from PyPDFForm.lib.content_section import (
    empty_variable_text,
    font_operations,
    read_variable_text,
    replace_variable_text,
)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            b".8 g 0 0 9 9 re f\n/Tx BMC\nBT (old) Tj ET\nEMC\n",
            b".8 g 0 0 9 9 re f\n/Tx BMC\nEMC\n",
        ),
        (b"/Tx BMC BT (a \\) EMC (b)) Tj ET EMC q Q", b"/Tx BMC\nEMC q Q"),
        (b"/Tx BMC BT [(a) 2 (b)] TJ <454D43> Tj ET EMC", b"/Tx BMC\nEMC"),
        (b"/Tx BMC /Span <</ActualText (x)>> BDC (x) Tj EMC EMC Q", b"/Tx BMC\nEMC Q"),
        (b"/Tx BMC BI /W 1 /H 1 ID xEMC EIx EI EMC", b"/Tx BMC\nEMC"),
        (b"q /Tx BMC BT (x) Tj ET", b"q /Tx BMC\nEMC\n"),
        (b"/Tx BMC BT (open", b"/Tx BMC\nEMC\n"),
        (b"% /Tx BMC\n0 0 9 9 re f", b"% /Tx BMC\n0 0 9 9 re f\n/Tx BMC\nEMC\n"),
        (b"0 0 9 9 re f % note ", b"0 0 9 9 re f % note \n/Tx BMC\nEMC\n"),
        (b"{ } ) > <41> 0 0 9 9 re f", b"{ } ) > <41> 0 0 9 9 re f\n/Tx BMC\nEMC\n"),
        (b"0 0 9 9 re f\n", b"0 0 9 9 re f\n/Tx BMC\nEMC\n"),
        (b"", b"/Tx BMC\nEMC\n"),
        (b"BT /Helv 9 Tf (x) Tj ET", None),
        (b"q BI /W 1 /H 1 ID x EI", None),
        (b"q BI /W 1 /H 1 ID x", None),
        (b"0 0 9 9 re f (open \\", None),
        (b"0 0 9 9 re f <41", None),
        (
            b"/Tx BMC BT (a) Tj ET EMC 0 g /Tx BMC BT (b) Tj ET EMC",
            b"/Tx BMC\nEMC 0 g /Tx BMC\nEMC",
        ),
        (b"/Tx BMC (a) Tj EMC /Tx BMC (b) Tj", b"/Tx BMC\nEMC /Tx BMC\nEMC\n"),
        (
            b"/Tx BMC (a) Tj EMC /Artifact BMC 0 0 3 3 re f EMC",
            b"/Tx BMC\nEMC /Artifact BMC 0 0 3 3 re f EMC",
        ),
        (
            b"/OC /L BDC 0 0 3 3 re f EMC /Tx BMC (a) Tj EMC",
            b"/OC /L BDC 0 0 3 3 re f EMC /Tx BMC\nEMC",
        ),
        (
            b"/Artifact BMC 0 0 3 3 re f EMC /Tx BMC (a) Tj EMC",
            b"/Artifact BMC 0 0 3 3 re f EMC /Tx BMC\nEMC",
        ),
        (
            b"/OC /L BDC /Artifact BMC EMC EMC /Tx BMC (a) Tj EMC",
            b"/OC /L BDC /Artifact BMC EMC EMC /Tx BMC\nEMC",
        ),
        (
            b"/Artifact BMC 0 0 3 3 re f EMC",
            b"/Artifact BMC 0 0 3 3 re f EMC\n/Tx BMC\nEMC\n",
        ),
    ],
    ids=[
        "section",
        "escaped-parenthesis",
        "array-and-hex-string",
        "nested-marked-content",
        "inline-image-data",
        "section-without-end",
        "open-string-in-section",
        "comment",
        "comment-at-end",
        "delimiters",
        "paths-ending-in-whitespace",
        "empty",
        "text-without-section",
        "inline-image",
        "inline-image-without-end",
        "open-string",
        "open-hex-string",
        "two-sections",
        "two-sections-second-without-end",
        "marked-content-after",
        "properties-before",
        "marked-content-before",
        "marked-content-nested-before",
        "marked-content-without-section",
    ],
)
def test_empty_variable_text(data, expected):
    # the bytes outside the sections are kept as written, including other
    # marked content before them
    assert empty_variable_text(data) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"/Tx BMC\nq\nBT (a) Tj ET\nQ\nEMC\n", b"q\nBT (a) Tj ET\nQ\n"),
        (b"/Tx BMC (a) Tj EMC /Tx BMC (b) Tj EMC", b"(a) Tj "),
        (b"/Artifact BMC (a) Tj EMC /Tx BMC (b) Tj", b"(b) Tj"),
        (b"/Tx BMC\nEMC\n", b""),
        (b"BT (a) Tj ET", None),
    ],
    ids=["section", "two-sections", "section-without-end", "empty", "no-section"],
)
def test_read_variable_text(data, expected):
    # the operations of the first section, as qpdf draws them in one
    assert read_variable_text(data) == expected


@pytest.mark.parametrize(
    ("data", "content", "expected"),
    [
        (b"q Q /Tx BMC (old) Tj EMC", b"(new) Tj\n", b"q Q /Tx BMC\n(new) Tj\nEMC"),
        (
            b"/Tx BMC (a) Tj EMC /Tx BMC (b) Tj EMC",
            b"(new) Tj\n",
            b"/Tx BMC\n(new) Tj\nEMC /Tx BMC\nEMC",
        ),
        (b"0 0 9 9 re f", b"(new) Tj\n", b"0 0 9 9 re f\n/Tx BMC\n(new) Tj\nEMC\n"),
        (b"BT (old) Tj ET", b"(new) Tj\n", None),
    ],
    ids=["section", "two-sections", "without-section", "text-without-section"],
)
def test_replace_variable_text(data, content, expected):
    # the content goes in the first section, and the bytes outside the
    # sections are kept as written
    assert replace_variable_text(data, content) == expected


def test_font_operations_stop_at_first_variable_text():
    data = (
        b"/Helv 12 Tf BT (label) Tj ET /Tx BMC q BT (value) Tj ET Q EMC "
        b"/Other 10 Tf BT (footer) Tj ET"
    )
    assert list(font_operations(data)) == [
        (b"Tf", b"/Helv"),
        (b"BMC", b""),
        (b"q", b""),
        (b"Tj", b""),
    ]
