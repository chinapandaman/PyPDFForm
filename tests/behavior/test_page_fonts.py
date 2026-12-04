# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader

from PyPDFForm import (
    BlankPage,
    Fields,
    PdfArray,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm.lib.constants import DR, AcroForm, Font, FontDescriptor, Widths
from tests.support.builders import (
    edit_pdf,
    set_default_appearance,
    text_fields,
    with_names_of_same_text,
)
from tests.support.checks import (
    assert_error_category,
    count_font_files,
    get_font_resources,
    get_retained_content,
    get_used_font_names,
    get_used_fonts,
)

STYLES = ["Regular", "Bold", "Italic"]


@pytest.fixture
def pages_form(font_form):
    # a form with a page for each font, saved and reopened
    merged = PdfArray(font_form(each, names=[each]) for each in STYLES).merge().pdf
    return PdfWrapper(merged.read())


def test_pages_keep_fonts(pages_form):
    assert get_used_font_names(pages_form.read()) == ["/F1", "/F2", "/F3"]
    for number, (page, style) in enumerate(
        zip(pages_form.pages, STYLES, strict=True), 1
    ):
        output = page.read()
        # only the font that the page uses, with the name it had
        assert get_font_resources(output) == {f"/F{number}": f"LiberationSerif-{style}"}
        assert get_used_fonts(output) == [style]
        assert count_font_files(output) == 1


def test_pages_keep_fonts_when_merged(pages_form):
    pages = pages_form.pages
    assert get_used_fonts(pages[1:].read()) == STYLES[1:]
    assert get_used_fonts(pages.merge().pdf.read()) == STYLES

    output = PdfArray([pages[2], pages_form, pages[0:2]]).merge().pdf.read()
    assert get_used_fonts(output) == ["Italic", *STYLES, *STYLES[:2]]
    assert count_font_files(output) == 3


def test_pages_exclude_other_fonts(pages_form):
    for page, style in zip(pages_form.pages, STYLES, strict=True):
        names = [f"LiberationSerif-{each}" for each in STYLES]
        assert get_retained_content(page.read(), names) == {f"LiberationSerif-{style}"}


def test_pages_keep_registered_fonts(pdf_samples, font_samples):
    class Wrapper(PdfWrapper):
        def register_font(self, font_name, ttf_file):
            calls.append(font_name)
            return super().register_font(font_name, ttf_file)

    calls = []
    # a form with its own /F0, /F1, and /F2
    form = Wrapper(os.path.join(pdf_samples, "scenario", "tools", "soda.pdf"))
    for style in ("Bold", "Regular", "Italic"):
        form.register_font(
            "other" if style == "Italic" else "same",
            os.path.join(font_samples, f"LiberationSerif-{style}.ttf"),
        )
    key = next(iter(form.widgets))
    form.widgets[key].font = "same"
    calls.clear()

    page = form.pages[0]
    # registered with the public method, which a subclass can override
    assert calls == ["same", "same", "other"]
    # with the names they had, and not embedded again
    assert get_font_resources(page.read()) == get_font_resources(form.read())
    assert count_font_files(page.read()) == 3
    assert page.widgets[key].font == form.widgets[key].font == "/F4"

    # also a font that no field uses
    page.widgets[key].font = "other"
    assert PdfWrapper(page.read()).widgets[key].font == "/F5"


def test_pages_keep_missing_font(font_samples, font_form):
    # a name that isn't a font doesn't become a font of the page
    stream = font_form("Bold", "Regular").read()
    stream = edit_pdf(
        stream,
        lambda pdf: pdf.pages[0].Annots[1].__setattr__("DA", String("/F9 9 Tf")),
    )
    page = PdfWrapper(stream).pages[0]

    assert get_font_resources(page.read()) == {"/F1": "LiberationSerif-Bold"}
    assert get_used_fonts(page.read()) == ["Bold", None]

    form = PdfWrapper(set_default_appearance(text_fields(["a"]), "a", "/F9 9 Tf"))
    form.register_font("x", os.path.join(font_samples, "LiberationSerif-Bold.ttf"))
    assert get_used_fonts(form.pages[0].read()) == [None]


def test_pages_keep_document_default(sample_template_with_full_key):
    form = PdfWrapper(sample_template_with_full_key, use_full_widget_name=True)
    for page in form.pages:
        for key, widget in page.widgets.items():
            for each in ("font", "font_size", "font_color"):
                expected = getattr(form.widgets[key], each, None)
                assert getattr(widget, each, None) == expected


def test_pages_keep_font_of_document_default(font_form):
    def change(pdf):
        pdf.Root.AcroForm.DA = String("/F2 9 Tf")
        del pdf.pages[0].Annots[0].DA

    form = PdfWrapper(edit_pdf(font_form("Bold", "Regular").read(), change))

    assert get_used_fonts(form.pages[0].read()) == ["Regular", "Regular"]


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (Fields.TextField("field", 1, 100, 100), {"/F1"}),
        (Fields.DropdownField("field", 1, 100, 100, options=["a", "b"]), {"/F1"}),
        (Fields.ImageField("field", 1, 100, 100), {"/F1"}),
        # these don't show text
        (Fields.CheckBoxField("field", 1, 100, 100), set()),
        (Fields.RadioGroup("field", 1, [100, 150], [100, 100]), set()),
        (Fields.SignatureField("field", 1, 100, 100), set()),
    ],
)
def test_pages_keep_font_of_document_default_for_text(font_samples, field, expected):
    # the second page's field uses the document default
    def change(pdf):
        pdf.Root.AcroForm.DA = String("/F1 12 Tf 0 g")
        for annot in (annot for page in pdf.pages for annot in page.Annots):
            if "/DA" in annot:
                del annot.DA

    form = PdfWrapper(BlankPage() * 2).bulk_create_fields(
        [field, Fields.TextField("text", 2, 100, 100)]
    )
    path = os.path.join(font_samples, "LiberationSerif-Bold.ttf")
    form = PdfWrapper(edit_pdf(form.register_font("Bold", path).read(), change))

    first, second = form.pages
    assert set(get_font_resources(first.read())) == expected
    assert set(get_font_resources(second.read())) == {"/F1"}
    assert count_font_files(first.read()) == len(expected)


