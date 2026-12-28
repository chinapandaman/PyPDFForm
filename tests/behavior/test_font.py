# https://github.com/chinapandaman/PyPDFForm/issues/1142
# https://github.com/chinapandaman/PyPDFForm/pull/1154

import math
import os
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from fontTools.ttLib import TTFont as FontToolsTTFont
from fontTools.ttLib import TTLibError
from pikepdf import Dictionary, Name, Pdf
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import NameObject
from reportlab.pdfbase.ttfonts import TTFError, TTFont

from PyPDFForm import (
    Fields,
    InvalidInputError,
    PdfWrapper,
    RawElements,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.fonttools import (
    ENCODING_TABLE_SIZE,
    compute_font_glyph_widths,
)
from PyPDFForm._lib.backends.reportlab.fonts import temporary_font_registration
from PyPDFForm._lib.core.pdf_names import DR, AcroForm, Font, FontDescriptor, Widths
from PyPDFForm._lib.operations.font import (
    DEFAULT_ASSUMED_GLYPH_WIDTH,
    get_font_resource_names,
)
from tests.support.builders import (
    blank_pdf,
    damaged_lazy_object,
    page_annotations,
    save,
    set_default_appearance,
)
from tests.support.checks import assert_error_category, count_font_files, font_of_widget

draw_grid_or_none = pytest.mark.parametrize(
    "operation",
    [
        lambda obj: obj.draw([RawElements.RawText("foo", 1, 100, 100)]),
        lambda obj: obj.generate_coordinate_grid(),
        lambda obj: obj,
    ],
    ids=["draw", "generate_coordinate_grid", "none"],
)


def test_draw_and_coordinate_grid_keep_registered_fonts(
    template_stream, sample_font_stream
):
    obj = PdfWrapper(template_stream).register_font("new_font", sample_font_stream)
    with Pdf.open(BytesIO(obj.read())) as pdf:
        fonts = set(pdf.Root.AcroForm.DR.Font.keys())

    for _ in range(2):
        obj.draw([RawElements.RawText("foo", 1, 100, 100, font="new_font")])
        obj.generate_coordinate_grid()
    obj.widgets["test"].font = "new_font"
    obj.fill({"test": "foo"})
    obj.draw([RawElements.RawText("bar", 2, 100, 100, font="new_font")])

    with Pdf.open(BytesIO(obj.read())) as pdf:
        dr_fonts = pdf.Root.AcroForm.DR.Font
        assert set(dr_fonts.keys()) == fonts

        widget = next(each for each in pdf.pages[0].Annots if each.T == "test")
        assert dr_fonts[str(widget.DA).split()[0]].BaseFont == (
            "/LiberationSerif-BoldItalic"
        )
        assert any(
            str(font.BaseFont).endswith("LiberationSerif-BoldItalic")
            for font in pdf.pages[1].Resources.Font.values()
        )


def test_nested_registrations_restore_outer_alias(
    sample_font_stream, font_samples, font_registry
):
    original = dict(font_registry)
    with open(
        os.path.join(font_samples, "LiberationSerif-Regular.ttf"), "rb"
    ) as source:
        regular = source.read()
    with temporary_font_registration([("body", regular)]) as outer:
        outer_state = dict(font_registry)
        with temporary_font_registration(
            [("body", regular), ("body", sample_font_stream)]
        ) as inner:
            assert len(font_registry) == len(outer_state) + 2
            assert inner["body"] not in outer_state
            assert (
                font_registry[inner["body"]].face.name == b"LiberationSerif-BoldItalic"
            )
            assert font_registry[outer["body"]].face.name == b"LiberationSerif-Regular"
        assert font_registry == outer_state
    assert font_registry == original


def test_draw_preserves_existing_font_encoding(sample_font_stream):
    form = PdfWrapper(blank_pdf("1.7"))
    form.draw([RawElements.RawText("original", 1, 100, 100, font="Helvetica")])
    with Pdf.open(BytesIO(form.read())) as pdf:
        pdf.pages[0].Resources.Font.F1.Encoding = Dictionary(
            BaseEncoding=Name.MacRomanEncoding
        )
        form = PdfWrapper(save(pdf)).register_font("body", sample_font_stream)

    for y in (120, 140):
        form.draw([RawElements.RawText("new", 1, 100, y, font="body")])
    with Pdf.open(BytesIO(form.read())) as pdf:
        fonts = pdf.pages[0].Resources.Font
        assert len(fonts) == 3
        assert fonts.F1.Encoding.BaseEncoding == Name.MacRomanEncoding
        assert fonts["/F1-0"].Encoding == Name.WinAnsiEncoding


def test_draw_skips_hashing_unrelated_fonts(template_stream, sample_font_stream):
    # The template uses /F1 for Calibri. ReportLab uses /F1 for Helvetica.
    form = PdfWrapper(template_stream).register_font("body", sample_font_stream)
    with patch("PyPDFForm._lib.backends.pypdf.drawing.get_content_digest") as digest:
        form.draw([RawElements.RawText("first", 1, 100, 100, font="body")])
    digest.assert_not_called()


def test_draw_reuses_only_matching_subsets(template_stream, sample_font_stream):
    form = PdfWrapper(template_stream).register_font("body", sample_font_stream)
    initial = count_font_files(form.read())
    for index, (text, subsets) in enumerate(
        [("first", 1), ("second", 1), ("é", 2), ("è", 3), ("é", 3), ("last", 3)]
    ):
        form.draw([RawElements.RawText(text, 1, 100, 100 + index * 20, font="body")])
        output = form.read()
        assert count_font_files(output) == initial + subsets
    page = PdfReader(BytesIO(form.read())).pages[0]
    assert page.extract_text().splitlines()[-6:] == [
        "first",
        "second",
        "é",
        "è",
        "é",
        "last",
    ]


def test_generated_appearances_share_registered_font(
    template_stream, sample_font_stream, assert_valid_appearances
):
    form = PdfWrapper(template_stream).register_font("body", sample_font_stream)
    initial = count_font_files(form.read())
    form.need_appearances = True
    form.generate_appearance_streams = True
    for text in ("first", "second"):
        for key in ("test", "test_2"):
            form.widgets[key].font = "body"
        form.fill({"test": text, "test_2": text})
        output = form.read()
        assert count_font_files(output) == initial
        assert_valid_appearances(output)
        reopened = PdfWrapper(output)
        with Pdf.open(BytesIO(output)) as pdf:
            for key in ("test", "test_2"):
                assert reopened.widgets[key].value == text
                name = reopened.widgets[key].font
                assert isinstance(name, str)
                font = pdf.Root.AcroForm.DR.Font[name]
                assert font.BaseFont == "/LiberationSerif-BoldItalic"
                widget = next(
                    w for page in pdf.pages for w in page.Annots if w.get("/T") == key
                )
                assert widget.AP.N.Resources.Font[name].objgen == font.objgen


def test_temporary_font_registration_cleans_up_setup_failure(
    sample_font_stream, font_registry
):
    original = dict(font_registry)
    fonts = [("same", sample_font_stream)] * 2 + [("bad", b"invalid font")]
    with pytest.raises(TTFError), temporary_font_registration(fonts):
        pytest.fail("Invalid font setup must fail before entering the context")

    assert font_registry == original


def test_temporary_font_registration_preserves_other_registrations_on_failure(
    sample_font_stream, font_registry
):
    original = dict(font_registry)
    error = RuntimeError("drawing failed")
    external = TTFont("external", BytesIO(sample_font_stream))

    def fail_drawing():
        font_registry["external"] = external
        raise error

    with temporary_font_registration([("same", sample_font_stream)]):
        outer_state = dict(font_registry)
        with (
            pytest.raises(RuntimeError, match="drawing failed") as caught,
            temporary_font_registration([("same", sample_font_stream)] * 2),
        ):
            fail_drawing()

        assert caught.value is error
        assert font_registry == {**outer_state, "external": external}

    assert font_registry == {**original, "external": external}


def test_temporary_font_registration_only_removes_owned_entries(
    sample_font_stream, font_registry
):
    existing = TTFont("existing", BytesIO(sample_font_stream))
    font_registry["existing"] = existing
    original = dict(font_registry)
    with patch("PyPDFForm._lib.backends.reportlab.fonts.uuid4") as uuid:
        uuid.side_effect = [MagicMock(hex="existing"), MagicMock(hex="temporary")]
        with temporary_font_registration([("same", sample_font_stream)]) as mapping:
            assert mapping == {"same": "temporary"}
            assert font_registry["existing"] is existing
            font_registry[mapping["same"]] = existing

    assert font_registry == {**original, "temporary": existing}


@pytest.mark.parametrize("need_appearances", [False, True])
def test_repeated_draws_with_duplicate_font_aliases(
    template_stream, sample_font_stream, font_samples, font_registry, need_appearances
):
    # Initialize ReportLab's lazily loaded built-in fonts before taking a snapshot.
    PdfWrapper(template_stream).draw([RawElements.RawText("Warm up", 1, 100, 100)])
    form = PdfWrapper(template_stream, need_appearances=need_appearances)
    form.register_font("same", os.path.join(font_samples, "LiberationSerif-Italic.ttf"))
    form.register_font("same", sample_font_stream)
    original = dict(font_registry)
    original_fields = set(form.widgets)

    for index in range(3):
        text = f"Font lifecycle {index}"
        form.draw([RawElements.RawText(text, 1, 100, 100 + index * 25, font="same")])
        stream = form.read()
        assert font_registry == original

        reopened = PdfWrapper(stream)
        assert set(reopened.widgets) == original_fields
        assert "LiberationSerif-BoldItalic" in reopened.fonts
        page = PdfReader(BytesIO(stream)).pages[0]
        assert text in page.extract_text()
        assert any(
            font["/BaseFont"].endswith("LiberationSerif-BoldItalic")
            and font["/FontDescriptor"]["/FontFile2"].get_data()
            for font in (
                ref.get_object() for ref in page["/Resources"]["/Font"].values()
            )
        )


def test_compute_font_glyph_widths_with_valid_font(sample_font_stream):
    missing_width = 500.0
    widths = compute_font_glyph_widths(BytesIO(sample_font_stream), missing_width)

    assert isinstance(widths, list)
    assert len(widths) == ENCODING_TABLE_SIZE
    assert all(isinstance(w, float) for w in widths)

    # with this font, not all widths should be equal to missing width
    assert any(
        not math.isclose(w, missing_width, rel_tol=1e-09, abs_tol=1e-09) for w in widths
    )


def test_compute_font_glyph_widths_with_default_missing_width(sample_font_stream):
    widths = compute_font_glyph_widths(
        BytesIO(sample_font_stream), DEFAULT_ASSUMED_GLYPH_WIDTH
    )

    assert isinstance(widths, list)
    assert len(widths) == ENCODING_TABLE_SIZE
    assert all(isinstance(w, float) for w in widths)

    # with this font, not all widths should be equal to missing width
    assert any(w != DEFAULT_ASSUMED_GLYPH_WIDTH for w in widths)


def test_compute_font_widths_raises_for_invalid_ttf():
    broken_stream = BytesIO(b"not a real font")
    with pytest.raises(TTLibError):
        compute_font_glyph_widths(
            broken_stream, missing_width=DEFAULT_ASSUMED_GLYPH_WIDTH
        )


def test_compute_font_glyph_widths_with_missing_tables():
    with patch("PyPDFForm._lib.backends.fonttools.TTFont") as mock_ttfont:
        mock_font = MagicMock()
        mock_font.get.side_effect = lambda table: None
        mock_ttfont.return_value = mock_font

        dummy_stream = BytesIO(b"anything")
        widths = compute_font_glyph_widths(dummy_stream, DEFAULT_ASSUMED_GLYPH_WIDTH)

    assert len(widths) == ENCODING_TABLE_SIZE
    assert all(w == DEFAULT_ASSUMED_GLYPH_WIDTH for w in widths)


def test_pdf_widths_array_has_256_entries(pdf_font_widths_and_missing):
    pdf_widths_array, _ = pdf_font_widths_and_missing
    assert len(pdf_widths_array) == ENCODING_TABLE_SIZE


def test_pdf_widths_match_computed_font_widths(
    pdf_font_widths_and_missing, sample_font_stream
):
    pdf_widths_array, missing_width = pdf_font_widths_and_missing
    computed_widths_array = compute_font_glyph_widths(
        BytesIO(sample_font_stream), missing_width
    )

    assert len(pdf_widths_array) == len(computed_widths_array)

    # Assume that rounding floats to 3 decimal is accurate for most cases
    assert all(
        round(pdf_width, 3) == round(computed_width, 3)
        for pdf_width, computed_width in zip(
            pdf_widths_array, computed_widths_array, strict=True
        )
    )


def test_pdf_widths_use_missing_width_for_unmapped_glyphs(pdf_font_widths_and_missing):
    pdf_widths_array, missing_width = pdf_font_widths_and_missing

    # Assume that rounding floats to 3 decimal is accurate for most cases
    assert round(missing_width, 3) == round(pdf_widths_array[128], 3)
    assert round(missing_width, 3) == round(pdf_widths_array[129], 3)


@pytest.mark.parametrize("need_appearances", [False, True])
@pytest.mark.parametrize(
    ("resource_names", "expected_name"),
    [
        pytest.param([], "/F1", id="no-numbered-resources"),
        pytest.param(["/F1", "/F2"], "/F3", id="consecutive-resources"),
        pytest.param(["/F9"], "/F1", id="unused-first-number"),
        pytest.param(
            ["/FontA", "/FCustom", "/F1", "/F9", "/Other"],
            "/F2",
            id="arbitrary-and-sparse-resources",
        ),
        pytest.param(["/F01", "/F9"], "/F2", id="leading-zero-resource"),
        pytest.param(
            ["/F", "/F+1", "/F-1", "/F 1", "/F1.5", "/F1tail", "/F1\n"],
            "/F1",
            id="non-numeric-suffixes",
        ),
        pytest.param(["/F\u0661", "/F\u00b2"], "/F1", id="non-ascii-digits"),
    ],
)
def test_register_font_preserves_resource_names(
    template_stream,
    sample_font_stream,
    need_appearances,
    resource_names,
    expected_name,
    assert_valid_appearances,
):
    writer = PdfWriter(BytesIO(template_stream))
    fonts = writer.root_object["/AcroForm"]["/DR"]["/Font"]
    original_font = next(iter(fonts.values()))
    for name in resource_names:
        fonts[NameObject(name)] = original_font
    original_fonts = {
        name: (font["/Type"], font["/Subtype"], font["/BaseFont"])
        for name, font in fonts.items()
    }
    with BytesIO() as stream:
        writer.write(stream)
        form = PdfWrapper(stream.getvalue(), need_appearances=need_appearances)

    form.register_font("new_font", sample_font_stream)
    registered_stream = form.read()
    registered = PdfReader(BytesIO(registered_stream))
    registered_fonts = registered.root_object["/AcroForm"]["/DR"]["/Font"]
    assert set(registered_fonts) == set(original_fonts) | {expected_name}
    assert expected_name not in original_fonts
    for name, definition in original_fonts.items():
        font = registered_fonts[name]
        assert (font["/Type"], font["/Subtype"], font["/BaseFont"]) == definition

    new_font = registered_fonts[expected_name]
    assert new_font["/Type"] == "/Font"
    assert new_font["/Subtype"] == "/TrueType"
    assert new_font["/FontDescriptor"]["/FontFile2"].get_data() == sample_font_stream

    reopened = PdfWrapper(registered_stream, generate_appearance_streams=True)
    font_name = new_font["/BaseFont"][1:]
    assert font_name in reopened.fonts
    reopened.widgets["test"].font = font_name
    reopened.fill({"test": "Font regression"})
    filled_stream = reopened.read()
    assert PdfWrapper(filled_stream).widgets["test"].value == "Font regression"

    filled = PdfReader(BytesIO(filled_stream))
    filled_fonts = filled.root_object["/AcroForm"]["/DR"]["/Font"]
    assert set(filled_fonts) == set(registered_fonts)
    for name, definition in original_fonts.items():
        font = filled_fonts[name]
        assert (font["/Type"], font["/Subtype"], font["/BaseFont"]) == definition

    annotation = next(
        annot.get_object()
        for annot in page_annotations(filled.pages[0])
        if annot.get_object().get("/T") == "test"
    )
    assert annotation["/DA"].split()[0] == expected_name
    assert_valid_appearances(filled_stream)
    appearance = annotation["/AP"]["/N"]
    assert f"{expected_name} ".encode() in appearance.get_data()
    assert b"(Font regression) Tj" in appearance.get_data()
    appearance_font = appearance["/Resources"]["/Font"][expected_name]
    assert appearance_font["/BaseFont"] == new_font["/BaseFont"]
    assert (
        appearance_font["/FontDescriptor"]["/FontFile2"].get_data()
        == sample_font_stream
    )


@draw_grid_or_none
def test_registered_font_name_keeps_font_after_refresh(
    template_stream, sample_font_stream, operation
):
    obj = PdfWrapper(template_stream).register_font("Arial", sample_font_stream)
    obj.bulk_create_fields([Fields.TextField(name="foo", page_number=1, x=300, y=300)])
    operation(obj)
    obj.widgets["test"].font = "Arial"
    obj.fill({"test": "foo"})

    font = font_of_widget(PdfReader(BytesIO(obj.read())), "test")
    assert font["/BaseFont"] == "/LiberationSerif-BoldItalic"


@draw_grid_or_none
def test_font_metrics_added_when_need_appearances_enabled_later(
    template_stream, sample_font_stream, operation
):
    obj = PdfWrapper(template_stream).register_font("new_font", sample_font_stream)
    obj.need_appearances = True
    obj.generate_appearance_streams = True
    operation(obj)
    obj.widgets["test"].font = "new_font"
    obj.fill({"test": "foo"})

    expected = PdfReader(
        BytesIO(
            PdfWrapper(template_stream, need_appearances=True)
            .register_font("new_font", sample_font_stream)
            .read()
        )
    )
    expected_fonts = expected.root_object[AcroForm][DR][Font]
    reader = PdfReader(BytesIO(obj.read()))
    font = font_of_widget(reader, "test")
    assert set(reader.root_object[AcroForm][DR][Font]) == set(expected_fonts)
    assert set(font) == set(expected_fonts["/F1"])
    assert set(font[FontDescriptor]) == set(expected_fonts["/F1"][FontDescriptor])
    assert font[Widths] == expected_fonts["/F1"][Widths]


@pytest.mark.parametrize("need_appearances", [False, True])
def test_font_metrics_for_font_named_like_builtin_font(
    template_stream, sample_font_stream, need_appearances
):
    ttf = FontToolsTTFont(BytesIO(sample_font_stream))
    for record in ttf["name"].names:
        if record.nameID == 6:
            record.string = "Helvetica"
    with BytesIO() as stream:
        ttf.save(stream)
        helvetica = stream.getvalue()

    obj = PdfWrapper(template_stream, need_appearances=need_appearances)
    obj.register_font("new_font", helvetica)
    obj.need_appearances = True
    obj.widgets["test"].font = "new_font"
    obj.fill({"test": "foo"})

    expected = PdfReader(
        BytesIO(
            PdfWrapper(template_stream, need_appearances=True)
            .register_font("new_font", sample_font_stream)
            .read()
        )
    )
    expected_font = expected.root_object[AcroForm][DR][Font]["/F1"]
    font = font_of_widget(PdfReader(BytesIO(obj.read())), "test")
    assert font["/BaseFont"] == "/Helvetica"
    assert font[FontDescriptor]["/FontFile2"].get_data() == helvetica
    assert set(font[FontDescriptor]) == set(expected_font[FontDescriptor])
    assert font[Widths] == expected_font[Widths]


FONT_MESSAGE = (
    "{field} property 'font' must be a registered font, a font of the PDF, or "
    "the resource name of a font of the PDF, not {font!r}."
)


@pytest.mark.parametrize(
    ("template", "key", "font"),
    [
        ("template_stream", "test", "/NoSuchFont"),
        ("template_stream", "test", "/My#20Font"),
        ("sample_template_with_dropdown", "dropdown_1", "/Arial"),
    ],
)
def test_reject_font_resource_not_in_pdf(request, template, key, font):
    # a font resource name that the PDF doesn't have, which was written
    obj = PdfWrapper(request.getfixturevalue(template))
    original = obj.widgets[key].font
    output = obj.read()
    obj.widgets[key].font = font

    with pytest.raises(InvalidInputError) as error:
        obj.read()

    assert_error_category(error.value, InvalidInputError, ValueError)
    field = f"{type(obj.widgets[key]).__name__} field '{key}'"
    assert str(error.value) == FONT_MESSAGE.format(field=field, font=font)
    # the change is reverted, as for other changes that can't be applied
    assert obj.widgets[key].font == original
    assert obj.read() == output


@pytest.mark.parametrize("font", ["/Helv", "/ZaDb", "/Arial"])
def test_accept_font_resource_of_pdf(template_stream, font):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].font = font

    assert PdfWrapper(obj.read()).widgets["test"].font == font


