# -*- coding: utf-8 -*-

import itertools

import pytest

from tests.support.corpus import load_manifest
from tests.support.sequences import OPERATIONS, run_walk

# together, the walks have every operation followed by every operation,
# itself included, exactly once
WALKS = [
    ("fill", "reopen", "reopen", "remove", "reopen", "extract", "reopen", "merge"),
    ("merge", "reopen", "rename", "reopen", "restyle", "reopen", "fill", "remove"),
    ("remove", "remove", "extract", "remove", "merge", "remove", "rename", "remove"),
    ("remove", "restyle", "remove", "fill", "extract", "extract", "merge", "extract"),
    ("extract", "rename", "extract", "restyle", "extract", "fill", "merge", "merge"),
    ("merge", "rename", "merge", "restyle", "merge", "fill", "rename", "rename"),
    ("rename", "restyle", "rename", "fill", "restyle", "restyle", "fill", "fill"),
]

# the walks, by sample and number, that fail because of a defect, with its issue
KNOWN_DEFECTS = {
    # filling a checkbox leaves its parent field's /V as it was
    **{("sample_template_sejda.pdf", index): "PPF-2234" for index in (1, 2, 4, 6, 7)},
    **{
        ("paragraph/sample_template_sejda_complex.pdf", index): "PPF-2234"
        for index in (1, 2, 4, 6, 7)
    },
}

# samples with a walk that takes several seconds
SLOW = {
    "multi_language/zh_cn/zh_cn.pdf",
    "sample_template_sejda.pdf",
    "sample_template_with_full_key.pdf",
    "scenario/existed/ds11_pdf.pdf",
}

SAMPLES = load_manifest()["samples"]

# samples with a named hierarchy also run with full names
CASES = [
    pytest.param(
        sample,
        walk,
        full_names,
        id=f"{sample['path']}-{index}{'-full' if full_names else ''}",
        marks=[
            *([pytest.mark.slow] if sample["path"] in SLOW else []),
            *(
                [
                    pytest.mark.xfail(
                        strict=True, reason=KNOWN_DEFECTS[sample["path"], index]
                    )
                ]
                if (sample["path"], index) in KNOWN_DEFECTS
                else []
            ),
        ],
    )
    for sample in SAMPLES
    for full_names in (
        (False, True) if "named hierarchy" in sample["features"] else (False,)
    )
    for index, walk in enumerate(WALKS, 1)
]


def test_walks_cover_every_pair():
    pairs = [pair for walk in WALKS for pair in itertools.pairwise(walk)]

    assert sorted(pairs) == sorted(itertools.product(OPERATIONS, repeat=2))


def test_known_defects_name_samples():
    paths = {sample["path"] for sample in SAMPLES}

    assert {path for path, _ in KNOWN_DEFECTS} <= paths
    assert paths >= SLOW


@pytest.mark.parametrize(("sample", "walk", "full_names"), CASES)
def test_sequence(sample, walk, full_names):
    run_walk(sample, walk, full_names)
