import json
import os
from collections import defaultdict
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader

from PyPDFForm import PdfWrapper
from PyPDFForm._lib.core.errors import UnsupportedFeatureError
from PyPDFForm._lib.operations.template import get_keyed_widgets
from PyPDFForm._lib.pdf.fields.graph import FieldGraph
from PyPDFForm._lib.pdf.fields.keys import get_widget_key
from PyPDFForm._lib.pdf.fields.types import get_widget_type
from PyPDFForm._lib.pdf.form_fonts import load_form
from tests.support.corpus import (
    SYNTHETIC_SAMPLES,
    features,
    load_manifest,
    opens_as_owner,
    read_sample,
    sample_path,
)
from tests.support.sequences import Model, assert_reads

MANIFEST = load_manifest()
SAMPLES = [pytest.param(sample, id=sample["path"]) for sample in MANIFEST["samples"]]
WITH_OWNER_PASSWORD = [
    pytest.param(sample, id=sample["path"])
    for sample in MANIFEST["samples"]
    if "owner_password" in sample
]


def test_manifest_lists_corpus():
    paths = [sample["path"] for sample in MANIFEST["samples"]]
    synthetic = [
        sample["path"]
        for sample in MANIFEST["samples"]
        if sample["source"] == "synthetic"
    ]

    assert paths == sorted(set(paths))
    assert all(os.path.isfile(sample_path(sample)) for sample in MANIFEST["samples"])
    assert all(
        sample["source"] in MANIFEST["sources"] for sample in MANIFEST["samples"]
    )
    assert synthetic == [
        f"corpus/{name}" for name in sorted(os.listdir(SYNTHETIC_SAMPLES))
    ]


@pytest.mark.parametrize("sample", SAMPLES)
def test_manifest_is_current(sample):
    read = json.loads(json.dumps(read_sample(sample_path(sample))))

    assert read == sample["read"]
    assert features(read) == sample["features"]


@pytest.mark.parametrize("sample", WITH_OWNER_PASSWORD)
def test_owner_password_opens_sample(sample):
    assert sample["read"]["encryption"] is not None
    assert opens_as_owner(sample_path(sample), sample["owner_password"])


@pytest.mark.parametrize("full_names", [False, True])
@pytest.mark.parametrize("sample", SAMPLES)
def test_reads_recorded_fields(sample, full_names):
    pdf = PdfWrapper(sample_path(sample), use_full_widget_name=full_names)

    assert_reads(pdf, Model(sample["read"], full_names))


@pytest.mark.parametrize("sample", SAMPLES)
def test_extraction_raises_as_recorded(sample):
    pages = PdfWrapper(sample_path(sample)).pages

    for page in range(sample["read"]["pages"]):
        if page in sample["read"]["cross_page_pages"]:
            with pytest.raises(UnsupportedFeatureError):
                _ = pages[page]
        else:
            assert pages[page].read()


@pytest.mark.parametrize("sample", SAMPLES)
def test_field_graph(sample):
    stream, _, _ = load_form(Path(sample_path(sample)).read_bytes())
    reader = PdfReader(BytesIO(stream))
    graph = FieldGraph.discover(reader)
    for node in graph.nodes.values():
        assert node.children == tuple(
            id(kid.get_object()) for kid in node.obj.get("/Kids", [])
        )
        if node.parent is not None:
            assert graph.nodes[node.parent].obj is node.obj["/Parent"]
    roots = (
        reader.root_object["/AcroForm"]["/Fields"]
        if "/AcroForm" in reader.root_object
        else []
    )
    assert [id(root.obj) for root in graph.roots] == [
        id(ref.get_object()) for ref in roots
    ]
    pages = defaultdict(list)
    for occurrence in graph.widgets:
        page = occurrence.page
        widget = occurrence.widget
        assert (
            reader.pages[page - 1]["/Annots"][occurrence.annotation_index].get_object()
            is widget.obj
        )
        pages[widget.full_key].append(page - 1)
    assert pages == {
        field["name"]: field["pages"] for field in sample["read"]["fields"]
    }

    keys = []
    for number, raw_page in enumerate(reader.pages, 1):
        index = 0
        for reference in raw_page.get("/Annots", []):
            annot = reference.get_object()
            if get_widget_type(annot) is not None:
                keys.append(((number, index), annot))
                index += 1
    for full in (False, True):
        assert get_keyed_widgets(graph, full) == [
            (pos, get_widget_key(annot, full)) for pos, annot in keys
        ]