def test_accept_font_field_uses(template_stream):
    # a field's own font, which the AcroForm's resources don't have
    obj = PdfWrapper(set_default_appearance(template_stream, "test", "/Own 12 Tf 0 g"))
    obj.widgets["test"].font = "/Own"
    obj.read()
    obj.widgets["test_2"].font = "/Own"

    with pytest.raises(InvalidInputError) as error:
        obj.read()

    assert str(error.value) == FONT_MESSAGE.format(
        field="Text field 'test_2'", font="/Own"
    )


def test_accept_registered_font_with_slash(template_stream, sample_font_stream):
    # found by its name, as the font change finds it
    obj = PdfWrapper(template_stream).register_font("/Alias", sample_font_stream)
    obj.widgets["test"].font = "/Alias"
    font = PdfWrapper(obj.read()).widgets["test"].font

    assert font not in ("/Alias", "/Arial")
    assert font in get_font_resource_names(obj.read())


def test_reject_register_font_arguments(tmp_path, sample_font_stream):
    obj = PdfWrapper()

    with pytest.raises(InvalidInputError) as error:
        obj.register_font(5, sample_font_stream)
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        "register_font argument 'font_name' must be a string, not int."
    )

    with pytest.raises(InvalidInputError) as error:
        obj.register_font("foo", 5)
    assert_error_category(error.value, InvalidInputError, TypeError)

    # a path that can't be opened is the error opening it raised, its cause
    path = str(tmp_path / "missing.ttf")
    with pytest.raises(InvalidInputError) as error:
        obj.register_font("foo", path)
    assert_error_category(error.value, InvalidInputError, OSError)
    assert isinstance(error.value, FileNotFoundError)
    assert isinstance(error.value.__cause__, FileNotFoundError)
    assert str(error.value).startswith("register_font argument 'ttf_file': [Errno 2]")
    assert obj.fonts == []


