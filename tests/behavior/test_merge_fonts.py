# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader
from pypdf.generic import NameObject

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
            for annot in page.get("/Annots", [])
        ]


def get_used_fonts(stream):
    # names are compared by the bytes they stand for, as viewers compare them
    fonts = {
        NameObject.unnumber(Name(name).unparse()): font
        for name, font in get_fonts(stream).items()
    }
    used = [
        fonts.get(NameObject.unnumber(name.encode("latin-1")), "")
        for name in get_used_names(stream)
    ]
    return [font.removeprefix("LiberationSerif-") or None for font in used]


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


def rename(old, new):
    # renames a font of a form, and the fields that use it
    def change(pdf):
        fonts = pdf.Root.AcroForm.DR.Font
        font = fonts[Name(old)]
        del fonts[Name(old)]
        fonts[Name(new)] = font
        for annot in pdf.pages[0].Annots:
            annot.DA = String(str(annot.DA).replace(old, new))

    return change


@pytest.mark.parametrize("name", ["/F1", "/Arial", "/Helv", "/TiRo"])
def test_merge_missing_font(form, font_samples, name):
    # a name that isn't a font doesn't become another input's font
    missing = text_fields(["a"])
    missing = PdfWrapper(set_default_appearance(missing, "a", f"{name} 9 Tf"))
    bold = PdfWrapper(edit(form("Bold").read(), rename("/F1", name)))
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
        assert get_fonts(output) == get_fonts(template_stream)
        with Pdf.open(BytesIO(output)) as pdf:
            assert str(pdf.pages[page].Annots[0].DA).startswith("/Helv ")


def test_merge_missing_helvetica_among_three(form, template_stream):
    # the second input's /Helv is the standard one, and the third's isn't
    created = PdfWrapper(text_fields(["a"]))
    bold = PdfWrapper(edit(form("Bold").read(), rename("/F1", "/Helv")))
    output = PdfArray([created, PdfWrapper(template_stream), bold]).merge().pdf.read()

    assert get_fonts(output) == {
        **get_fonts(template_stream),
        "/F1": "LiberationSerif-Bold",
    }
    assert get_used_names(output)[-1] == "/F1"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (b"/My#20Bold", "/My#20Bold"),
        # a default appearance can't have this name, so a new one is used
        (b"/My#00Bold", "/F2"),
    ],
)
def test_merge_reuse_font_name(form, name, expected):
    # the second input's font has a name in the first one
    first = edit(form("Regular", "Bold").read(), rename("/F2", "/SecondOne"))
    first = PdfWrapper(first.replace(b"/SecondOne", name))
    output = PdfArray([first, form("Bold")]).merge().pdf.read()

    assert get_used_names(output)[-1] == expected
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
def test_merge_rename_font_with_encoded_name(form, name, second):
    def encode(style):
        # as long as the name, so the PDF stays valid
        alias = "/" + "A" * (len(name) - 1)
        stream = edit(form(style).read(), rename("/F1", alias))
        assert stream.count(alias.encode()) == 2
        return PdfWrapper(stream.replace(alias.encode(), name))

    other, expected = {
        "none": (PdfWrapper(BlankPage()), []),
        "other name": (form("Bold"), ["Bold"]),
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
def test_merge_font_name_that_is_not_a_resource(form, default_appearance):
    def change(pdf):
        pdf.pages[0].Annots[0].DA = String(default_appearance)

    second = PdfWrapper(edit(form("Bold").read(), change))
    with Pdf.open(
        BytesIO(PdfArray([form("Regular"), second]).merge().pdf.read())
    ) as pdf:
        assert bytes(pdf.pages[1].Annots[0].DA) == bytes(String(default_appearance))


def with_two_spellings(form, change=None):
    # two fonts whose names pypdf reads as the same text, in GBK and UTF-8
    stream = form("Regular", "Bold").read()
    stream = edit(stream, rename("/F1", "/GBK123"))
    stream = edit(stream, rename("/F2", "/UTF8_1234"))
    if change:
        stream = edit(stream, change)
    return stream.replace(b"/GBK123", b"/#BA#DA").replace(b"/UTF8_1234", b"/#E9#BB#91")


@pytest.mark.parametrize("second", ["blank", "form", "itself"])
def test_merge_keep_fonts_with_names_of_same_text(form, second):
    source = PdfWrapper(with_two_spellings(form))
    other, expected = {
        "blank": (PdfWrapper(BlankPage()), []),
        "form": (form("Italic"), ["Italic"]),
        "itself": (PdfWrapper(with_two_spellings(form)), ["Regular", "Bold"]),
    }[second]

    output = PdfArray([source, other]).merge().pdf.read()
    assert get_used_fonts(output) == ["Regular", "Bold", *expected]
    output = PdfArray([other, source]).merge().pdf.read()
    assert get_used_fonts(output) == [*expected, "Regular", "Bold"]


def test_merge_missing_font_with_name_of_same_text(form):
    # the first field's name isn't a font, and the second's is the same text
    def change(pdf):
        del pdf.Root.AcroForm.DR.Font["/GBK123"]

    source = PdfWrapper(with_two_spellings(form, change))
    for pdfs, expected in (
        ([source, PdfWrapper(BlankPage())], [None, "Bold"]),
        ([source, form("Italic")], [None, "Bold", "Italic"]),
        ([form("Italic"), source], ["Italic", None, "Bold"]),
    ):
        output = PdfArray(pdfs).merge().pdf.read()
        assert get_used_fonts(output) == expected


def test_merge_undecodable_font_name_of_unusual_fields(form):
    # the fonts are shared with the page, the first field uses the document
    # default, and the second has a font operator that can't be read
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

    source = PdfWrapper(with_two_spellings(form, change))
    output = PdfArray([source, PdfWrapper(BlankPage())]).merge().pdf.read()

    with Pdf.open(BytesIO(output)) as pdf:
        fonts = pdf.Root.AcroForm.DR.Font
        annots = pdf.pages[0].Annots
        for annot in (annots[0], annots[2]):
            name = bytes(annot.DA).decode().split(" ")[0]
            assert str(fonts[name].BaseFont) == "/LiberationSerif-Regular"
        assert bytes(annots[1].DA) == b"/#BA#DA Tf /#BA#DA 9 Tf"
        assert "/F1" not in pdf.pages[0].Resources.Font


def test_merge_superseded_registration(form, font_samples):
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
    assert get_fonts(merged.read()) == get_fonts(first.read())
    assert get_used_fonts(merged.read()) == ["Regular", None]
    # also when the copy of a wrapper is merged
    copy = PdfArray([first]).merge().pdf
    assert get_fonts(PdfArray([copy, missing]).merge().pdf.read()) == get_fonts(
        first.read()
    )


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