@pytest.mark.parametrize("merged", [False, True])
def test_pages_exclude_font_of_checkbox(font_samples, merged):
    # the text field uses the document default, and the checkbox has none
    def change(pdf):
        pdf.Root.AcroForm.DA = String("/F1 12 Tf 0 g")
        for page in pdf.pages:
            if "/DA" in page.Annots[0]:
                del page.Annots[0].DA

    form = PdfWrapper(BlankPage() * 2).bulk_create_fields(
        [
            Fields.CheckBoxField("check", 1, 100, 100),
            Fields.TextField("text", 2, 100, 100),
        ]
    )
    path = os.path.join(font_samples, "LiberationSerif-Bold.ttf")
    stream = form.register_font("Bold", path).fill({"check": True}).read()
    stream = edit_pdf(stream, change)
    if merged:
        # merging gives the checkbox the document default as its own /DA
        stream = (
            PdfArray([PdfWrapper(stream), PdfWrapper(BlankPage())]).merge().pdf.read()
        )
        with Pdf.open(BytesIO(stream)) as pdf:
            assert str(pdf.pages[0].Annots[0].DA) == "/F1 12 Tf 0 g"

    pages = PdfWrapper(stream).pages
    assert get_font_resources(pages[0].read()) == {}
    assert count_font_files(pages[0].read()) == 0
    assert get_font_resources(pages[1].read()) == {"/F1": "LiberationSerif-Bold"}


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        # a checkbox with one appearance and no state, a radio button below
        # its group, and a signature
        ({"FT": Name.Btn}, set()),
        ({"Parent": {"FT": Name.Btn, "Ff": 1 << 15}}, set()),
        ({"FT": Name.Sig}, set()),
        # a pushbutton, and a field whose flags can't be read
        ({"FT": Name.Btn, "Ff": 1 << 16}, {"/F1"}),
        ({"FT": Name.Btn, "Ff": String("1")}, {"/F1"}),
        # a field whose type can't be read, which can't get a /DA either
        ({"Parent": "cycle"}, set()),
    ],
)
def test_pages_find_fields_without_text(font_samples, field, expected):
    # the first page's widget uses the document default, as the second page's
    # text field does
    def change(pdf):
        pdf.Root.AcroForm.DA = String("/F1 12 Tf 0 g")
        del pdf.pages[1].Annots[0].DA
        widget = pdf.pages[0].Annots[0]
        for key in ("/DA", "/AS", "/FT", "/Ff", "/V", "/T"):
            if key in widget:
                del widget[key]
        widget.AP = Dictionary(N=pdf.make_stream(b""))
        for key, value in field.items():
            if key != "Parent":
                widget[Name(f"/{key}")] = value
            elif value == "cycle":
                widget.Parent = pdf.make_indirect(Dictionary(T=String("cycle")))
                widget.Parent.Parent = widget.Parent
            else:
                widget.Parent = pdf.make_indirect(
                    Dictionary(T=String("group"), **value)
                )
        if "/Parent" in widget:
            pdf.Root.AcroForm.Fields[0] = widget.Parent
        else:
            widget.T = String("widget")

    form = PdfWrapper(BlankPage() * 2).bulk_create_fields(
        [Fields.TextField("first", 1, 100, 100), Fields.TextField("text", 2, 100, 100)]
    )
    path = os.path.join(font_samples, "LiberationSerif-Bold.ttf")
    form = PdfWrapper(edit_pdf(form.register_font("Bold", path).read(), change))

    pages = form.pages
    assert set(get_font_resources(pages[0].read())) == expected
    assert get_font_resources(pages[1].read()) == {"/F1": "LiberationSerif-Bold"}


