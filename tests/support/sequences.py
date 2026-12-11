# -*- coding: utf-8 -*-
"""
Runs sequences of operations on the corpus samples and checks every step.

A `Model` starts from what `pdf_samples/corpus.json` records for a sample and
changes as the User Guide says each operation changes a PDF. After every
step, the wrapper, its reopened output, and what `tests/support/corpus.py`
reads from that output with pikepdf must all agree with the model.
"""

import re

import pytest

from PyPDFForm import PdfArray, PdfWrapper
from PyPDFForm.lib.errors import InvalidOperationError, UnsupportedFeatureValueError
from tests.support.checks import (
    assert_page_ownership,
    assert_valid_appearances,
    assert_widgets_match,
    describe_encryption,
)
from tests.support.corpus import read_sample, sample_path

OPERATIONS = ("fill", "restyle", "rename", "merge", "extract", "remove", "reopen")
# the kinds that PyPDFForm lists in `widgets`; a button without a value isn't
LISTED = ("text", "checkbox", "radio", "dropdown", "signature", "image")
FILLED = ("text", "checkbox", "radio", "dropdown")
# the most fields of each kind that one fill changes
FILLED_PER_KIND = 2
# filled into text fields in turn, so that values in several scripts round trip
TEXTS = ("café", "한국어", "中文", "日本語")
KINDS = {
    "Text": "text",
    "Checkbox": "checkbox",
    "Radio": "radio",
    "Dropdown": "dropdown",
    "Signature": "signature",
    "Image": "image",
}
# a key that no sample has, which removal ignores
MISSING_KEY = "no field has this name"
# filling a checkbox whose widget has no name writes the widget's /V and
# leaves its parent field's /V as it was
STALE_CHECKBOX = "PPF-2234"


def _rotate(items, step):
    # the items, starting at a different one for each step
    if not items:
        return []
    start = step % len(items)
    return items[start:] + items[:start]


def _rgb(color):
    # how PyPDFForm reads a /DA color: gray and CMYK, converted as ISO 32000-1
    # does, as RGB
    if color is None:
        return None
    if len(color) == 1:
        return [color[0]] * 3
    if len(color) == 4:
        cyan, magenta, yellow, black = color
        return [1 - min(1, each + black) for each in (cyan, magenta, yellow)]
    return list(color)


def _renamed_from(new, old):
    # a merge renames a duplicate name, or a part between periods of one, by
    # adding "-1", "-2", and so on
    new_parts, old_parts = new.split("."), old.split(".")
    return len(new_parts) == len(old_parts) and all(
        each == part or re.fullmatch(re.escape(part) + r"-\d+", each)
        for each, part in zip(new_parts, old_parts, strict=True)
    )


