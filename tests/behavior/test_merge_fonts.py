# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader

from PyPDFForm import BlankPage, PdfArray, PdfWrapper
from PyPDFForm.lib.constants import DR, AcroForm, Font, FontDescriptor, Widths
from tests.support.builders import (
    edit_pdf,
    rename_font,
    set_default_appearance,
    text_fields,
    with_names_of_same_text,
)
from tests.support.checks import (
    count_font_files,
    get_font_resources,
    get_used_font_names,
    get_used_fonts,
)


@pytest.mark.parametrize("reopen", [False, True])
@pytest.mark.parametrize("fail_on_duplicate_names", [False, True])
def test_merge_keep_fonts(font_form, reopen, fail_on_duplicate_names):
    styles = ["Regular", "Bold", "Italic", "Bold", "Regular"]
    pdfs = PdfArray(
        font_form(style, reopen=reopen, names=[f"field_{i}"])
        for i, style in enumerate(styles)
    )
    before = [pdf.read() for pdf in pdfs]

    merged, _ = pdfs.merge(fail_on_duplicate_names=fail_on_duplicate_names)

    output = merged.read()
    assert get_used_fonts(output) == styles
    # a font has one name, and is stored once
    assert get_used_font_names(output) == ["/F1", "/F2", "/F3", "/F2", "/F1"]
    assert count_font_files(output) == len(get_font_resources(output)) == 3
    assert [pdf.read() for pdf in pdfs] == before


def test_merge_keep_fonts_of_slice(font_form):
    styles = ["Regular", "Bold", "Italic"]

    assert get_used_fonts(PdfArray(map(font_form, styles))[0:3].read()) == styles


