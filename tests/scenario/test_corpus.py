# -*- coding: utf-8 -*-

import json
import os

import pytest

from PyPDFForm import PdfWrapper
from PyPDFForm.lib.errors import UnsupportedFeatureError
from tests.support.corpus import (
    SAMPLES as SAMPLE_DIRECTORY,
)
from tests.support.corpus import (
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
        f"corpus/{name}"
        for name in sorted(os.listdir(os.path.join(SAMPLE_DIRECTORY, "corpus")))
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
                pages[page]  # noqa: B018
        else:
            assert pages[page].read()
