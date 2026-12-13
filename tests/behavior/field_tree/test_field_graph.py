# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Pdf
from pypdf import PdfReader
from pypdf.generic import NameObject, StreamObject

from PyPDFForm import PdfWrapper
from PyPDFForm.lib.field_graph import FieldGraph
from tests.support.builders import (
    checkbox_field,
    nest_fields,
    save,
    text_widget,
    with_named_parent_cycle,
    write_inline_form,
)
from tests.support.checks import field_graph


def test_document_graph(pdf_samples):
    path = os.path.join(pdf_samples, "corpus", "deep_hierarchy.pdf")
    form = PdfWrapper(path, use_full_widget_name=True)
    key = "applicant.signed_on"
    graph = field_graph(form)
    assert field_graph(form) is graph
    assert field_graph(PdfWrapper(path)) is not graph
    first, second = [w for w in graph.widgets if w.widget.full_key == key]
    assert first.field is second.field
    assert first.widget is not second.widget
    assert (first.page, first.rectangle) == (1, (72, 480, 192, 500))
    assert (second.page, second.rectangle) == (2, (72, 580, 192, 600))
    for occurrence in (first, second):
        assert occurrence.appearance is occurrence.widget.obj["/AP"]
        assert occurrence.widget.parent == id(first.field.obj)
        assert id(occurrence.widget.obj) in first.field.children
        value = graph.inherited(occurrence.widget, "/V")
        assert value.source is first.field.obj
        assert value.value == "2026-12-11"

    form.fill({key: "updated"})
    updated = field_graph(form)
    assert updated is not graph
    assert [
        updated.inherited(w.widget, "/V").value
        for w in updated.widgets
        if w.widget.full_key == key
    ] == ["updated", "updated"]
    assert graph.inherited(first.widget, "/V").value == "2026-12-11"


def test_inline_and_unsupported_fields():
    stream = write_inline_form(
        lambda add: (
            [
                text_widget("same"),
                text_widget("same"),
                text_widget(FT=NameObject("/Unknown")),
            ],
            [add(text_widget("catalog"))],
        )
    )
    graph = FieldGraph.from_stream(stream)
    assert len(graph.nodes) == 4
    assert [root.short_key for root in graph.roots] == ["catalog"]
    first, second, unnamed = graph.widgets
    assert first.field.short_key == second.field.short_key == "same"
    assert first.field is not second.field
    assert first.widget is first.field
    assert unnamed.widget.short_key is None
    assert unnamed.widget.full_key == ""
    assert graph.inherited(unnamed.widget, "/FT").value == "/Unknown"
    assert unnamed.appearance is None
    assert unnamed.state is None


def test_cycle_uses_original_annotation(template_stream):
    reader = PdfReader(BytesIO(with_named_parent_cycle(template_stream, "field")))
    graph = FieldGraph.discover(reader)
    node = graph.widgets[0].widget
    assert node.full_key == "a.test"
    assert graph.nodes[node.parent].parent == id(node.obj)
    with pytest.raises(ValueError, match="cycle"):
        graph.inherited(node, "/Ff")


def test_no_document():
    graph = field_graph(PdfWrapper())
    assert not graph.nodes
    assert not graph.widgets
    assert not graph.roots


@pytest.mark.parametrize("owner", ["outer", "/AcroForm"])
def test_inherited_source_and_target(template_stream, owner):
    default = "/Helv 12 Tf 0 g"
    reader = PdfReader(BytesIO(nest_fields(template_stream, {owner: default})))
    graph = FieldGraph.discover(reader)
    node = next(w.widget for w in graph.widgets if w.widget.short_key == "test")
    entry = graph.inherited(node, "/DA")
    assert entry.value == default
    assert entry.target is node.obj
    if owner == "/AcroForm":
        assert entry.source is reader.root_object["/AcroForm"]
    else:
        assert entry.source is node.obj["/Parent"]["/Parent"]


def test_malformed_appearance_preserves_inherited_value(template_stream):
    with Pdf.open(BytesIO(checkbox_field(template_stream, ["/Yes"], "/Yes"))) as pdf:
        widget = pdf.Root.AcroForm.Fields[-1].Kids[0]
        appearance = pdf.make_stream(b"")
        appearance.N = widget.AP.N
        widget.AP = appearance
        graph = FieldGraph.from_stream(save(pdf))

    check = next(w for w in graph.widgets if w.widget.short_key == "check")
    assert isinstance(check.appearance, StreamObject)
    assert "/Yes" in check.appearance["/N"]
    assert check.state == "/Yes"
    entry = graph.inherited(check.widget, "/V")
    assert entry.source is check.field.obj
    assert entry.value == check.state
