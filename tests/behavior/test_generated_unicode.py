import os
from io import BytesIO
from unicodedata import normalize

import pikepdf
import pytest
from fontTools.ttLib import TTFont

from PyPDFForm import BlankPage, Fields, PdfArray, PdfWrapper
from PyPDFForm._lib.appearance import thai
from tests.support.builders import save
from tests.support.checks import (
    find_widget,
    get_normal_appearance,
    require_normal_appearance,
)


@pytest.mark.parametrize("multiline", [True, False])
def test_registered_unicode_appearance(sample_font_stream, multiline):
    # Two characters can share a glyph but need separate extraction codes.
    ttf = TTFont(BytesIO(sample_font_stream))
    for table in ttf["cmap"].tables:
        if table.isUnicode():
            table.cmap[ord("ก")] = "A"
    font = BytesIO()
    ttf.save(font)
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.register_font("custom", font.getvalue())
    form.bulk_create_fields(
        [
            Fields.TextField(
                "date",
                1,
                50,
                100,
                font="custom",
                width=40,
                height=50,
                font_size=12,
                multiline=multiline,
            )
        ]
    )
    text = "กAก" if multiline else "กAกAกAก"
    output = form.fill({"date": text}).read()
    reopened = PdfWrapper(output, generate_appearance_streams=True).read()
    assert get_normal_appearance(reopened, "date") == get_normal_appearance(
        output, "date"
    )
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        widget = pdf.pages[0].Annots[0]
        assert str(widget.V) == text
        appearance = widget.AP.N
        font_name = str(widget.DA).split()[0]
        composite = appearance.Resources.Font.Uni1
        assert composite.Subtype == "/Type0"
        assert composite.Encoding == "/Identity-H"
        assert b"<0001> <0e01>" in composite.ToUnicode.read_bytes()
        assert b"<0002> <0041>" in composite.ToUnicode.read_bytes()
        descendant = composite.DescendantFonts[0]
        assert (
            descendant.FontDescriptor.objgen
            == pdf.Root.AcroForm.DR.Font[font_name].FontDescriptor.objgen
        )
        assert (
            descendant.CIDToGIDMap.read_bytes()
            == b"\0\0" + ttf.getGlyphID("A").to_bytes(2, "big") * 2
        )
        operators = pikepdf.parse_content_stream(appearance)
        codes = b"".join(bytes(args[0]) for args, op in operators if str(op) == "Tj")
        assert codes == b"".join(b"\0\1" if c == "ก" else b"\0\2" for c in text)
        size = next(args[1] for args, op in operators if str(op) == "Tf")
        if multiline:
            assert size == 12
        else:
            assert 0 < size < 12


@pytest.mark.parametrize("options", [{}, {"need_appearances": True}])
def test_registered_unicode_without_generation(
    template_stream, sample_font_stream, options
):
    form = PdfWrapper(template_stream, **options).register_font(
        "custom", sample_font_stream
    )
    form.widgets["test"].font = "custom"
    output = form.fill({"test": "Ωmega"}).read()
    assert "/AP" not in find_widget(output, "test")


def _unicode_form(font, text):
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.register_font("custom", font)
    form.bulk_create_fields(
        [Fields.TextField("name", 1, 50, 100, font="custom", width=200)]
    )
    return form.fill({"name": text})


@pytest.fixture
def thai_font(font_samples):
    return os.path.join(font_samples, "NotoSansThai-Regular.ttf")


@pytest.mark.parametrize(
    ("text", "variants"),
    [
        ("ก่กี่", {4: ".small"}),
        ("สมศักดิ์", {-1: ".small"}),
        ("สิทธิ์", {-1: ".small"}),
        ("น้ำ", {-2: ".small"}),
        ("ค่ำ", {-2: ".small"}),
        ("ต่ำ", {-2: ".small"}),
        ("เป็น", {2: ".narrow"}),
        ("ปี", {1: ".narrow"}),
        ("เปิด", {2: ".narrow"}),
        ("ป้าย", {1: ".narrow"}),
        ("ฟ้า", {1: ".narrow"}),
        ("ฝั่ง", {1: ".narrow", 2: ".small"}),
        ("ปู่", {2: ".narrow"}),
        ("กตัญญู", {4: ".less"}),
        ("วิญญู", {3: ".less"}),
        ("ฐุ", {0: ".less"}),
        ("10.00 นาฬิกา", {8: ".short"}),
        ("ฬี", {0: ".short"}),
        ("ฬั", {0: ".short"}),
        ("ฬ้", {0: ".short"}),
        ("ฬา", {}),
    ],
)
def test_thai_mark_forms(thai_font, text, variants):
    output = _unicode_form(thai_font, text).read()
    ttf = TTFont(thai_font)
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        normal = pdf.pages[0].Annots[0].AP.N
        font = normal.Resources.Font.Uni1
        mapping = font.DescendantFonts[0].CIDToGIDMap.read_bytes()
        data = next(
            bytes(args[0])
            for args, op in pikepdf.parse_content_stream(normal)
            if str(op) == "Tj"
        )
        codes = [int.from_bytes(data[i : i + 2], "big") for i in range(0, len(data), 2)]
        glyphs = [
            ttf.getGlyphName(int.from_bytes(mapping[2 * c : 2 * c + 2], "big"))
            for c in codes
        ]
        cmap = ttf.getBestCmap()
        assert cmap is not None
        expected = [cmap[ord(c)] for c in text]
        for index, suffix in variants.items():
            expected[index] += suffix
            assert (
                font.ToUnicode.read_bytes().count(f"<{ord(text[index]):04x}>".encode())
                == 2
            )
        assert glyphs == expected
    reopened = PdfWrapper(output, generate_appearance_streams=True).read()
    assert get_normal_appearance(reopened, "name") == get_normal_appearance(
        output, "name"
    )


