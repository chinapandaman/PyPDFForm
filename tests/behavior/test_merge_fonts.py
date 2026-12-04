# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader

from PyPDFForm import BlankPage, PdfArray, PdfWrapper
from PyPDFForm.lib.constants import DR, AcroForm, Font, FontDescriptor, Widths
from tests.support.builders import save, set_default_appearance, text_fields


@pytest.fixture
def form(font_samples):
    # a form whose text fields have the fonts, saved and reopened by default
    def build(*styles, reopen=True, names=None, **kwargs):
        names = names or [f"field_{i}" for i in range(len(styles))]
        pdf = PdfWrapper(text_fields(names), **kwargs)
        for style in dict.fromkeys(styles):
            pdf.register_font(
                style, os.path.join(font_samples, f"LiberationSerif-{style}.ttf")
            )
        for name, style in zip(names, styles, strict=True):
            pdf.widgets[name].font = style
        return PdfWrapper(pdf.read(), **kwargs) if reopen else pdf

    return build


def get_fonts(stream):
    with Pdf.open(BytesIO(stream)) as pdf:
        fonts = pdf.Root.AcroForm.get("/DR", {}).get("/Font", {})
        return {name: str(font.BaseFont)[1:] for name, font in fonts.items()}


def get_used_names(stream):
    # the font name in each widget's own /DA, in page order
    with Pdf.open(BytesIO(stream)) as pdf:
        return [
            bytes(annot.DA).decode("latin-1").split(" ")[0]
            for page in pdf.pages
            for annot in page.Annots
        ]


def get_used_fonts(stream):
    fonts = get_fonts(stream)
    return [
        fonts[name].removeprefix("LiberationSerif-") if name in fonts else None
        for name in get_used_names(stream)
    ]


def count_font_files(stream):
    with Pdf.open(BytesIO(stream)) as pdf:
        return len(
            {
                obj.FontFile2.objgen
                for obj in pdf.objects
                if isinstance(obj, Dictionary) and "/FontFile2" in obj
            }
        )


def edit(stream, change):
    with Pdf.open(BytesIO(stream)) as pdf:
        change(pdf)
        return save(pdf)


@pytest.mark.parametrize("reopen", [False, True])
@pytest.mark.parametrize("fail_on_duplicate_names", [False, True])
def test_merge_keep_fonts(form, reopen, fail_on_duplicate_names):
    styles = ["Regular", "Bold", "Italic", "Bold", "Regular"]
    pdfs = PdfArray(
        form(style, reopen=reopen, names=[f"field_{i}"])
        for i, style in enumerate(styles)
    )
    before = [pdf.read() for pdf in pdfs]

    merged, _ = pdfs.merge(fail_on_duplicate_names=fail_on_duplicate_names)

    output = merged.read()
    assert get_used_fonts(output) == styles
    # a font has one name, and is stored once
    assert get_used_names(output) == ["/F1", "/F2", "/F3", "/F2", "/F1"]
    assert count_font_files(output) == len(get_fonts(output)) == 3
    assert [pdf.read() for pdf in pdfs] == before


def test_merge_keep_fonts_of_slice(form):
    styles = ["Regular", "Bold", "Italic"]

    assert get_used_fonts(PdfArray(map(form, styles))[0:3].read()) == styles


