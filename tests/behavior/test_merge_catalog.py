# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf
from pypdf import PdfWriter
from pypdf.generic import IndirectObject, NullObject

from PyPDFForm import (
    InvalidOperationError,
    PdfArray,
    PdfWrapper,
    UnsupportedFeatureError,
)
from tests.support.builders import get_field, save, text_fields, with_catalog_extras


@pytest.mark.parametrize("nested", [False, True])
def test_merge_catalog_references(template_stream, nested, assert_catalog_fields):
    source = PdfWrapper(with_catalog_extras(template_stream, hidden_in_group=nested))
    before = source.read()
    merged, names = PdfArray([source] * 3).merge()
    output = merged.read()
    assert source.read() == before
    expected = []
    for suffix in ("", "-1", "-2"):
        expected.extend(
            name + suffix
            for name in ("test", "check", "check_2", "check_3", "submit_button")
        )
        prefix = "group" + suffix + "."
        expected.extend(prefix + name + suffix for name in ("test_2", "test_3"))
        expected.append(
            prefix + "hidden_business_id" if nested else "hidden_business_id" + suffix
        )
    assert_catalog_fields(output, expected)
    with Pdf.open(BytesIO(output)) as pdf:
        form = pdf.Root.AcroForm
        assert len(form.CO) == 9
        for index, suffix in enumerate(("", "-1", "-2")):
            assert "hidden_business_id" not in names[index]
            group = get_field(pdf, "group" + suffix)
            hidden = (
                group.Kids[-1]
                if nested
                else get_field(pdf, "hidden_business_id" + suffix)
            )
            assert hidden.V == "12345"
            for offset, field in enumerate(
                (get_field(pdf, "test" + suffix), group.Kids[0], hidden)
            ):
                assert field.is_indirect
                assert form.CO[3 * index + offset].objgen == field.objgen


def test_merge_catalog_action_and_shared_resource(
    template_stream, assert_page_ownership
):
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        field = get_field(pdf, "hidden_business_id")
        field.AA = Dictionary(
            C=Dictionary(S=Name.ResetForm, Fields=["hidden_business_id", field])
        )
        field.Custom = pdf.pages[1].obj
        pdf.Root.AcroForm.DR.Font.Helv.Custom = pdf.pages[2].obj
        field.Shared = pdf.pages[0].Resources.Font.Shared = (
            pdf.Root.AcroForm.DR.Font.Helv
        )
        source = PdfWrapper(save(pdf))
    merged = PdfArray([source, source]).merge().pdf.read()
    assert_page_ownership(merged)
    with Pdf.open(BytesIO(merged)) as pdf:
        field = get_field(pdf, "hidden_business_id-1")
        assert field.Custom.objgen == pdf.pages[4].obj.objgen
        assert pdf.Root.AcroForm.DR.Font.Helv.Custom.objgen == pdf.pages[2].obj.objgen
        assert field.AA.C.Fields[0] == field.T
        assert field.AA.C.Fields[1].objgen == field.objgen
        for index, suffix in ((0, ""), (3, "-1")):
            field = get_field(pdf, "hidden_business_id" + suffix)
            assert field.Shared.objgen == pdf.pages[index].Resources.Font.Shared.objgen


def test_merge_only_catalog_collision(template_stream):
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        form = pdf.Root.AcroForm
        hidden = get_field(pdf, "hidden_business_id")
        form.Fields = Array([hidden])
        form.CO = Array([hidden])
        del form["/DR"]
        for page in pdf.pages:
            del page.obj["/Annots"]
        source = PdfWrapper(save(pdf))

    inputs = PdfArray([source, source])
    with pytest.raises(InvalidOperationError, match="hidden_business_id"):
        inputs.merge(fail_on_duplicate_names=True)
    merged, names = inputs.merge()
    assert names == [{}, {}]
    with Pdf.open(BytesIO(merged.read())) as pdf:
        form = pdf.Root.AcroForm
        assert [str(field.T) for field in form.Fields] == [
            "hidden_business_id",
            "hidden_business_id-1",
        ]
        assert [field.objgen for field in form.CO] == [
            field.objgen for field in form.Fields
        ]


@pytest.mark.parametrize(
    ("key", "invalid"),
    [
        ("/CO", lambda pdf: Dictionary()),
        ("/CO", lambda pdf: Array([pdf.pages[0].obj])),
        ("/Fields", lambda pdf: Array([*pdf.Root.AcroForm.Fields, "invalid"])),
    ],
)
def test_merge_rejects_invalid_catalog(template_stream, key, invalid):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        pdf.Root.AcroForm[key] = invalid(pdf)
        source = PdfWrapper(save(pdf))
    before = source.read()
    with pytest.raises(
        UnsupportedFeatureError, match=f"^Cannot merge input 1: /AcroForm{key}"
    ):
        PdfArray([source, PdfWrapper(template_stream)]).merge()
    assert source.read() == before


def test_merge_skips_dead_catalog_entries(template_stream, assert_catalog_fields):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        form = pdf.Root.AcroForm
        stale = pdf.make_indirect(Dictionary(FT=Name.Tx, T="deleted_total"))
        form.CO = Array([get_field(pdf, "test_2"), stale, get_field(pdf, "test")])
        writer = PdfWriter(BytesIO(save(pdf)))
    form = writer.root_object["/AcroForm"]
    for key in ("/Fields", "/CO"):
        form[key].insert(1, NullObject())
        form[key].insert(2, IndirectObject(9999, 0, writer))
    with BytesIO() as stream:
        writer.write(stream)
        source = PdfWrapper(stream.getvalue())

    output = PdfArray([source, PdfWrapper(text_fields(["other"]))]).merge().pdf.read()
    assert_catalog_fields(output, [*source.widgets, "other"])
    with Pdf.open(BytesIO(output)) as pdf:
        form = pdf.Root.AcroForm
        assert [field.objgen for field in form.CO] == [
            get_field(pdf, name).objgen for name in ("test_2", "test")
        ]
        assert b"deleted_total" not in output


@pytest.mark.parametrize(
    ("owner", "target", "location"),
    [
        ("page", "form", "input 3, page 2: /Custom"),
        ("page", "tree", "input 3, page 2: /Custom"),
        ("field", "form", r"input 3: /AcroForm/Fields\[6\]/Custom"),
        ("font", "tree", "input 3: /AcroForm/DR/Font/Helv/Custom"),
        ("extension", "tree", "input 3: /Extensions/Custom"),
    ],
)
def test_merge_reports_unsupported_reference(template_stream, owner, target, location):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        form = pdf.Root.AcroForm = pdf.make_indirect(pdf.Root.AcroForm)
        hidden = pdf.make_indirect(Dictionary(FT=Name.Tx, T="hidden"))
        form.Fields.append(hidden)
        pdf.Root.Extensions = Dictionary()
        obj = {
            "page": pdf.pages[1].obj,
            "field": hidden,
            "font": form.DR.Font.Helv,
            "extension": pdf.Root.Extensions,
        }[owner]
        obj.Custom = form if target == "form" else pdf.Root.Pages
        source = PdfWrapper(save(pdf))

    before = source.read()
    inputs = PdfArray([PdfWrapper(text_fields(["other"])), PdfWrapper(), source])
    with pytest.raises(
        UnsupportedFeatureError, match=f"^Cannot merge {location} refers"
    ):
        inputs.merge()
    assert source.read() == before