class Model:
    """What a sample should contain after each operation of a sequence."""

    def __init__(self, read, full_names):
        super().__init__()
        self.full_names = full_names
        self.pages = [[dict(annot) for annot in page] for page in read["annotations"]]
        self.fields = [dict(field) for field in read["fields"]]
        for field in self.fields:
            if field.get("parent_holds_value"):
                # the parent's /V, which a fill doesn't change (PPF-2234)
                field["stale"] = field["value"]
        # the output keeps the encryption, as the User Guide's "Open
        # encrypted PDFs" says
        self.encryption = read["encryption"]
        # the known defects that changed what a step should give
        self.defects = set()
        # writing lists the field of every widget on a page and never removes
        # a listed field, as `sync_acroform_fields` says, except that a field
        # listed as a copy of an inline field on a page becomes that field, as
        # E3-02 recorded
        names = {field["name"] for field in self.fields}
        self.without_widgets = [
            name for name in read["catalog"]["without_widgets"] if name not in names
        ]
        self.unlisted_widgets = 0
        self.cross_pages = list(read["cross_page_pages"])

    def key(self, field):
        return field["name"] if self.full_names else field["key"]

    def groups(self):
        # the fields of each key that PyPDFForm lists
        groups = {}
        for field in self.fields:
            if field["kind"] in LISTED:
                groups.setdefault(self.key(field), []).append(field)
        return groups

    def single(self, kinds=LISTED):
        # the keys of one field each, sorted, so a step always picks the same
        return sorted(
            key
            for key, fields in self.groups().items()
            if len(fields) == 1 and fields[0]["kind"] in kinds
        )

    def field(self, key):
        (field,) = self.groups()[key]
        return field

    def extractable(self):
        # the pages with fields that can be taken, or else every page that
        # can; a page that acts on another page's fields can't
        pages = [
            page for page in range(len(self.pages)) if page not in self.cross_pages
        ]
        with_fields = {
            page
            for field in self.fields
            if field["kind"] in LISTED
            for page in field["pages"]
        }
        return [page for page in pages if page in with_fields] or pages

    def extract(self, page):
        # the page on its own: fields keep only its widgets, and links to
        # other pages are removed, as the User Guide's "Extract pages" says;
        # fields without a widget are left out
        fields = []
        for field in self.fields:
            kept = [index for index, each in enumerate(field["pages"]) if each == page]
            if not kept:
                continue
            field = dict(field)
            if field["kind"] == "radio" and field["value"] is not None:
                value = field["value"]
                field["value"] = kept.index(value) if value in kept else None
            field["pages"] = [0] * len(kept)
            field["hidden"] = [field["hidden"][index] for index in kept]
            if "on" in field:
                field["on"] = [field["on"][index] for index in kept]
            fields.append(field)
        self.fields = fields
        self.pages = [
            [
                {
                    **annot,
                    "destination_page": None
                    if annot["destination_page"] is None
                    else 0,
                }
                for annot in self.pages[page]
                if annot["destination_page"] in (None, page)
            ]
        ]
        self.without_widgets = []
        self.unlisted_widgets = 0
        self.cross_pages = []
        return self

    def merge(self, other, renamed):
        # the other PDF's pages after these, with its fields renamed as the
        # merge says; merging can drop fields without a widget, as the User
        # Guide's "Merge PDFs" says
        offset = len(self.pages)
        for field in other.fields:
            if field["kind"] not in LISTED:
                # the merge doesn't say the new name of a field that
                # PyPDFForm doesn't list, so `assert_output` skips it
                continue
            field = dict(field)
            new = renamed[other.key(field)]
            if self.full_names:
                field["name"] = new
                field["key"] = new.rsplit(".", 1)[-1]
            else:
                field["name"] = None
                field["key"] = new
            field["pages"] = [page + offset for page in field["pages"]]
            self.fields.append(field)
        # encrypted like the first encrypted input, as "Merge PDFs" says
        self.encryption = self.encryption or other.encryption
        for page in other.pages:
            self.pages.append(
                [
                    {
                        **annot,
                        "destination_page": None
                        if annot["destination_page"] is None
                        else annot["destination_page"] + offset,
                    }
                    for annot in page
                ]
            )
        self.without_widgets = []
        self.unlisted_widgets = 0


def _project(field):
    # what is compared of a field read from a PDF; a known defect keeps the
    # stale value where the reader finds it
    return (
        field["kind"],
        field["stale"] if "stale" in field else field["value"],
        field["pages"],
        field["hidden"],
        field.get("max_length"),
        field.get("font_size"),
        _rgb(field.get("font_color")),
        field.get("base_font"),
        field.get("options"),
        field.get("on"),
    )


def _by_key(fields, key):
    groups = {}
    for field in fields:
        groups.setdefault(key(field), []).append(_project(field))
    return {name: sorted(each, key=repr) for name, each in groups.items()}