def test_pages_exclude_overridden_font(font_form):
    # both fields are below one that sets /F2, which the first one overrides
    def change(pdf):
        first, second = pdf.pages[0].Annots[0], pdf.pages[1].Annots[0]
        parent = pdf.make_indirect(
            Dictionary(
                T=String("parent"),
                DA=String("/F2 12 Tf 0 g"),
                Kids=Array([first, second]),
            )
        )
        for widget in (first, second):
            widget.Parent = parent
        del second.DA
        pdf.Root.AcroForm.Fields = Array([parent])

    merged = PdfArray(map(font_form, STYLES[:2])).merge().pdf
    form = PdfWrapper(edit_pdf(merged.read(), change))

    first, second = form.pages
    assert get_font_resources(first.read()) == {"/F1": "LiberationSerif-Regular"}
    assert get_used_fonts(first.read()) == ["Regular"]
    assert get_font_resources(second.read()) == {"/F2": "LiberationSerif-Bold"}


def test_pages_keep_fonts_with_parent_cycle(font_form):
    # the first field's /Parent has a cycle and no /DA
    def change(pdf):
        widget = pdf.pages[0].Annots[0]
        del widget.DA
        widget.Parent = pdf.make_indirect(Dictionary(T=String("parent")))
        widget.Parent.Parent = widget.Parent

    form = PdfWrapper(edit_pdf(font_form("Bold", "Regular").read(), change))

    assert get_font_resources(form.pages[0].read()) == {
        "/F2": "LiberationSerif-Regular"
    }


def test_pages_keep_font_of_text_annotation(pages_form):
    def change(pdf):
        pdf.pages[0].Annots.append(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.FreeText,
                Rect=Array([10, 10, 90, 30]),
                DA=String("/F3 12 Tf"),
            )
        )

    page = PdfWrapper(edit_pdf(pages_form.read(), change)).pages[0]

    assert get_used_fonts(page.read()) == ["Regular", "Italic"]


def test_pages_keep_fonts_with_names_of_same_text(font_form):
    # two fonts whose names pypdf reads as the same text
    stream = with_names_of_same_text(font_form("Regular", "Bold").read())
    page = PdfWrapper(stream).pages[0]

    assert get_used_fonts(page.read()) == ["Regular", "Bold"]


def test_pages_add_font_metrics(font_form):
    form = font_form("Bold", reopen=False)
    form.need_appearances = True

    page = PdfReader(BytesIO(form.pages[0].read()))
    expected = font_form("Bold", reopen=False, need_appearances=True).read()
    expected = PdfReader(BytesIO(expected)).root_object[AcroForm][DR][Font]["/F1"]
    font = page.root_object[AcroForm][DR][Font]["/F1"]
    assert font[Widths] == expected[Widths]
    assert set(font[FontDescriptor]) == set(expected[FontDescriptor])


def test_pages_of_merged_pdf_add_font_metrics(font_form):
    # a page doesn't keep a font that needs metrics, which only another page uses
    merged = PdfArray(font_form(each, reopen=False) for each in STYLES).merge().pdf
    merged.need_appearances = True

    for page, style in zip(merged.pages, STYLES, strict=True):
        assert get_used_fonts(page.read()) == [style]


def test_pages_without_fonts():
    # no form is added to a page without fields
    page = PdfWrapper(text_fields([])).pages[0]

    with Pdf.open(BytesIO(page.read())) as pdf:
        assert "/AcroForm" not in pdf.Root


def test_pages_reject_font_that_refers_to_other_page(pages_form):
    def change(pdf):
        pdf.pages[1].Secret = String("SECRET_PAGE_2")
        pdf.Root.AcroForm.DR.Font.F1.Page = pdf.pages[1].obj

    form = PdfWrapper(edit_pdf(pages_form.read(), change))

    with pytest.raises(UnsupportedFeatureError) as error:
        form.pages  # noqa: B018 # pylint: disable=W0104

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value).startswith(
        "Cannot copy page 1: /AcroForm/DR/Font/F1/Page refers"
    )


def test_pages_ignore_unused_font_that_refers_to_other_page(pages_form):
    # the pages use /F1, /F2, and /F3
    def change(pdf):
        pdf.pages[1].Secret = String("SECRET_PAGE_2")
        pdf.Root.AcroForm.DR.Font.F9 = pdf.make_indirect(
            Dictionary(Type=Name.Font, BaseFont=Name("/Courier"), Page=pdf.pages[1].obj)
        )

    page = PdfWrapper(edit_pdf(pages_form.read(), change)).pages[0]

    assert get_retained_content(page.read(), ["SECRET_PAGE_2", "Courier"]) == set()
