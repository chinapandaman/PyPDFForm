import os
import pickle
from copy import copy, deepcopy
from io import BytesIO

import pytest
from pikepdf import Pdf
from pypdf import PdfReader
from pypdf.generic import DictionaryObject, NameObject, StreamObject

from PyPDFForm import CacheControl, PdfWrapper
from PyPDFForm._lib.operations.template import (
    count_widget_occurrences,
    get_widget_positions,
)
from PyPDFForm._lib.pdf.fields.graph import FieldGraph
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
    assert (form.widgets[key].page_number, form.widgets[key].y) == (2, 580)
    assert form.data[key] == "2026-12-11"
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


@pytest.mark.parametrize(("full_names", "unnamed"), [(False, None), (True, "")])
def test_inspection_defers_document_graph(full_names, unnamed):
    stream = write_inline_form(
        lambda add: (
            [
                text_widget("same", "first"),
                text_widget("note", Subtype=NameObject("/Text")),
                text_widget("same", FT=NameObject("/Unknown")),
                text_widget(value="unnamed"),
                text_widget("same", "last"),
            ],
            [add(text_widget("catalog"))],
        )
    )
    CacheControl.clear()
    form = PdfWrapper(stream, use_full_widget_name=full_names)
    assert "_field_graph" not in vars(form)
    graph = field_graph(form)
    assert [w.annotation_index for w in graph.widgets] == [0, 2, 3, 4]
    assert form.data == {"same": "last", unnamed: "unnamed"}
    assert get_widget_positions(stream, full_names) == {"same": (1, 2), unnamed: (1, 1)}
    assert count_widget_occurrences(stream) == {"same": 2, None: 1}

    other = PdfWrapper(stream, use_full_widget_name=full_names)
    assert "_field_graph" not in vars(other)
    assert other.data == form.data
    assert other.widgets["same"] is not form.widgets["same"]
    assert field_graph(other) is not graph


def test_inspection_without_caching_defers_document_graph(template_stream):
    CacheControl.disable()
    try:
        form = PdfWrapper(template_stream)
        assert "test" in form.data
        assert "_field_graph" not in vars(form)
        assert field_graph(form).widgets
    finally:
        CacheControl.enable()


def test_copied_wrappers_rebuild_graph(template_stream):
    form = PdfWrapper(template_stream)
    original = field_graph(form)
    for other in (copy(form), deepcopy(form), pickle.loads(pickle.dumps(form))):
        assert "_field_graph" not in vars(other)
        graph = field_graph(other)
        assert graph is not original
        assert graph.widgets[0].widget is not original.widgets[0].widget
        assert all(graph.nodes[id(node.obj)] is node for node in graph.nodes.values())
        assert other.data == form.data
    assert field_graph(form) is original


def test_copy_preserves_subclass_slots(template_stream):
    class Slotted(PdfWrapper):
        __slots__ = ("extra",)

    form = Slotted(template_stream)
    form.extra = "ready"
    original = field_graph(form)
    other = deepcopy(form)
    assert other.extra == "ready"
    assert field_graph(other) is not original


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
    last = graph.last_in_lineage(node)
    assert last is graph.nodes[node.parent]
    assert last.parent == id(node.obj)
    with pytest.raises(ValueError, match="cycle"):
        graph.inherited(node, "/Ff")


def test_no_document():
    form = PdfWrapper()
    graph = field_graph(form)
    assert not graph.nodes
    assert not graph.widgets
    assert not graph.roots
    assert not PdfWrapper(form.fill({}).read()).widgets


@pytest.mark.parametrize("owner", ["outer", "/AcroForm"])
@pytest.mark.parametrize(("key", "default"), [("/DA", "/Helv 12 Tf 0 g"), ("/Q", 1)])
def test_inherited_source_and_target(template_stream, owner, key, default):
    stream = nest_fields(template_stream, {owner: default}, key)
    reader = PdfReader(BytesIO(stream))
    graph = FieldGraph.discover(reader)
    node = next(w.widget for w in graph.widgets if w.widget.short_key == "test")
    entry = graph.inherited(node, key)
    assert entry.value == default
    assert entry.target is node.obj
    if key == "/Q":
        alignment = PdfWrapper(stream).widgets["test"].alignment
        if owner == "/AcroForm":
            assert alignment is None
        else:
            assert alignment == default
    if owner == "/AcroForm":
        assert entry.source is reader.root_object["/AcroForm"]
    else:
        assert entry.source is node.obj["/Parent"]["/Parent"]


def test_malformed_appearance_preserves_inherited_value(
    template_stream, assert_valid_appearances
):
    with Pdf.open(BytesIO(checkbox_field(template_stream, ["/Yes"], "/Yes"))) as pdf:
        widget = pdf.Root.AcroForm.Fields[-1].Kids[0]
        appearance = pdf.make_stream(b"")
        appearance.N = widget.AP.N
        widget.AP = appearance
        stream = save(pdf)
        graph = FieldGraph.from_stream(stream)

    check = next(w for w in graph.widgets if w.widget.short_key == "check")
    assert isinstance(check.appearance, StreamObject)
    states = check.appearance["/N"]
    assert isinstance(states, DictionaryObject)
    assert "/Yes" in states
    assert check.state == "/Yes"
    entry = graph.inherited(check.widget, "/V")
    assert entry.source is check.field.obj
    assert entry.value == check.state

    form = PdfWrapper(stream)
    assert form.data["check"] is True
    output = form.read()
    assert PdfWrapper(output).data["check"] is True
    assert_valid_appearances(output)
    with Pdf.open(BytesIO(output)) as pdf:
        widget = next(
            annot
            for page in pdf.pages
            for annot in page.Annots
            if "/Parent" in annot and annot.Parent.T == "check"
        )
        assert widget.Parent.V == widget.AS == "/Yes"
        assert "/Yes" in widget.AP.N