def assert_output(read, model):
    # what pikepdf reads from the output is what the model says
    assert read["encryption"] == model.encryption
    assert read["pages"] == len(model.pages)
    assert read["annotations"] == model.pages
    assert read["catalog"] == {
        "without_widgets": sorted(model.without_widgets),
        "unlisted_widgets": model.unlisted_widgets,
    }
    key = (
        (lambda field: field["name"])
        if model.full_names
        else (lambda field: field["key"])
    )
    expected = _by_key(model.fields, model.key)
    actual = _by_key(
        [
            field
            for field in read["fields"]
            if field["kind"] in LISTED or key(field) in expected
        ],
        key,
    )
    assert actual == expected


def assert_reads(pdf, model):
    # what a wrapper reads is what the model says
    groups = model.groups()
    assert sorted(pdf.widgets, key=str) == sorted(groups, key=str)
    data = pdf.data
    for key in model.single():
        field = model.field(key)
        widget = pdf.widgets[key]
        assert KINDS[type(widget).__name__] == field["kind"], key
        value = data[key]
        expected = field["value"]
        if field["kind"] == "checkbox":
            # an unchecked checkbox reads None, filled with False or not
            value, expected = value or None, expected or None
        assert isinstance(value, bool) == isinstance(expected, bool), key
        assert value == expected, key
        assert bool(widget.hidden) == field["hidden"][0], key
        if field["kind"] == "text":
            assert widget.max_length == field["max_length"], key
            if field["font_size"] is not None:
                assert widget.font_size == pytest.approx(field["font_size"]), key
            if field["font_color"] is not None:
                assert list(widget.font_color) == pytest.approx(
                    _rgb(field["font_color"])
                ), key
        if field["kind"] == "radio":
            assert widget.number_of_options == len(field["pages"]), key
        if field["kind"] == "dropdown":
            assert len(widget.choices or ()) == field["options"], key


def held_invariants(path):
    # the shared assertions that the sample passes, which no step may break
    with open(path, "rb") as f:
        stream = f.read()
    held = []
    for check in (assert_valid_appearances, assert_page_ownership):
        try:
            check(stream)
        except AssertionError:
            continue
        held.append(check)
    return held


def check(pdf, model, invariants, owner):
    stream = pdf.read()
    reopened = PdfWrapper(stream, use_full_widget_name=model.full_names)
    for wrapper in (pdf, reopened):
        assert_reads(wrapper, model)
    assert_widgets_match(pdf, reopened)
    assert_output(read_sample(stream), model)
    if model.encryption is not None:
        # the same owner password opens the output as its owner
        encryption = describe_encryption(stream)
        assert encryption is not None
        assert encryption[-1] == owner
    for invariant in invariants:
        invariant(stream)
    if any(
        (field["stale"] or None) != (field["value"] or None)
        for field in model.fields
        if "stale" in field
    ):
        model.defects.add(STALE_CHECKBOX)


def fill(pdf, model, step, sample):
    data = {}
    for kind in FILLED:
        for key in _rotate(model.single((kind,)), step)[:FILLED_PER_KIND]:
            field = model.field(key)
            if kind == "text":
                value = f"{step} {TEXTS[step % len(TEXTS)]}"
                value = value[: field["max_length"]] if field["max_length"] else value
            elif kind == "checkbox":
                value = not field["value"]
            else:
                count = len(field["pages"]) if kind == "radio" else field["options"]
                if not count:
                    continue
                value = 0 if field["value"] is None else (field["value"] + 1) % count
            data[key] = value
    pdf.fill(data)
    for key, value in data.items():
        field = model.field(key)
        field["value"] = None if value is False else value
        if field["kind"] in ("checkbox", "radio"):
            # a checked checkbox shows every widget on, and a radio group
            # only the selected option
            field["on"] = [
                value is True if field["kind"] == "checkbox" else index == value
                for index in range(len(field["pages"]))
            ]
    return pdf