def test_merge_keep_fonts_in_other_order(font_form):
    first = font_form("Regular", "Bold")
    second = font_form("Bold", "Regular")
    output = PdfArray([first, second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Bold", "Regular"]
    # /F1 and /F2 are other fonts in the second form, and its fields'
    # appearances can have them too, so they aren't used for it
    assert get_used_font_names(output) == ["/F1", "/F2", "/F3", "/F4"]
    assert count_font_files(output) == 2


def test_merge_keep_font_names_that_do_not_collide(font_form):
    output = (
        PdfArray([font_form("Bold"), font_form("Regular", "Bold")]).merge().pdf.read()
    )

    assert get_used_font_names(output) == ["/F1", "/F3", "/F2"]
    assert get_used_fonts(output) == ["Bold", "Regular", "Bold"]
    assert count_font_files(output) == 2


def test_merge_keep_fonts_of_templates(pdf_samples, font_form, template_stream):
    path = os.path.join(pdf_samples, "scenario", "tools", "soda.pdf")
    soda = PdfWrapper(path)
    output = (
        PdfArray([soda, font_form("Bold"), PdfWrapper(template_stream)]).merge().pdf
    )

    fonts = get_font_resources(output.read())
    assert fonts == {
        **get_font_resources(soda.read()),
        "/F3": "LiberationSerif-Bold",
        **get_font_resources(template_stream),
    }
    assert output.widgets["field_0"].font == "/F3"
    assert output.widgets["test"].font == "/Arial"


def test_merge_keep_fonts_of_one_field(font_form):
    # a field whose widgets have different fonts
    def join(pdf):
        widgets = list(pdf.pages[0].Annots)
        parent = pdf.make_indirect(
            Dictionary(T=String("field"), FT=Name.Tx, Kids=Array(widgets))
        )
        for widget in widgets:
            del widget.T
            del widget.FT
            widget.Parent = parent
        pdf.Root.AcroForm.Fields = Array([parent])

    second = PdfWrapper(edit_pdf(font_form("Bold", "Regular").read(), join))
    output = PdfArray([font_form("Regular"), second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Regular"]


def test_merge_keep_registered_fonts(font_form, font_samples):
    def get_path(style):
        return os.path.join(font_samples, f"LiberationSerif-{style}.ttf")

    class Wrapper(PdfWrapper):
        def register_font(self, font_name, ttf_file):
            calls.append(font_name)
            return super().register_font(font_name, ttf_file)

    calls = []
    source = font_form("Regular", reopen=False)
    first = Wrapper(text_fields(["a", "b"]))
    for name, file in (
        ("same", "Italic"),
        ("same", "Bold"),
        ("other", "Regular"),
    ):
        first.register_font(name, get_path(file))
    first.widgets["a"].font = "same"
    calls.clear()

    merged = PdfArray([first, source]).merge().pdf
    # registered with the public method, which a subclass can override
    assert calls == ["same", "same", "other"]
    # only the first input's names are kept
    assert {"same", "other"} <= set(merged.fonts)
    assert "Regular" not in merged.fonts

    merged.widgets["b"].font = "same"
    key = next(
        key for key in merged.widgets if key is not None and key.startswith("field")
    )
    assert get_used_fonts(merged.read()) == ["Bold", "Bold", "Regular"]
    merged.widgets[key].font = "other"
    assert get_used_fonts(merged.read())[2] == "Regular"

    # a font registered later is added
    merged.register_font("same", get_path("Bold"))
    before = len(get_font_resources(PdfArray([first, source]).merge().pdf.read()))
    assert len(get_font_resources(merged.read())) == before + 1


def test_merge_add_font_metrics(font_form):
    # need_appearances is on in the first input only
    first = font_form("Regular", reopen=False, need_appearances=True)
    second = font_form("Bold", reopen=False)
    merged = PdfArray([first, second]).merge().pdf

    fonts = PdfReader(BytesIO(merged.read())).root_object[AcroForm][DR][Font]
    expected = font_form("Bold", reopen=False, need_appearances=True).read()
    expected = PdfReader(BytesIO(expected)).root_object[AcroForm][DR][Font]["/F1"]
    assert get_used_font_names(merged.read()) == ["/F1", "/F2"]
    assert fonts["/F2"][Widths] == expected[Widths]
    assert set(fonts["/F2"][FontDescriptor]) == set(expected[FontDescriptor])


def test_merge_keep_document_default(sample_template_with_full_key):
    source = PdfWrapper(sample_template_with_full_key, use_full_widget_name=True)
    merged, names = PdfArray([source, source]).merge()

    for mapping in names:
        for key, new_key in mapping.items():
            for each in ("font", "font_size", "font_color"):
                expected = getattr(source.widgets[key], each, None)
                assert getattr(merged.widgets[new_key], each, None) == expected

    # it has a default appearance to change
    merged.widgets[names[1]["Nom Prénom"]].font_size = 9
    reopened = PdfWrapper(merged.read(), use_full_widget_name=True)
    assert reopened.widgets[names[1]["Nom Prénom"]].font_size == 9


@pytest.mark.parametrize("default", [Name("/Helv"), 5])
def test_merge_ignore_invalid_document_default(font_form, default):
    def change(pdf):
        pdf.Root.AcroForm.DA = default
        for annot in pdf.pages[0].Annots:
            del annot.DA

    second = PdfWrapper(edit_pdf(font_form("Bold").read(), change))
    with Pdf.open(
        BytesIO(PdfArray([font_form("Regular"), second]).merge().pdf.read())
    ) as pdf:
        assert "/DA" not in pdf.pages[1].Annots[0]


def test_merge_document_default_with_parent_cycle(font_form):
    def change(pdf):
        pdf.Root.AcroForm.DA = String("/F1 9 Tf")
        widget = pdf.pages[0].Annots[0]
        del widget.DA
        widget.Parent = pdf.make_indirect(Dictionary(T=String("parent")))
        widget.Parent.Parent = widget.Parent

    second = PdfWrapper(edit_pdf(font_form("Bold", "Bold").read(), change))
    merged = PdfArray([font_form("Regular"), second]).merge().pdf

    assert merged.widgets["field_1"].font == "/F2"


@pytest.mark.parametrize("name", ["/F1", "/Arial", "/Helv", "/TiRo"])
def test_merge_missing_font(font_form, font_samples, name):
    # a name that isn't a font doesn't become another input's font
    missing = text_fields(["a"])
    missing = PdfWrapper(set_default_appearance(missing, "a", f"{name} 9 Tf"))
    bold = PdfWrapper(edit_pdf(font_form("Bold").read(), rename_font("/F1", name)))
    for pdfs, expected in (
        ([bold, missing], ["Bold", None]),
        ([missing, bold], [None, "Bold"]),
        ([missing, bold, missing, missing], [None, "Bold", None, None]),
        ([bold, missing, missing], ["Bold", None, None]),
    ):
        merged = PdfArray(pdfs).merge().pdf
        assert get_used_fonts(merged.read()) == expected

    # nor a font registered later
    path = os.path.join(font_samples, "LiberationSerif-Italic.ttf")
    merged.register_font("Italic", path)
    assert get_used_fonts(merged.read()) == expected


def test_merge_missing_helvetica(template_stream):
    # created fields use /Helv, which a PDF without fonts doesn't have
    created = PdfWrapper(text_fields(["a"]))
    template = PdfWrapper(template_stream)
    for pdfs, page in (([created, template], 0), ([template, created], -1)):
        output = PdfArray(pdfs).merge().pdf.read()
        assert get_font_resources(output) == get_font_resources(template_stream)
        with Pdf.open(BytesIO(output)) as pdf:
            assert str(pdf.pages[page].Annots[0].DA).startswith("/Helv ")


def test_merge_missing_helvetica_among_three(font_form, template_stream):
    # the second input's /Helv is the standard one, and the third's isn't
    created = PdfWrapper(text_fields(["a"]))
    bold = PdfWrapper(edit_pdf(font_form("Bold").read(), rename_font("/F1", "/Helv")))
    output = PdfArray([created, PdfWrapper(template_stream), bold]).merge().pdf.read()

    assert get_font_resources(output) == {
        **get_font_resources(template_stream),
        "/F1": "LiberationSerif-Bold",
    }
    assert get_used_font_names(output)[-1] == "/F1"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (b"/My#20Bold", "/My#20Bold"),
        # a default appearance can't have this name, so a new one is used
        (b"/My#00Bold", "/F2"),
    ],
)
def test_merge_reuse_font_name(font_form, name, expected):
    # the second input's font has a name in the first one
    first = edit_pdf(
        font_form("Regular", "Bold").read(), rename_font("/F2", "/SecondOne")
    )
    first = PdfWrapper(first.replace(b"/SecondOne", name))
    output = PdfArray([first, font_form("Bold")]).merge().pdf.read()

    assert get_used_font_names(output)[-1] == expected
    assert count_font_files(output) == 2


@pytest.mark.parametrize(
    "name",
    [
        # GBK, escaped and not, since pypdf writes every name in UTF-8
        b"/#BA#DA",
        b"/F\xba\xdaabc",
        # Latin-1 and UTF-8
        b"/Caf\xe9ab",
        b"/F\xc3\xa9abc",
        # other ways to write a name that needs no escape
        b"/F#61bc",
    ],
)
@pytest.mark.parametrize("second", ["none", "other name", "same name"])
def test_merge_rename_font_with_encoded_name(font_form, name, second):
    def encode(style):
        # as long as the name, so the PDF stays valid
        alias = "/" + "A" * (len(name) - 1)
        stream = edit_pdf(font_form(style).read(), rename_font("/F1", alias))
        assert stream.count(alias.encode()) == 2
        return PdfWrapper(stream.replace(alias.encode(), name))

    other, expected = {
        "none": (PdfWrapper(BlankPage()), []),
        "other name": (font_form("Bold"), ["Bold"]),
        "same name": (encode("Bold"), ["Bold"]),
    }[second]
    for pdfs, fonts in (
        ([encode("Regular"), other], ["Regular", *expected]),
        ([other, encode("Regular")], [*expected, "Regular"]),
    ):
        output = PdfArray(pdfs).merge().pdf.read()
        assert get_used_fonts(output) == fonts


@pytest.mark.parametrize(
    "default_appearance", [b"/F\x7f\x00 12 Tf 0 g", "/\u9ed1 12 Tf"]
)
def test_merge_font_name_that_is_not_a_resource(font_form, default_appearance):
    def change(pdf):
        pdf.pages[0].Annots[0].DA = String(default_appearance)

    second = PdfWrapper(edit_pdf(font_form("Bold").read(), change))
    with Pdf.open(
        BytesIO(PdfArray([font_form("Regular"), second]).merge().pdf.read())
    ) as pdf:
        assert bytes(pdf.pages[1].Annots[0].DA) == bytes(String(default_appearance))


@pytest.mark.parametrize("second", ["blank", "form", "itself"])
def test_merge_keep_fonts_with_names_of_same_text(font_form, second):
    stream = with_names_of_same_text(font_form("Regular", "Bold").read())
    source = PdfWrapper(stream)
    other, expected = {
        "blank": (PdfWrapper(BlankPage()), []),
        "form": (font_form("Italic"), ["Italic"]),
        "itself": (PdfWrapper(stream), ["Regular", "Bold"]),
    }[second]

    output = PdfArray([source, other]).merge().pdf.read()
    assert get_used_fonts(output) == ["Regular", "Bold", *expected]
    output = PdfArray([other, source]).merge().pdf.read()
    assert get_used_fonts(output) == [*expected, "Regular", "Bold"]


def test_merge_missing_font_with_name_of_same_text(font_form):
    # the first field's name isn't a font, and the second's is the same text
    def change(pdf):
        del pdf.Root.AcroForm.DR.Font["/GBK123"]

    source = PdfWrapper(
        with_names_of_same_text(font_form("Regular", "Bold").read(), change)
    )
    for pdfs, expected in (
        ([source, PdfWrapper(BlankPage())], [None, "Bold"]),
        ([source, font_form("Italic")], [None, "Bold", "Italic"]),
        ([font_form("Italic"), source], ["Italic", None, "Bold"]),
    ):
        output = PdfArray(pdfs).merge().pdf.read()
        assert get_used_fonts(output) == expected


def test_merge_undecodable_font_name_of_unusual_fields(font_form):
    # the fonts are shared with the page, the first field uses the document
    # default, and the second has a Tf without a size before the one it uses
    def change(pdf):
        acroform = pdf.Root.AcroForm
        acroform.DR.Font = pdf.make_indirect(acroform.DR.Font)
        acroform.DA = String("/GBK123 9 Tf")
        page = pdf.pages[0]
        page.Resources = Dictionary(Font=acroform.DR.Font)
        del page.Annots[0].DA
        page.Annots[1].DA = String("/GBK123 Tf /GBK123 9 Tf")
        # an annotation that isn't an object of its own, and no text
        for default_appearance in (String("/GBK123 9 Tf"), Name("/GBK123")):
            page.Annots.append(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.FreeText,
                    Rect=Array([10, 10, 90, 30]),
                    DA=default_appearance,
                )
            )

    source = PdfWrapper(
        with_names_of_same_text(font_form("Regular", "Bold").read(), change)
    )
    output = PdfArray([source, PdfWrapper(BlankPage())]).merge().pdf.read()

    with Pdf.open(BytesIO(output)) as pdf:
        fonts = pdf.Root.AcroForm.DR.Font
        annots = pdf.pages[0].Annots
        for annot in (annots[0], annots[2]):
            name = bytes(annot.DA).decode().split(" ")[0]
            assert str(fonts[name].BaseFont) == "/LiberationSerif-Regular"
        # only the last Tf, which viewers use, gets the new name, which isn't
        # /F1, a font that the page's content uses but the page doesn't have
        assert bytes(annots[1].DA) == b"/#BA#DA Tf /F2 9 Tf"
        assert str(fonts["/F2"].BaseFont) == "/LiberationSerif-Regular"
        # the page's fonts get the same name
        page_fonts = pdf.pages[0].Resources.Font
        assert "/F1" not in page_fonts
        assert str(page_fonts["/F2"].BaseFont) == "/LiberationSerif-Regular"


def test_merge_superseded_registration(font_form, font_samples):
    first = PdfWrapper(text_fields(["a"]))
    for style in ("Bold", "Regular"):
        first.register_font(
            "same", os.path.join(font_samples, f"LiberationSerif-{style}.ttf")
        )
    first.widgets["a"].font = "same"
    missing = text_fields(["a"])
    missing = PdfWrapper(set_default_appearance(missing, "a", "/F1 9 Tf"))
    merged = PdfArray([first, missing]).merge().pdf

    # each font is registered again without embedding it
    assert get_font_resources(merged.read()) == get_font_resources(first.read())
    assert get_used_fonts(merged.read()) == ["Regular", None]
    # also when the copy of a wrapper is merged
    copy = PdfArray([first]).merge().pdf
    assert get_font_resources(
        PdfArray([copy, missing]).merge().pdf.read()
    ) == get_font_resources(first.read())


@pytest.mark.parametrize(
    ("default_appearance", "expected"),
    [
        # bytes that pypdf can't read as text
        (b"/F1 12 Tf\x00 0 g", "/F2"),
        # an escaped name
        ("/#461 12 Tf 0 g", "/F2"),
        # a font written without a slash isn't a name, so it is left as it is
        ("F1 12 Tf 0 g", "F1"),
        # a font operator that can't be read is left as it is
        ("/F1 Tf /F1 12 Tf 0 g", "/F1"),
    ],
)
def test_merge_rename_font_in_default_appearance(
    font_form, default_appearance, expected
):
    def change(pdf):
        pdf.pages[0].Annots[0].DA = String(default_appearance)

    second = PdfWrapper(edit_pdf(font_form("Bold").read(), change))
    output = PdfArray([font_form("Regular"), second]).merge().pdf.read()

    assert get_used_font_names(output)[1] == expected


def test_merge_keep_font_of_text_annotation(font_form):
    def change(pdf):
        pdf.pages[0].Annots.append(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.FreeText,
                Rect=Array([10, 10, 90, 30]),
                DA=String("/F1 12 Tf"),
                Contents=String("note"),
            )
        )

    second = PdfWrapper(edit_pdf(font_form("Bold").read(), change))
    output = PdfArray([font_form("Regular"), second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Bold"]


def test_merge_keep_fonts_of_pages(font_form):
    # a page that shares its fonts with the form
    def change(pdf):
        fonts = pdf.make_indirect(pdf.Root.AcroForm.DR.Font)
        pdf.Root.AcroForm.DR.Font = fonts
        pdf.pages[0].Resources = Dictionary(Font=fonts)
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 9 Tf (text) Tj ET")

    second = PdfWrapper(edit_pdf(font_form("Bold").read(), change))
    output = PdfArray([font_form("Regular"), second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold"]
    with Pdf.open(BytesIO(output)) as pdf:
        assert list(pdf.pages[1].Resources.Font.keys()) == ["/F1"]


def test_merge_unusual_font_resources(font_form):
    # a font that isn't an object of its own, one that contains itself, and an
    # entry that isn't a font
    def change(pdf):
        fonts = pdf.Root.AcroForm.DR.Font
        glyphs = pdf.make_indirect(
            Dictionary(Type=Name.Font, Subtype=Name.Type3, BaseFont=Name.Glyphs)
        )
        glyphs.Resources = Dictionary(Font=Dictionary(Own=glyphs))
        fonts.Glyphs = glyphs
        fonts.Direct = Dictionary(Type=Name.Font, BaseFont=Name("/Courier"))
        fonts.Number = 5

    pdfs = [PdfWrapper(edit_pdf(font_form("Bold").read(), change)) for _ in range(3)]
    output = PdfArray([font_form("Regular"), *pdfs]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Bold", "Bold"]
    assert get_font_resources(output) == {
        "/F1": "LiberationSerif-Regular",
        "/F2": "LiberationSerif-Bold",
        "/Glyphs": "Glyphs",
        "/Direct": "Courier",
    }


def test_merge_without_fonts():
    # no form is added to PDFs without one
    output = PdfArray([PdfWrapper(BlankPage()), PdfWrapper(BlankPage())]).merge().pdf
    with Pdf.open(BytesIO(output.read())) as pdf:
        assert "/AcroForm" not in pdf.Root