def test_merge_keep_fonts_in_other_order(form):
    first = form("Regular", "Bold")
    second = form("Bold", "Regular")
    output = PdfArray([first, second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Bold", "Regular"]
    # /F1 and /F2 are other fonts in the second form, and its fields'
    # appearances can have them too, so they aren't used for it
    assert get_used_names(output) == ["/F1", "/F2", "/F3", "/F4"]
    assert count_font_files(output) == 2


def test_merge_keep_font_names_that_do_not_collide(form):
    output = PdfArray([form("Bold"), form("Regular", "Bold")]).merge().pdf.read()

    assert get_used_names(output) == ["/F1", "/F3", "/F2"]
    assert get_used_fonts(output) == ["Bold", "Regular", "Bold"]
    assert count_font_files(output) == 2


def test_merge_keep_fonts_of_templates(pdf_samples, form, template_stream):
    path = os.path.join(pdf_samples, "scenario", "tools", "soda.pdf")
    soda = PdfWrapper(path)
    output = PdfArray([soda, form("Bold"), PdfWrapper(template_stream)]).merge().pdf

    fonts = get_fonts(output.read())
    assert fonts == {
        **get_fonts(soda.read()),
        "/F3": "LiberationSerif-Bold",
        **get_fonts(template_stream),
    }
    assert output.widgets["field_0"].font == "/F3"
    assert output.widgets["test"].font == "/Arial"


def test_merge_keep_fonts_of_one_field(form):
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

    second = PdfWrapper(edit(form("Bold", "Regular").read(), join))
    output = PdfArray([form("Regular"), second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Regular"]


def test_merge_keep_registered_fonts(form, font_samples):
    def get_path(style):
        return os.path.join(font_samples, f"LiberationSerif-{style}.ttf")

    class Wrapper(PdfWrapper):
        def register_font(self, font_name, ttf_file):
            calls.append(font_name)
            return super().register_font(font_name, ttf_file)

    calls = []
    source = form("Regular", reopen=False)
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
    key = next(key for key in merged.widgets if key.startswith("field"))
    assert get_used_fonts(merged.read()) == ["Bold", "Bold", "Regular"]
    merged.widgets[key].font = "other"
    assert get_used_fonts(merged.read())[2] == "Regular"

    # a font registered later is added
    merged.register_font("same", get_path("Bold"))
    before = len(get_fonts(PdfArray([first, source]).merge().pdf.read()))
    assert len(get_fonts(merged.read())) == before + 1


def test_merge_add_font_metrics(form):
    # need_appearances is on in the first input only
    first = form("Regular", reopen=False, need_appearances=True)
    second = form("Bold", reopen=False)
    merged = PdfArray([first, second]).merge().pdf

    fonts = PdfReader(BytesIO(merged.read())).root_object[AcroForm][DR][Font]
    expected = form("Bold", reopen=False, need_appearances=True).read()
    expected = PdfReader(BytesIO(expected)).root_object[AcroForm][DR][Font]["/F1"]
    assert get_used_names(merged.read()) == ["/F1", "/F2"]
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
def test_merge_ignore_invalid_document_default(form, default):
    def change(pdf):
        pdf.Root.AcroForm.DA = default
        for annot in pdf.pages[0].Annots:
            del annot.DA

    second = PdfWrapper(edit(form("Bold").read(), change))
    with Pdf.open(
        BytesIO(PdfArray([form("Regular"), second]).merge().pdf.read())
    ) as pdf:
        assert "/DA" not in pdf.pages[1].Annots[0]


def test_merge_document_default_with_parent_cycle(form):
    def change(pdf):
        pdf.Root.AcroForm.DA = String("/F1 9 Tf")
        widget = pdf.pages[0].Annots[0]
        del widget.DA
        widget.Parent = pdf.make_indirect(Dictionary(T=String("parent")))
        widget.Parent.Parent = widget.Parent

    second = PdfWrapper(edit(form("Bold", "Bold").read(), change))
    merged = PdfArray([form("Regular"), second]).merge().pdf

    assert merged.widgets["field_1"].font == "/F2"


def test_merge_missing_font(form):
    # a name such as /F1 that isn't a font doesn't become another input's font
    missing = PdfWrapper(set_default_appearance(text_fields(["a"]), "a", "/F1 9 Tf"))
    for pdfs, expected in (
        ([form("Bold"), missing], ["Bold", None]),
        ([missing, form("Bold")], [None, "Bold"]),
        ([missing, form("Bold"), missing], [None, "Bold", None]),
    ):
        assert get_used_fonts(PdfArray(pdfs).merge().pdf.read()) == expected

    # another name says which font it is
    missing = PdfWrapper(set_default_appearance(text_fields(["a"]), "a", "/Arial 9 Tf"))
    output = PdfArray([missing, form("Bold")]).merge().pdf.read()
    assert get_used_names(output) == ["/Arial", "/F1"]


@pytest.mark.parametrize(
    ("default_appearance", "expected"),
    [
        # bytes that pypdf can't read as text
        (b"/F1 12 Tf\x00 0 g", "/F2"),
        # an escaped name, and one without a slash
        ("/#461 12 Tf 0 g", "/F2"),
        ("F1 12 Tf 0 g", "/F2"),
        # a font operator that can't be read is left as it is
        ("/F1 Tf /F1 12 Tf 0 g", "/F1"),
    ],
)
def test_merge_rename_font_in_default_appearance(form, default_appearance, expected):
    def change(pdf):
        pdf.pages[0].Annots[0].DA = String(default_appearance)

    second = PdfWrapper(edit(form("Bold").read(), change))
    output = PdfArray([form("Regular"), second]).merge().pdf.read()

    assert get_used_names(output)[1] == expected


def test_merge_keep_font_of_text_annotation(form):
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

    second = PdfWrapper(edit(form("Bold").read(), change))
    output = PdfArray([form("Regular"), second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Bold"]


def test_merge_keep_fonts_of_pages(form):
    # a page that shares its fonts with the form
    def change(pdf):
        fonts = pdf.make_indirect(pdf.Root.AcroForm.DR.Font)
        pdf.Root.AcroForm.DR.Font = fonts
        pdf.pages[0].Resources = Dictionary(Font=fonts)
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 9 Tf (text) Tj ET")

    second = PdfWrapper(edit(form("Bold").read(), change))
    output = PdfArray([form("Regular"), second]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold"]
    with Pdf.open(BytesIO(output)) as pdf:
        assert list(pdf.pages[1].Resources.Font.keys()) == ["/F1"]


def test_merge_unusual_font_resources(form):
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

    pdfs = [PdfWrapper(edit(form("Bold").read(), change)) for _ in range(3)]
    output = PdfArray([form("Regular"), *pdfs]).merge().pdf.read()

    assert get_used_fonts(output) == ["Regular", "Bold", "Bold", "Bold"]
    assert get_fonts(output) == {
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