def restyle(pdf, model, step, sample):
    texts = model.single(("text",))
    styled = [key for key in texts if model.field(key)["has_da"]]
    size = 8 + step % 5
    color = ((step % 3) / 2, 0, 1 - (step % 3) / 2)
    if not styled:
        for key in texts[:1]:
            # neither the field nor the form has a /DA to change, so writing
            # raises, and the change is discarded, as the User Guide's "Style
            # fields" says
            pdf.widgets[key].font_size = size
            with pytest.raises(UnsupportedFeatureValueError):
                pdf.read()
        return pdf
    key = _rotate(styled, step)[0]
    pdf.widgets[key].font_size = size
    pdf.widgets[key].font_color = color
    field = model.field(key)
    if field["font"] is not None:
        # a /DA whose font isn't a name, such as "Courier 12 Tf" in ko.pdf,
        # sets no font size as ISO 32000-1 reads it, which a change keeps
        field["font_size"] = float(size)
    field["font_color"] = [float(each) for each in color]
    return pdf


def rename(pdf, model, step, sample):
    keys = _rotate(model.single(), step)
    if model.full_names:
        for key in keys[:1]:
            # renaming isn't supported with full names
            with pytest.raises(InvalidOperationError):
                pdf.update_widget_key(key, f"{key}_r{step}")
        return pdf
    for key in keys[:1]:
        new = f"{key}_r{step}"
        pdf.update_widget_key(key, new).commit_widget_key_updates()
        field = model.field(key)
        field["key"] = new
        if field["name"] is not None:
            field["name"] = ".".join([*field["name"].split(".")[:-1], new])
    return pdf


def remove(pdf, model, step, sample):
    keys = _rotate(model.single(), step)
    if not keys:
        # keys that match no field are ignored
        return pdf.remove_fields([MISSING_KEY])
    pdf.remove_fields([keys[0]])
    model.fields.remove(model.field(keys[0]))
    return pdf


def extract(pdf, model, step, sample):
    page = _rotate(model.extractable(), step)[0]
    pdf = pdf.pages[page]
    model.extract(page)
    return pdf


def merge(pdf, model, step, sample):
    # merged with one page of the sample as it was, whose fields have the
    # same names as the sample's, so the merge renames them
    first = Model(sample["read"], model.full_names)
    page = first.extractable()[0]
    other = PdfWrapper(sample_path(sample), use_full_widget_name=model.full_names)
    merged, names = PdfArray([pdf, other.pages[page]]).merge()
    first.extract(page)
    assert names[0] == {key: key for key in pdf.widgets}
    assert sorted(names[1], key=str) == sorted(first.groups(), key=str)
    renamed = names[1]
    assert len(set(renamed.values())) == len(renamed)
    assert all(_renamed_from(new, old) for old, new in renamed.items())
    model.merge(first, renamed)
    return merged


def reopen(pdf, model, step, sample):
    return PdfWrapper(pdf.read(), use_full_widget_name=model.full_names)


STEPS = {
    "fill": fill,
    "restyle": restyle,
    "rename": rename,
    "merge": merge,
    "extract": extract,
    "remove": remove,
    "reopen": reopen,
}


def run_walk(sample, walk, full_names):
    """
    Runs each operation of a walk on a sample, checking the result after
    each one. A failure names the step.

    Returns the known defects, by issue, that changed what a step should
    give. The checks expect what such a defect does, so they fail once it is
    fixed.
    """

    path = sample_path(sample)
    model = Model(sample["read"], full_names)
    invariants = held_invariants(path)
    with open(path, "rb") as f:
        encryption = describe_encryption(f.read())
    owner = encryption[-1] if encryption is not None else None
    pdf = PdfWrapper(path, use_full_widget_name=full_names)
    check(pdf, model, invariants, owner)
    for step, operation in enumerate(walk, 1):
        try:
            pdf = STEPS[operation](pdf, model, step, sample)
            check(pdf, model, invariants, owner)
        except BaseException as error:
            error.add_note(f"step {step} of {' -> '.join(walk)}: {operation}")
            raise
    return model.defects