@pytest.mark.parametrize(
    ("text", "width", "line_lengths"),
    [
        ("น้ำค่ำน้ำค่ำที่นี่น้ำ", 45, [9, 9, 3]),
        # Four footless ญ fit in 43 points at 12 pt, four regular ญ do not.
        ("ญู" * 5, 49, [8, 2]),
    ],
)
def test_thai_multiline(thai_font, text, width, line_lengths):
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.register_font("custom", thai_font)
    form.bulk_create_fields(
        [
            Fields.TextField(
                "name",
                1,
                50,
                100,
                font="custom",
                width=width,
                border_width=1,
                height=100,
                font_size=12,
                multiline=True,
            )
        ]
    )
    output = form.fill({"name": text}).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        normal = pdf.pages[0].Annots[0].AP.N
        lines = [
            bytes(args[0])
            for args, op in pikepdf.parse_content_stream(normal)
            if str(op) == "Tj"
        ]
        assert [len(line) // 2 for line in lines] == line_lengths
        assert lines[-1] == lines[0][: len(lines[-1])]


@pytest.mark.parametrize(
    ("text", "generated"),
    [
        ("שלום", False),
        ("ا", False),
        ("١", False),
        ("कि", False),
        ("한글", True),
        (normalize("NFD", "한글"), False),
        ("\ua960", False),
        ("\ud7b0", False),
    ],
)
def test_layout_with_available_glyphs(sample_font_stream, text, generated):
    font = TTFont(BytesIO(sample_font_stream))
    for table in font["cmap"].tables:
        if table.isUnicode():
            table.cmap.update({ord(c): "A" for c in text})
    data = BytesIO()
    font.save(data)
    widget = find_widget(_unicode_form(data.getvalue(), text).read(), "name")
    assert widget["/V"] == text
    assert ("/AP" in widget) is generated


@pytest.mark.parametrize("first_font", [False, True])
def test_merged_embedded_font(thai_font, sample_font_stream, first_font):
    first = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    if first_font:
        first.register_font("custom", sample_font_stream)
    second = _unicode_form(thai_font, "ที่นี่")
    output = PdfArray([first, second]).merge().pdf.read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        font = pdf.pages[1].Annots[0].AP.N.Resources.Font.Uni1
        assert font.BaseFont == "/NotoSansThai-Regular"


@pytest.mark.parametrize("value", ["กขค", "abc", ""])
def test_replace_unicode_text(thai_font, value):
    output = _unicode_form(thai_font, "สมชาย").read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        old_map = pdf.pages[0].Annots[0].AP.N.Resources.Font.Uni1.ToUnicode.read_bytes()
    for _ in range(2):
        output = (
            PdfWrapper(output, generate_appearance_streams=True)
            .fill({"name": value})
            .read()
        )
        with pikepdf.Pdf.open(BytesIO(output)) as pdf:
            assert all(
                obj.read_bytes() != old_map
                for obj in pdf.objects
                if isinstance(obj, pikepdf.Stream)
            )
            widget = pdf.pages[0].Annots[0]
            assert str(widget.V) == value
            fonts = widget.AP.N.Resources.Font
            assert sum(name.startswith("/Uni") for name in set(fonts.keys())) == (
                value == "กขค"
            )


def test_redraw_stale_unicode_appearance(thai_font):
    with pikepdf.Pdf.open(BytesIO(_unicode_form(thai_font, "สมชาย").read())) as pdf:
        pdf.pages[0].Annots[0].V = "changed"
        stale = save(pdf)
    output = PdfWrapper(stale, generate_appearance_streams=True).read()
    assert b"(changed) Tj" in require_normal_appearance(output, "name")
    assert (
        "/Uni1" not in find_widget(output, "name")["/AP"]["/N"]["/Resources"]["/Font"]
    )


def test_keeps_unicode_font_used_by_decoration(thai_font):
    with pikepdf.Pdf.open(BytesIO(_unicode_form(thai_font, "สมชาย").read())) as pdf:
        normal = pdf.pages[0].Annots[0].AP.N
        normal.write(b"q BT /Uni1 10 Tf <0001> Tj ET Q\n" + normal.read_bytes())
        template = save(pdf)
    output = (
        PdfWrapper(template, generate_appearance_streams=True)
        .fill({"name": "abc"})
        .read()
    )
    assert "/Uni1" in find_widget(output, "name")["/AP"]["/N"]["/Resources"]["/Font"]


@pytest.mark.parametrize(("ascent", "descent"), [(0, 0), (700, 900)])
def test_unusable_unicode_vertical_metrics(thai_font, ascent, descent):
    ttf = TTFont(thai_font)
    ttf["OS/2"].sTypoAscender = ascent
    ttf["OS/2"].sTypoDescender = descent
    data = BytesIO()
    ttf.save(data)
    assert "/AP" not in find_widget(_unicode_form(data.getvalue(), "ก").read(), "name")


def test_missing_glyph_metrics(thai_font):
    ttf = TTFont(thai_font)
    for table in ttf["cmap"].tables:
        if table.isUnicode():
            table.cmap[ord("ก")] = f"glyph{len(ttf.getGlyphOrder()):05d}"
    data = BytesIO()
    ttf.save(data)
    assert "/AP" not in find_widget(_unicode_form(data.getvalue(), "ก").read(), "name")


@pytest.mark.parametrize(("text", "generated"), [("น้ำ", True), ("น้ำ漢", False)])
def test_variants_scanned_after_characters(thai_font, monkeypatch, text, generated):
    # A font without one of the characters is rejected before the text is
    # scanned for Thai variants, which takes a pass over the whole value.
    scanned = []
    glyphs = thai.glyphs

    def recorded(value):
        for each in glyphs(value):
            scanned.append(each)
            yield each

    monkeypatch.setattr(thai, "glyphs", recorded)
    widget = find_widget(_unicode_form(thai_font, text).read(), "name")
    assert ("/AP" in widget) is generated
    assert bool(scanned) is generated


@pytest.mark.parametrize(
    "damage",
    ["subset", "missing", "invalid", "undecodable", "units", "cmap", "head"],
)
def test_unusable_embedded_font(thai_font, damage):
    with pikepdf.Pdf.open(BytesIO(_unicode_form(thai_font, "ก").read())) as pdf:
        widget = pdf.pages[0].Annots[0]
        del widget.AP
        resource = pdf.Root.AcroForm.DR.Font[str(widget.DA).split()[0]]
        descriptor = resource.FontDescriptor
        if damage == "subset":
            resource.BaseFont = pikepdf.Name("/ABCDEF+MyFont")
        elif damage == "missing":
            del descriptor.FontFile2
        elif damage == "invalid":
            descriptor.FontFile2.write(b"broken")
        elif damage == "undecodable":
            descriptor.FontFile2.write(b"broken", filter=pikepdf.Name.FlateDecode)
        elif damage in ("head", "cmap"):
            data = bytearray(descriptor.FontFile2.read_bytes())
            if damage == "head":
                # Increase the head table's declared length by four bytes.
                data[data.index(b"head") + 15] += 4
            else:
                reader = TTFont(BytesIO(data)).reader
                assert reader is not None
                offset = reader.tables["cmap"].offset
                first = int.from_bytes(data[offset + 8 : offset + 12], "big")
                data[offset + first : offset + first + 2] = b"\0\0"
            descriptor.FontFile2.write(bytes(data))
        else:
            ttf = TTFont(thai_font)
            ttf["head"].unitsPerEm = 0
            data = BytesIO()
            ttf.save(data)
            descriptor.FontFile2.write(data.getvalue())
        template = save(pdf)
    output = PdfWrapper(template, generate_appearance_streams=True).read()
    assert "/AP" not in find_widget(output, "name")


@pytest.mark.parametrize("damage", ["unknown", "invalid", "odd", "undecodable"])
def test_unreadable_unicode_appearance_is_kept(thai_font, damage):
    with pikepdf.Pdf.open(BytesIO(_unicode_form(thai_font, "ก").read())) as pdf:
        widget = pdf.pages[0].Annots[0]
        widget.V = ""
        normal = widget.AP.N
        cmap = normal.Resources.Font.Uni1.ToUnicode
        if damage == "unknown":
            cmap.write(b"another format")
        elif damage == "invalid":
            cmap.write(b"<0001> <d800>")
        elif damage == "odd":
            normal.write(normal.read_bytes().replace(b"<0001>", b"<01>"))
        else:
            normal.Filter = pikepdf.Name("/FooDecode")
        template = save(pdf)
    output = PdfWrapper(template, generate_appearance_streams=True).read()
    assert "/Uni1" in find_widget(output, "name")["/AP"]["/N"]["/Resources"]["/Font"]