@pytest.mark.parametrize(
    ("read", "read_type"),
    [
        # a built-in error that didn't name the argument
        (lambda font: font.decode("latin-1"), "str"),
        # registered nothing and returned the wrapper
        (lambda font: None, "NoneType"),
        # registered the font
        (memoryview, "memoryview"),
    ],
    ids=["text", "none", "memoryview"],
)
def test_reject_font_reader_without_bytes(
    template_stream, sample_font_stream, read, read_type
):
    reader = type("Reader", (), {"read": lambda self: read(sample_font_stream)})()
    obj = PdfWrapper(template_stream)
    fonts = obj.fonts

    with pytest.raises(InvalidInputError) as error:
        obj.register_font("foo", reader)

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        f"register_font argument 'ttf_file' must give bytes when read, not {read_type}."
    )
    assert obj.fonts == fonts
    assert obj.read() == PdfWrapper(template_stream).read()


def test_drawing_failure_releases_fonts_and_allows_retry(
    template_stream, sample_font_stream, font_registry
):
    form = PdfWrapper(template_stream).register_font("body", sample_font_stream)
    before = form.read()
    # ReportLab loads built-in fonts lazily on the first drawing.
    PdfWrapper(template_stream).draw([RawElements.RawText("Warm up", 1, 100, 100)])
    registry = dict(font_registry)
    elements = [RawElements.RawText("Retry", 1, 100, 100, font="body")]
    failure = RuntimeError("drawing failed")
    with (
        patch(
            "PyPDFForm._lib.backends.reportlab.drawing.Canvas.save", side_effect=failure
        ),
        pytest.raises(RuntimeError) as caught,
    ):
        form.draw(elements)
    assert caught.value is failure
    assert font_registry == registry
    assert form.read() == before
    form.draw(elements)
    result = form.read()
    assert "Retry" in PdfReader(BytesIO(result)).pages[0].extract_text()
    assert count_font_files(result) == count_font_files(before) + 1
    assert font_registry == registry


@pytest.mark.parametrize(
    "operation",
    [
        lambda form, font: form.fonts,
        lambda form, font: form.register_font("body", font),
    ],
    ids=["fonts", "register_font"],
)
def test_damaged_font_preserves_read_error(operation, sample_font_stream):
    form = PdfWrapper(damaged_lazy_object("font"))
    with pytest.raises(UnsupportedFeatureError) as caught:
        operation(form, sample_font_stream)
    assert isinstance(caught.value, PdfReadError)
    assert type(caught.value.__cause__) is PdfReadError


def test_damaged_font_resources_preserve_read_error():
    stream = damaged_lazy_object("font-resources")
    with pytest.raises(UnsupportedFeatureError) as caught:
        get_font_resource_names(stream)
    assert isinstance(caught.value, PdfReadError)
    assert type(caught.value.__cause__) is PdfReadError
