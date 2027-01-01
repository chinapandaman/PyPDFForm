import asyncio
import json
import os
import re
import time
import traceback
import warnings
from collections import Counter
from contextlib import contextmanager
from gc import get_referents
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from types import FunctionType, ModuleType
from typing import NamedTuple, cast

import pikepdf
import pytest
from asn1crypto import cms
from cryptography.utils import CryptographyDeprecationWarning
from pikepdf import AcroFormField, Array, Dictionary, Name, Pdf, Stream
from PIL import Image
from pyhanko_certvalidator import ValidationContext
from pypdf import PdfReader, PdfWriter, get_configuration
from pypdf.generic import NameObject

import PyPDFForm
from PyPDFForm import (
    CacheControl,
    DigitalSignature,
    InvalidOperationError,
    PdfWrapper,
    PyPDFFormError,
)
from PyPDFForm._lib.core.pdf_names import (
    DR,
    AcroForm,
    Annots,
    ByteRange,
    ColorSpace,
    Contents,
    Fields,
    Font,
    Kids,
    Length,
    Parent,
    Pattern,
    Resources,
    SMask,
    Subtype,
    Type,
    Widget,
)
from PyPDFForm._lib.model.widgets.checkbox import Checkbox
from PyPDFForm._lib.operations import output as egress
from PyPDFForm._lib.operations.pages import PageSplitter
from PyPDFForm._lib.pdf.fields.inline import share_inline_objects
from PyPDFForm._lib.pdf.fields.keys import get_widget_field, get_widget_key
from tests.support.builders import (
    SIGNING_TIME,
    get_field,
    page_annotations,
    with_actions,
)

with warnings.catch_warnings():
    # pyHanko's signers import cryptography's DSA keys, which cryptography 51
    # deprecates; the signature checks don't use DSA
    warnings.filterwarnings(
        "ignore", "DSA is deprecated", CryptographyDeprecationWarning
    )
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import async_validate_pdf_signature
    from pyhanko.sign.validation.generic_cms import async_validate_detached_cms

# the subtype of a pop-up annotation, and the entry that links to one
POPUP = "/Popup"
# the contents of the note that assert_annotation_graph expects to be kept
KEEP_NOTE = "keep note"
# the message of a check that the fields and annotations are the template's
MEMBERSHIP_CHANGED = "the fields or annotations changed"


def field_graph(form: PdfWrapper):
    """Read the wrapper-owned graph without committing queued edits."""
    return form._field_graph  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001


def _read_stream(obj):
    try:
        return obj.read_bytes()
    except pikepdf.PdfError:
        # stored with a filter qpdf doesn't decode, such as an image codec
        return obj.read_raw_bytes()


def describe_pdf(stream, timestamped=False):
    # the version, trailer, and objects of a PDF, described so that they don't
    # depend on how its streams are compressed
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        trailer = pikepdf.Dictionary(pdf.trailer)
        if "/ID" in trailer:
            # derived from the creation time or from the written bytes
            del trailer["/ID"]
        info = pdf.trailer.get("/Info")
        description = {"version": pdf.pdf_version, "trailer": trailer.unparse()}
        for index, obj in enumerate(pdf.objects):
            if not isinstance(obj, pikepdf.Object):
                # an indirect number or boolean, which has no object number here
                description[f"object at index {index}"] = repr(obj)
            elif isinstance(obj, pikepdf.Stream):
                properties = pikepdf.Dictionary(obj.stream_dict)
                # the length of the stored, usually compressed, data
                del properties[Length]
                description[obj.objgen] = properties.unparse(), _read_stream(obj)
            elif timestamped and info is not None and obj.objgen == info.objgen:
                dated = pikepdf.Dictionary(obj)
                for key in ("/CreationDate", "/ModDate"):
                    if key in dated:
                        del dated[key]
                description[obj.objgen] = dated.unparse()
            else:
                description[obj.objgen] = obj.unparse(resolved=True)

        return description


def describe_encryption(stream, owner="owner"):
    # how a PDF is encrypted, what it allows, and whether "owner" opens it as
    # its owner; None when it isn't encrypted
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        if not pdf.is_encrypted:
            return None
        info = pdf.encryption
        description = (
            info.V,
            info.R,
            info.P,
            info.bits,
            info.stream_method,
            info.string_method,
        )
    with pikepdf.Pdf.open(BytesIO(stream), password=owner) as pdf:
        return (*description, pdf.owner_password_matched)


def get_metadata_entry(stream, key):
    # an entry of the XMP metadata stream's dictionary, such as "/Note"
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        return str(pdf.Root.Metadata[key])


def get_xmp(stream, key):
    # an entry of the XMP metadata, such as "pdf:PDFVersion"
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        return pdf.open_metadata().get(key)


def _assert_same_bytes(actual, expected, message):
    # compares outside an assert expression and reports only where the bytes
    # first differ: on CI, pytest explains a failing == of two byte strings
    # with a full diff, which for an image's samples doesn't finish on Python
    # 3.11 to 3.13
    if actual != expected:
        pairs = zip(actual, expected, strict=False)
        at = next(
            (index for index, (a, b) in enumerate(pairs) if a != b),
            min(len(actual), len(expected)),
        )
        msg = (
            f"{message}: they first differ at byte {at}, "
            f"of {len(actual)} bytes and {len(expected)} expected"
        )
        raise AssertionError(msg)


def assert_same_pdf(
    actual, expected, standard_zlib, timestamped=False, encrypted=False
):
    # for PDFs whose bytes depend on Python's zlib: the PDF must have the same
    # objects as the expected PDF on every platform, and the same bytes with
    # standard zlib
    actual_description = describe_pdf(actual, timestamped)
    expected_description = describe_pdf(expected, timestamped)
    differences = sorted(
        str(key)
        for key in actual_description.keys() | expected_description.keys()
        if actual_description.get(key) != expected_description.get(key)
    )
    assert not differences

    if standard_zlib:
        assert len(actual) == len(expected)
        if not timestamped and not encrypted:
            # a timestamped or encrypted PDF only keeps its length between
            # runs, since AES encryption is random
            _assert_same_bytes(actual, expected, "the PDF has other bytes")


def assert_page_ownership(stream):
    # every page is in the page tree, every annotation belongs to the page that
    # lists it, and every widget of a listed field is on a page
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        pages = {page.obj.objgen for page in pdf.pages}
        assert not [
            obj.objgen
            for obj in pdf.objects
            if isinstance(obj, pikepdf.Dictionary)
            and obj.get(Type) == pikepdf.Name.Page
            and obj.objgen not in pages
        ]
        annots = {}
        for page in pdf.pages:
            for annot in page.get(Annots, []):
                annots[annot.objgen] = annot
                if "/P" in annot:
                    assert annot.P.objgen == page.obj.objgen
        for annot in annots.values():
            parent = annot.get(Parent) if annot.Subtype == pikepdf.Name.Widget else None
            while parent is not None:
                assert all(kid.objgen in annots or Kids in kid for kid in parent.Kids)
                parent = parent.get(Parent)


def assert_catalog_fields(stream, names):
    # the catalog lists exactly the fields with these fully qualified names,
    # which leave out the ancestors without a name, as get_full_name does, and
    # their widgets are exactly the widgets on the pages, each of them once; a
    # field without kids is its own widget unless it isn't a widget annotation,
    # such as a hidden field, and a field without a name below a field is
    # part of it
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        on_pages = [
            annot.objgen
            for page in pdf.pages
            for annot in page.get(Annots, [])
            if annot.get(Subtype) == pikepdf.Name.Widget
        ]
        acroform = pdf.Root.get(AcroForm, pikepdf.Dictionary())
        pending = [(field, ()) for field in acroform.get(Fields, [])]
        found = []
        listed = []
        seen = set()
        while pending:
            field, parts = pending.pop()
            if "/T" in field:
                parts = (*parts, str(field.T))
            kids = list(field.get(Kids, []))
            fields, widgets = _split_field_kids(field, seen)
            pending.extend((kid, parts) for kid in fields)
            if not kids and field.get(Subtype) == pikepdf.Name.Widget:
                widgets = [field]
            if widgets or not kids:
                found.append(".".join(parts))
                listed.extend(each.objgen for each in widgets)

        assert sorted(found) == sorted(names)
        assert len(set(listed)) == len(listed)
        assert sorted(listed) == sorted(on_pages)


def _split_field_kids(field, seen):
    # the kids of a field that are fields with names, and its widgets; a kid
    # without a name that has kids is part of the field, as section 12.7.3.1
    # of the PDF standard says, so its kids are the field's too, and any
    # other kid is a widget, even with an empty /Kids. Entering a field or a
    # nonempty /Kids that "seen" holds fails; an empty /Kids repeats nothing,
    # so fields can share one
    fields, widgets, members = [], [], [field]
    while members:
        member = members.pop()
        _assert_first_visit(member, seen, "the field tree")
        kids = member.get(Kids)
        if not kids:
            continue
        _assert_first_visit(kids, seen, "the field tree")
        for kid in kids:
            if "/T" in kid:
                fields.append(kid)
            elif kid.get(Kids):
                members.append(kid)
            else:
                widgets.append(kid)
    return fields, widgets


def _assert_first_visit(obj, seen, path):
    # a walk that reaches an object again fails, with its reference; only an
    # indirect object can be reached again, since a direct one belongs to a
    # single object, and Python can give the wrapper of a direct object the
    # id of one that is gone, so objects are known by their references
    if obj.is_indirect:
        number, generation = obj.objgen
        assert obj.objgen not in seen, f"{path} reaches {number} {generation} R twice"
        seen.add(obj.objgen)


def assert_round_trip(pdf, data):
    # the wrapper and its reopened output both read these values
    reopened = PdfWrapper(pdf.read(), use_full_widget_name=pdf.use_full_widget_name)
    for name, value in data.items():
        for actual in (pdf.data[name], reopened.data[name]):
            # True == 1 and False == 0, but a checkbox value isn't an index
            assert isinstance(actual, bool) == isinstance(value, bool)
            assert actual == value


def _same_property(actual, expected):
    # numbers are compared approximately, since the PDF stores them as reals,
    # and a list or tuple of choices or per-option geometry element by element
    if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
        return len(actual) == len(expected) and all(
            _same_property(a, b) for a, b in zip(actual, expected, strict=True)
        )
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == pytest.approx(expected)

    return actual == expected


# the widget properties that opening a PDF reads from it, independently of
# the widget classes' own READ_PROPERTIES
COMPARED_PROPERTIES = (
    "value",
    "page_number",
    "x",
    "y",
    "width",
    "height",
    "readonly",
    "required",
    "hidden",
    "tooltip",
    "font",
    "font_size",
    "font_color",
    "comb",
    "alignment",
    "multiline",
    "max_length",
    "choices",
    "number_of_options",
)


def assert_widgets_match_output(pdf):
    # the wrapper's fields, values, and properties read from the PDF are the
    # same as those of its reopened output
    stream = pdf.read()
    reopened = PdfWrapper(stream, use_full_widget_name=pdf.use_full_widget_name)
    assert_widgets_match(pdf, reopened)


def assert_widgets_match(pdf, reopened):
    # the wrapper's fields, values, and properties read from the PDF are the
    # same as those of another wrapper, such as one of its reopened output
    assert list(pdf.widgets) == list(reopened.widgets)
    for name, widget in pdf.widgets.items():
        other = reopened.widgets[name]
        assert type(widget) is type(other)
        for prop in COMPARED_PROPERTIES:
            actual, expected = (
                getattr(widget, prop, None),
                getattr(other, prop, None),
            )
            if prop == "value" and type(widget) is Checkbox:
                # an unchecked checkbox reads None, filled with False or not
                actual, expected = actual or None, expected or None
            assert _same_property(actual, expected), (name, prop, actual, expected)


def assert_valid_appearances(stream):
    # every appearance is a dictionary of appearance streams, and a widget with
    # appearance states selects one of them or none
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get(Annots, []):
                if "/AP" in annot:
                    _assert_valid_appearance(annot)


def _assert_valid_appearance(annot):
    # an annotation's /AP is a dictionary of appearance streams, and with
    # appearance states, the annotation selects one of them or none
    assert isinstance(annot.AP, pikepdf.Dictionary)
    assert "/N" in annot.AP
    for key in ("/N", "/R", "/D"):
        appearance = annot.AP.get(key)
        if appearance is None or isinstance(appearance, pikepdf.Stream):
            continue
        assert isinstance(appearance, pikepdf.Dictionary)
        assert all(isinstance(each, pikepdf.Stream) for each in appearance.values())
    if not isinstance(annot.AP.N, pikepdf.Stream):
        state = annot.get("/AS")
        # a string with the same characters selects no state
        assert isinstance(state, pikepdf.Name)
        assert str(state) in ("/Off", *annot.AP.N.keys())


def describe_annotations(stream, changed):
    # each page's annotations, without the widgets of the changed fields,
    # described so that they don't depend on object numbers or compression
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        pages = {page.obj.objgen: index for index, page in enumerate(pdf.pages)}
        return [
            [
                _describe(annot, set(), pages)
                for annot in page.get(Annots, [])
                if annot.get(Subtype) != pikepdf.Name.Widget
                or get_full_name(annot) not in changed
            ]
            for page in pdf.pages
        ]


def _describe(obj, seen, pages):
    # an object, as describe_annotations describes it: "seen" for a
    # reference back to an object being described, a page by its number,
    # and the rest by content
    if not isinstance(obj, pikepdf.Object):
        return repr(obj)
    if obj.is_indirect:
        if obj.objgen in pages:
            return f"page {pages[obj.objgen] + 1}"
        if obj.objgen in seen:
            # a reference back to an object that is being described
            return "seen"
        seen = {*seen, obj.objgen}
    if isinstance(obj, pikepdf.Stream):
        return (
            {
                key: _describe(value, seen, pages)
                for key, value in obj.stream_dict.items()
                if key != Length
            },
            _read_stream(obj),
        )
    if isinstance(obj, pikepdf.Dictionary):
        # a field's other widgets are described where their pages list them
        return {
            key: _describe(value, seen, pages)
            for key, value in obj.items()
            if key != Kids
        }
    if isinstance(obj, pikepdf.Array):
        return [_describe(each, seen, pages) for each in obj]

    return obj.unparse()


def assert_annotations_preserved(before, after, changed=()):
    # every annotation, other than the widgets of the fields with these fully
    # qualified names, has the same content on the same page in the same order
    assert describe_annotations(after, changed) == describe_annotations(before, changed)


def without_duplicate_keys(pairs):
    # a JSON object hook that fails on a key written twice
    keys = [key for key, _ in pairs]
    assert len(keys) == len(set(keys)), keys
    return dict(pairs)


def get_link_targets(stream):
    result = []
    with Pdf.open(BytesIO(stream)) as pdf:
        page_numbers = {page.obj.objgen: i + 1 for i, page in enumerate(pdf.pages)}
        for i, page in enumerate(pdf.pages):
            for annot in page.get(Annots, []):
                if annot.get(Subtype) != Name.Link:
                    continue
                dest = annot.Dest if "/Dest" in annot else annot.A.get("/D")
                if dest is None:
                    result.append((i + 1, str(annot.A.URI), []))
                elif isinstance(dest, (pikepdf.String, Name)):
                    # a destination name, which isn't resolved
                    result.append((i + 1, str(dest), []))
                else:
                    target = page_numbers.get(getattr(dest[0], "objgen", None))
                    result.append(
                        (i + 1, target, [str(each) for each in list(dest)[1:]])
                    )
    return result


def get_retained_content(stream, markers):
    found = set()
    with Pdf.open(BytesIO(stream)) as pdf:
        for obj in pdf.objects:
            if isinstance(obj, Stream):
                data = obj.read_bytes() + obj.stream_dict.unparse(resolved=True)
            elif isinstance(obj, (Dictionary, Array)):
                data = obj.unparse(resolved=True)
            else:
                continue
            found.update(marker for marker in markers if marker.encode() in data)
    return found


def get_values(field):
    return tuple(str(field[key]) if key in field else None for key in ("/V", "/DV"))


def get_full_name(field):
    # the names of the field and its ancestors, leaving out those without a
    # name; a /Parent cycle fails
    parts, seen = [], set()
    while field is not None:
        _assert_first_visit(field, seen, "the /Parent chain")
        if "/T" in field:
            parts.append(str(field.T))
        field = field.get(Parent)
    return ".".join(reversed(parts))


def describe_catalog(stream):
    # the values of the catalog's fields, by the fully qualified names
    # assert_catalog_fields lists, the calculation order, and the other
    # AcroForm entries
    with Pdf.open(BytesIO(stream)) as pdf:
        acroform = pdf.Root.get(AcroForm, Dictionary())
        values = {}
        pending = list(acroform.get(Fields, []))
        seen = set()
        while pending:
            field = pending.pop()
            kids = list(field.get(Kids, []))
            fields, widgets = _split_field_kids(field, seen)
            pending.extend(fields)
            if widgets or not kids:
                values[get_full_name(field)] = str(field.get("/V", ""))

        return {
            "fields": values,
            "calculation_order": [
                get_full_name(field) for field in acroform.get("/CO", [])
            ],
            "entries": sorted(key for key in acroform if key != Fields),
        }


def get_extensions(stream):
    # the catalog's /Extensions as plain values, with names as "/x" strings,
    # or None when it has none
    with Pdf.open(BytesIO(stream)) as pdf:
        extensions = pdf.Root.get("/Extensions")
        if extensions is None:
            return None
        return json.loads(extensions.to_json(dereference=True))


def get_button(pdf):
    return next(
        annot for annot in pdf.pages[0].Annots if annot.get("/T") == "submit_button"
    )


def describe_targets(targets):
    # names as they are, and references as @ followed by their full names
    return [
        f"@{get_full_name(each)}" if isinstance(each, Dictionary) else str(each)
        for each in (targets if isinstance(targets, Array) else [targets])
    ]


def get_named_targets(stream):
    # the names in each action that with_named_targets makes, in page order
    result = []
    with Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get(Annots, []):
                action = annot.get("/A", {})
                names = action.get(Fields, action.get("/T"))
                if names is not None:
                    result.append(
                        [str(name) for name in names]
                        if isinstance(names, Array)
                        else str(names)
                    )
    return result


def describe_actions(action, describe=None):
    # the JavaScript or type of the action and the ones after it, in the
    # order they are performed, with "again" for one reached a second time;
    # "describe" describes each action instead, if given
    result = []
    seen = set()
    pending = [] if action is None else [action]
    while pending:
        each = pending.pop()
        if isinstance(each, Array):
            pending.extend(reversed(list(each)))
            continue
        if each.is_indirect and each.objgen in seen:
            result.append("again")
            continue
        seen.add(each.objgen)
        result.append(
            describe(each)
            if describe is not None
            else str(each.get("/JS", each.get("/N", each.S)))
        )
        if "/Next" in each:
            pending.append(each.Next)
    return result


def describe_removal(template_stream, add, read):
    # the actions read(pdf) finds before removing test, with each action that
    # names only test shown as the Hide it becomes, and after
    stream = with_actions(template_stream, add)
    with Pdf.open(BytesIO(stream)) as pdf:
        before = describe_actions(read(pdf))
    with Pdf.open(BytesIO(PdfWrapper(stream).remove_fields(["test"]).read())) as pdf:
        after = describe_actions(read(pdf))
    return ["/Hide" if each == "/ResetForm" else each for each in before], after


def find_widget(stream, name):
    # the widget annotation of a field, by its short name
    for page in PdfReader(BytesIO(stream)).pages:
        for annot in page.get(Annots, []):
            annot = annot.get_object()
            if get_widget_key(annot, False) == name:
                return annot

    pytest.fail(f"No widget named {name}.")


def get_kid_flags(stream, name):
    # the field flags of a kid widget's field, by its short name, and of the
    # widget, or None without them
    widget = find_widget(stream, name)
    return widget[Parent].get_object().get("/Ff"), widget.get("/Ff")


def get_normal_appearance(stream, name):
    # the data of the normal appearance stream of a field's widget, by its
    # short name, or None when the widget has no appearance
    appearance = find_widget(stream, name).get("/AP")
    if appearance is None:
        return None

    return appearance.get_object()["/N"].get_object().get_data()


def require_normal_appearance(stream, name) -> bytes:
    appearance = get_normal_appearance(stream, name)
    assert appearance is not None, f"Missing normal appearance for {name}"
    return appearance


def check_drawn_appearance_state(stream, name, content, shown, owner):
    # the widget of a field that with_appearance_states gave its states has
    # the shown operations in its /On state, in place of (old), and keeps its
    # background, its /Off state, and the stream that its /On state shared;
    # its default appearance uses the color space /CS1 of the "owner", the
    # "state" or the "form", unless that is None
    with Pdf.open(BytesIO(stream)) as pdf:
        appearance = get_field(pdf, name).AP
        states = appearance.N
        assert isinstance(states, Dictionary)
        assert sorted(str(key) for key in states) == ["/Off", "/On"]
        assert states.Off.read_bytes() == b"0 0 9 9 re S"
        drawn = states.On.read_bytes()
        assert drawn.startswith(content.split(b"/Tx BMC")[0] + b"/Tx BMC\n")
        for each in shown:
            assert each in drawn
        assert b"(old)" not in drawn
        shared = appearance.D.On
        assert shared.read_bytes() == content
        if owner is not None:
            assert states.On.Resources.ColorSpace["/CS1"] == Name.DeviceRGB
        if owner == "state":
            assert Font not in shared.Resources


def get_nested_entries(stream, entry="/DA"):
    # the entry of each field of nest_fields, or None without one
    reader = PdfReader(BytesIO(stream))
    inner = find_widget(stream, "test")[Parent].get_object()
    return {
        "test": find_widget(stream, "test").get(entry),
        "test_2": find_widget(stream, "test_2").get(entry),
        "inner": inner.get(entry),
        "outer": inner[Parent].get_object().get(entry),
        AcroForm: reader.root_object[AcroForm].get(entry),
    }


def get_widget_states(stream, name):
    # the /AS and /V of each widget with the short name, in page order
    return [
        [annot.get("/AS"), annot.get("/V")]
        for page in PdfReader(BytesIO(stream)).pages
        for annot in (each.get_object() for each in page.get(Annots, []))
        if annot.get(Subtype) == Widget and get_widget_key(annot, False) == name
    ]


def get_option_states(stream, name):
    # the /AS of each widget with the short name, in page order, and the /V
    # of the field it belongs to
    return [
        [annot.get("/AS"), get_widget_field(annot).get("/V")]
        for page in PdfReader(BytesIO(stream)).pages
        for annot in (each.get_object() for each in page.get(Annots, []))
        if annot.get(Subtype) == Widget and get_widget_key(annot, False) == name
    ]


def get_field_and_widgets(stream, name):
    # a field that has widget kids, and its kids, by the field's name
    reader = PdfReader(BytesIO(stream))
    field = next(
        each.get_object()
        for each in reader.root_object[AcroForm][Fields]
        if each.get_object().get("/T") == name
    )
    return field, [kid.get_object() for kid in field[Kids]]


def get_checkbox_field_states(stream):
    # the /AS and /V of each widget of the field "check", and the field's /V
    field = find_widget(stream, "check")[Parent].get_object()
    return get_widget_states(stream, "check") + [field.get("/V")]


def get_checkbox_and_radio_states(stream):
    # the /AS and /V of the checkbox "group", and the /AS of each option and
    # the /V of the radio group "outer.group"
    states = {"outer.group": []}
    for annot in page_annotations(PdfReader(BytesIO(stream)).pages[0]):
        annot = annot.get_object()
        if annot.get("/T") == "group":
            states["group"] = [annot.get("/AS"), annot.get("/V")]
        elif annot.get(Parent, {}).get("/T") == "group":
            states["outer.group"].append(annot.get("/AS"))
            states["outer.group /V"] = annot[Parent].get("/V")

    return states


def assert_annotation_graph(
    stream, expected_keys, use_full_widget_name, assert_catalog_fields
):
    reader = PdfReader(BytesIO(stream))
    widgets = {}
    notes = {}
    subtypes = Counter()
    popups = []
    for page in reader.pages:
        for reference in page_annotations(page):
            annotation = reference.get_object()
            assert annotation["/P"].indirect_reference == page.indirect_reference
            subtypes[annotation[Subtype]] += 1
            if annotation[Subtype] == Widget:
                widgets[get_widget_key(annotation, use_full_widget_name)] = reference
            elif annotation[Subtype] == "/Text":
                notes[annotation[Contents]] = reference
            elif annotation[Subtype] == POPUP:
                popups.append(reference)
            elif annotation[Subtype] == "/Link":
                assert annotation["/Dest"][0] == reader.pages[1].indirect_reference

    assert set(widgets) == expected_keys
    assert subtypes == {
        Widget: len(expected_keys),
        "/Text": 3,
        POPUP: 1,
        "/Link": 1,
        "/Highlight": 1,
    }
    assert set(notes) == {KEEP_NOTE, "keep reply", "second page"}
    note = notes[KEEP_NOTE].get_object()
    assert note[POPUP].indirect_reference == popups[0]
    assert note[POPUP][Parent].indirect_reference == notes[KEEP_NOTE]
    assert (
        notes["keep reply"].get_object()["/IRT"].indirect_reference == notes[KEEP_NOTE]
    )
    # The field tree must reference the same surviving widgets as the pages.
    assert_catalog_fields(stream, expected_keys)
    assert (
        set(PdfWrapper(stream, use_full_widget_name=use_full_widget_name).widgets)
        == expected_keys
    )
    with Pdf.open(BytesIO(stream)) as pdf:
        assert pdf.check_pdf_syntax() == []


def page_contents(pdf):
    return [
        contents.get_data()
        for page in PdfReader(BytesIO(pdf.read())).pages
        if (contents := page.get_contents()) is not None
    ]


def font_of_widget(reader, key):
    annotation = next(
        annot.get_object()
        for annot in reader.pages[0][Annots]
        if annot.get_object().get("/T") == key
    )
    return reader.root_object[AcroForm][DR][Font][annotation["/DA"].split()[0]]


def get_font_resources(stream):
    # the base font of each font resource of the AcroForm
    with Pdf.open(BytesIO(stream)) as pdf:
        fonts = pdf.Root.AcroForm.get("/DR", {}).get(Font, {})
        return {name: str(font.BaseFont)[1:] for name, font in fonts.items()}


def get_used_font_names(stream):
    # the font name in each widget's own /DA, in page order
    with Pdf.open(BytesIO(stream)) as pdf:
        return [
            bytes(annot.DA).decode("latin-1").split(" ")[0]
            for page in pdf.pages
            for annot in page.get(Annots, [])
        ]


def split_default_appearances(stream):
    # each widget's own /DA as bytes, in page order, split into the font name
    # and the rest after it
    with Pdf.open(BytesIO(stream)) as pdf:
        return [
            tuple(bytes(annot.DA).split(b" ", 1))
            for page in pdf.pages
            for annot in page.get(Annots, [])
        ]


def get_used_fonts(stream):
    # the style of each widget's font, or None for a font that is missing;
    # names are compared by the bytes they stand for, as viewers compare them
    # pikepdf reads a byte of a name that isn't UTF-8 as a surrogate
    fonts = {
        name.encode("utf-8", "surrogateescape"): font
        for name, font in get_font_resources(stream).items()
    }
    used = [
        fonts.get(NameObject.unnumber(name.encode("latin-1")), "")
        for name in get_used_font_names(stream)
    ]
    return [font.removeprefix("LiberationSerif-") or None for font in used]


def get_own_fonts(stream):
    # for each annotation that isn't a widget, in page order: the font name
    # that its /DA names, or None without a /DA, and the base font of each
    # font in its own /DR; names are bytes, as viewers compare them
    with Pdf.open(BytesIO(stream)) as pdf:
        result = []
        annots = [annot for page in pdf.pages for annot in page.get(Annots, [])]
        for annot in annots:
            if annot.Subtype == Name.Widget:
                continue
            named = None
            if "/DA" in annot:
                named = NameObject.unnumber(bytes(annot.DA).split()[0])
            fonts = {
                get_name_bytes(name): str(font.BaseFont)[1:]
                for name, font in annot.DR.Font.items()
            }
            result.append((named, fonts))
        return result


# the kind of resource that each operator uses, and the operand that names it
RESOURCE_OPERANDS = {
    "Tf": (Font, 0),
    "Do": ("/XObject", 0),
    "gs": ("/ExtGState", 0),
    "cs": (ColorSpace, 0),
    "CS": (ColorSpace, 0),
    "scn": (Pattern, -1),
    "SCN": (Pattern, -1),
    "sh": ("/Shading", 0),
    "BDC": ("/Properties", 1),
    "DP": ("/Properties", 1),
}
# the color spaces that cs and CS name without a /ColorSpace resource
BUILT_IN_COLOR_SPACES = {"/DeviceGray", "/DeviceRGB", "/DeviceCMYK", Pattern}
# the operators that show text, and the text rendering modes that paint
# nothing: invisible, and clipping only
TEXT_OPERATORS = {"Tj", "TJ", "'", '"'}
UNPAINTED_TEXT_MODES = {3, 7}


def get_name_bytes(name):
    # the bytes of a pikepdf name, which viewers compare; pikepdf reads a byte
    # that isn't UTF-8 as a surrogate, and can't give such a name as text
    if isinstance(name, str):
        return name.encode("utf-8", "surrogateescape")
    return NameObject.unnumber(name.unparse())


def get_resource_uses(stream):
    # each name of a resource that the content streams of each page use, as
    # qpdf reads them, also a stream that pages share, once for each page:
    # the kind of content stream, such as "page", the kind of resource, the
    # bytes of the name, and whether its resources have it, sorted
    result = []
    with Pdf.open(BytesIO(stream)) as pdf:
        for scope in (each for page in pdf.pages for each in page.content_scopes()):
            resources = scope.resources if scope.resources is not None else {}
            for instruction in pikepdf.parse_content_stream(scope.content):
                kind, name = _get_resource_name(instruction)
                if isinstance(name, Name):
                    names = resources.get(kind, {})
                    result.append(
                        (
                            scope.kind,
                            kind,
                            get_name_bytes(name),
                            get_name_bytes(name) in map(get_name_bytes, names),
                        )
                    )

    return sorted(result)


def _get_resource_name(instruction):
    # the kind of resource that a content stream instruction can name, and
    # the operand that names it, if any
    if isinstance(instruction, pikepdf.ContentStreamInlineImage):
        return ColorSpace, instruction.iimage.obj.get(ColorSpace)
    kind, index = RESOURCE_OPERANDS.get(str(instruction.operator), ("", 0))
    operands = instruction.operands
    return kind, operands[index] if kind and operands else None


def rename_uses(uses, renamed):
    # "uses", as get_resource_uses gives them, with each name in "renamed",
    # the bytes of a name, replaced by its new name, sorted
    return sorted(
        (where, kind, renamed.get(name, name), found)
        for where, kind, name, found in uses
    )


def count_font_files(stream):
    with Pdf.open(BytesIO(stream)) as pdf:
        return len(
            {
                obj.FontFile2.objgen
                for obj in pdf.objects
                if isinstance(obj, Dictionary) and "/FontFile2" in obj
            }
        )


# how far, in points, a picture may be from where an image check expects it;
# Acrobat writes the scale of a button's icon with three or four significant
# digits, which leaves the picture of #2345's reference 0.07 points short
PLACEMENT_TOLERANCE = 0.1
IDENTITY = (1, 0, 0, 1, 0, 0)
# the entries of a stream that say how its data is stored
STORAGE_ENTRIES = (Length, "/Filter", "/DecodeParms")
# the operators that paint, besides Do, whose XObject is followed instead
PAINTING_OPERATORS = {
    "S",
    "s",
    "f",
    "F",
    "f*",
    "B",
    "B*",
    "b",
    "b*",
    "sh",
    "Tj",
    "TJ",
    "'",
    '"',
}
INLINE_IMAGE = "inline image"
# the operators that end a path, which a clipping operator makes the clip
PATH_ENDING_OPERATORS = {"n", "S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
# the operators that add lines and curves to a path
PATH_SEGMENT_OPERATORS = {"m", "l", "c", "v", "y", "h"}
# the operators that fill an area: a path's, or the clip's for a shading
FILLING_OPERATORS = {"f", "F", "f*", "B", "B*", "b", "b*", "sh"}
# a clip that the image checks can't measure, such as one to a curve or to a
# box that a matrix turns
UNMEASURED = "unmeasured"
# the blend modes that paint an image as it is
NORMAL_BLEND = ("/Normal", "/Compatible")


def _multiply(first, second):
    # the matrix that maps a point with "first" and then with "second"
    a, b, c, d, e, f = first
    g, h, i, j, k, m = second
    return (
        a * g + b * i,
        a * h + b * j,
        c * g + d * i,
        c * h + d * j,
        e * g + f * i + k,
        e * h + f * j + m,
    )


def _rounded(matrix):
    return tuple(round(each, 3) for each in matrix)


def _get_bounds(box, matrix):
    # the smallest box, (left, bottom, right, top), that holds the box, two
    # corners (x0, y0, x1, y1), mapped with the matrix
    x0, y0, x1, y1 = box
    corners = [
        _multiply((1, 0, 0, 1, x, y), matrix)[4:] for x in (x0, x1) for y in (y0, y1)
    ]
    return (
        min(x for x, _ in corners),
        min(y for _, y in corners),
        max(x for x, _ in corners),
        max(y for _, y in corners),
    )


def _intersect(clip, box, matrix):
    # the clip, (left, bottom, right, top) or None for none, within the box,
    # two corners (x0, y0, x1, y1), mapped with the matrix; UNMEASURED if the
    # clip is, or if the matrix turns the box by other than right angles
    a, b, c, d, _, _ = matrix
    upright = abs(b) < 1e-9 and abs(c) < 1e-9
    turned = abs(a) < 1e-9 and abs(d) < 1e-9
    if clip == UNMEASURED or not (upright or turned):
        return UNMEASURED
    left, bottom, right, top = _get_bounds(box, matrix)
    if clip is None:
        return left, bottom, right, top
    return (
        max(clip[0], left),
        max(clip[1], bottom),
        min(clip[2], right),
        min(clip[3], top),
    )


def _plain(obj, described, seen=frozenset()):
    # an object as plain values that don't depend on object numbers, on how
    # its numbers are written or on how its streams are stored: a stream as
    # its other entries and a digest of its decoded data, and "seen" for a
    # reference back to an object being described; "described" keeps the
    # indirect objects of the same PDF already described, by their numbers,
    # which only that PDF gives them
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, (int, float, Decimal)):
        return float(obj)
    if obj.is_indirect:
        if obj.objgen in seen:
            return "seen"
        if obj.objgen in described:
            return described[obj.objgen]
        seen = seen | {obj.objgen}
    if isinstance(obj, Stream):
        result = (
            {
                key: _plain(value, described, seen)
                for key, value in obj.stream_dict.items()
                if key not in STORAGE_ENTRIES
            },
            sha256(_read_stream(obj)).hexdigest(),
        )
    elif isinstance(obj, Dictionary):
        result = {key: _plain(value, described, seen) for key, value in obj.items()}
    elif isinstance(obj, Array):
        result = [_plain(each, described, seen) for each in obj]
    else:
        return obj.unparse()
    if obj.is_indirect:
        described[obj.objgen] = result
    return result


class _Graphics(NamedTuple):
    # the parts of the graphics state that _follow tracks
    matrix: tuple
    # (left, bottom, right, top), None for none, or UNMEASURED
    clip: object = None
    # the fill alpha, which images use, whether a soft mask applies, and the
    # blend mode
    alpha: float = 1.0
    masked: bool = False
    blend: str = "/Normal"
    # the text rendering mode
    text_mode: float = 0.0


class _Painted(NamedTuple):
    # an image that _follow finds painted
    step: int  # the index of the instruction that paints it
    image: Stream
    matrix: tuple
    # the Form XObjects that paint it, outermost first
    forms: tuple
    clip: object
    # what makes it transparent where it is painted, such as "/ca 0"
    transparency: tuple
    # the optional content dictionaries that it belongs to
    optional: tuple


class _Inherited(NamedTuple):
    # what the Form XObjects that paint some content add to what it paints
    # the Form XObjects, outermost first
    forms: tuple = ()
    # what makes it transparent, as _describe_transparency describes it
    transparency: tuple = ()
    # the optional content dictionaries that it belongs to
    optional: tuple = ()


class _Drawing(NamedTuple):
    # what _get_drawing finds that a page or Form XObject draws
    # each instruction, with the resources it names described
    steps: list
    # each image painted, as a _Painted
    images: list
    # each area filled, as (the index of its instruction, the area); a clip
    # or area is (left, bottom, right, top), None for all of the page, or
    # UNMEASURED
    fills: list
    # the optional content dictionaries of each instruction that belongs to
    # any, as (its index, the dictionaries)
    optional: list
    # the index of each instruction that shows characters in a text rendering
    # mode that paints them
    texts: list


def _get_drawing(content, resources, matrix=IDENTITY, clip=None):
    # what a page or Form XObject draws, as a _Drawing, following the
    # instructions of its content and of each Form XObject that they paint,
    # from the matrix and the clip
    drawing = _Drawing([], [], [], [], [])
    _follow(content, resources, _Graphics(matrix, clip), _Inherited(), drawing, {})
    return drawing


def _add_step(drawing, step, optional):
    # adds an instruction, which belongs to the optional content dictionaries,
    # to the drawing
    if optional:
        drawing.optional.append((len(drawing.steps), optional))
    drawing.steps.append(step)


def _get_filled_area(path, clip):
    # the area that filling the path paints within the clip; a single box,
    # since the check doesn't measure other paths
    if len(path) != 1 or path[0] == UNMEASURED:
        return UNMEASURED
    return _intersect(clip, *path[0])


class _Following:
    # what _follow tracks through one content stream
    def __init__(self, graphics):
        super().__init__()
        # the graphics state, as a _Graphics, and the states that q saved
        self.graphics = graphics
        self.saved = []
        # the optional content dictionary of each marked-content sequence, or
        # None
        self.marked = []
        # the boxes of the current path, as (corners, matrix), or UNMEASURED
        # for its other parts, and whether it becomes the clip where it ends
        self.path = []
        self.clipping = False


def _follow(content, resources, graphics, inherited, drawing, described):
    # "inherited" is what the Form XObjects that paint the content add to what
    # it paints, as an _Inherited
    state = _Following(graphics)
    for instruction in pikepdf.parse_content_stream(content):
        # the optional content dictionaries that the instruction belongs to
        optional = (
            *inherited.optional,
            *(each for each in state.marked if each is not None),
        )
        if isinstance(instruction, pikepdf.ContentStreamInlineImage):
            data = instruction.iimage.unparse()
            _add_step(drawing, (INLINE_IMAGE, sha256(data).hexdigest()), optional)
            continue
        operator, operands, resource = _describe_instruction(
            instruction, resources, described
        )
        if operator == "Do" and isinstance(resource, Stream):
            inside = _add_inherited(inherited, state.graphics, optional, resource)
            step = (operator, operands, _rounded(state.graphics.matrix))
            _add_step(drawing, step, inside.optional)
            _paint(resource, resources, state.graphics, inside, drawing, described)
            continue
        # each of these follows only its own operators, and none shares one
        _set_graphics(state, operator, operands, resource)
        _follow_path(state, operator, operands, drawing)
        _follow_marked_content(state, instruction, operator, resource)
        if operator in TEXT_OPERATORS and _paints_characters(
            instruction, state.graphics
        ):
            drawing.texts.append(len(drawing.steps))
        _add_step(drawing, (operator, operands), optional)


def _are_numbers(operands):
    # whether every operand, as _plain describes it, is a number
    return all(isinstance(each, float) for each in operands)


def _set_graphics(state, operator, operands, resource):
    # follows an instruction that saves, restores or changes the graphics
    # state: q, Q, cm, gs or Tr
    if operator == "q":
        state.saved.append(state.graphics)
    elif operator == "Q" and state.saved:
        state.graphics = state.saved.pop()
    elif operator == "cm" and _are_numbers(operands):
        matrix = _multiply(tuple(operands), state.graphics.matrix)
        state.graphics = state.graphics._replace(matrix=matrix)
    elif operator == "gs" and isinstance(resource, Dictionary):
        state.graphics = _set_transparency(state.graphics, resource)
    elif operator == "Tr" and _are_numbers(operands) and len(operands) == 1:
        state.graphics = state.graphics._replace(text_mode=operands[0])


def _follow_path(state, operator, operands, drawing):
    # follows an instruction that builds, clips or ends the current path, or
    # that paints a shading, and adds what it fills to the drawing
    if operator == "re" and _are_numbers(operands) and len(operands) == 4:
        x, y, width, height = operands
        state.path.append(((x, y, x + width, y + height), state.graphics.matrix))
    elif operator in PATH_SEGMENT_OPERATORS:
        state.path.append(UNMEASURED)
    elif operator in ("W", "W*"):
        state.clipping = True
    elif operator in PATH_ENDING_OPERATORS:
        if operator in FILLING_OPERATORS:
            area = _get_filled_area(state.path, state.graphics.clip)
            drawing.fills.append((len(drawing.steps), area))
        if state.clipping:
            clip = _get_filled_area(state.path, state.graphics.clip)
            state.graphics = state.graphics._replace(clip=clip)
        state.path, state.clipping = [], False
    elif operator == "sh":
        drawing.fills.append((len(drawing.steps), state.graphics.clip))


def _follow_marked_content(state, instruction, operator, resource):
    # follows an instruction that starts or ends a marked-content sequence
    if operator in ("BMC", "BDC"):
        state.marked.append(_get_marked_optional_content(instruction, resource))
    elif operator == "EMC" and state.marked:
        state.marked.pop()


def _paints_characters(instruction, graphics):
    # whether a text-showing instruction shows characters in a text rendering
    # mode that paints them
    return (
        _shows_characters(instruction)
        and graphics.text_mode not in UNPAINTED_TEXT_MODES
    )


def _shows_characters(instruction):
    # whether a text-showing instruction has a string with any character code,
    # as an operand or in an array of strings and positions
    strings = []
    for each in instruction.operands:
        strings.extend(each if isinstance(each, Array) else [each])
    return any(isinstance(each, pikepdf.String) and bytes(each) for each in strings)


def _describe_instruction(instruction, resources, described):
    # the operator of an instruction, its operands as _plain describes them,
    # with a resource that it names described in place of the name, which can
    # differ between PDFs, and that resource, or None
    operator = str(instruction.operator)
    operands = [_plain(each, described) for each in instruction.operands]
    kind, index = RESOURCE_OPERANDS.get(operator, ("", 0))
    name = instruction.operands[index] if kind and operands else None
    resource = None
    if isinstance(name, Name) and not (
        kind == ColorSpace and str(name) in BUILT_IN_COLOR_SPACES
    ):
        resource = resources.get(kind, Dictionary()).get(name)
        operands[index] = (
            ("missing", get_name_bytes(name))
            if resource is None
            else _describe_resource(resource, described)
        )
    return operator, operands, resource


def _add_inherited(inherited, graphics, optional, xobject):
    # what an XObject painted with the graphics state, by an instruction that
    # belongs to the optional content dictionaries, inherits, as an _Inherited
    own = [xobject.OC] if "/OC" in xobject else []
    return inherited._replace(
        transparency=(*inherited.transparency, *_describe_transparency(graphics)),
        optional=(*optional, *own),
    )


def _paint(xobject, resources, graphics, inside, drawing, described):
    # follows painting an XObject with the graphics state, which the last
    # instruction of the drawing did; "inside" is what it inherits, as an
    # _Inherited
    if xobject.get(Subtype) == Name.Image:
        drawing.images.append(
            _Painted(
                len(drawing.steps) - 1,
                xobject,
                graphics.matrix,
                inside.forms,
                graphics.clip,
                inside.transparency,
                inside.optional,
            )
        )
    elif xobject.get(Subtype) == Name.Form and all(
        form.objgen != xobject.objgen for form in inside.forms
    ):
        form_matrix = xobject.get("/Matrix", IDENTITY)
        matrix = _multiply(tuple(float(each) for each in form_matrix), graphics.matrix)
        bounds = xobject.get("/BBox")
        # a Form XObject clips what it paints to its bounding box; what makes
        # it transparent is inherited, so its content starts without, and it
        # starts with the text rendering mode
        clip = (
            UNMEASURED
            if bounds is None
            else _intersect(graphics.clip, [float(each) for each in bounds], matrix)
        )
        _follow(
            xobject,
            xobject.get(Resources, resources),
            _Graphics(matrix, clip, text_mode=graphics.text_mode),
            inside._replace(forms=(*inside.forms, xobject)),
            drawing,
            described,
        )
        drawing.steps.append(("end of form",))


def _get_marked_optional_content(instruction, resource):
    # the optional content dictionary that a BMC or BDC instruction starts a
    # marked-content sequence for, or None
    operands = list(instruction.operands)
    if len(operands) < 2 or operands[0] != Name.OC:
        return None
    properties = resource if resource is not None else operands[1]
    return properties if isinstance(properties, Dictionary) else None


def _set_transparency(graphics, parameters):
    # the graphics state after setting the transparency of an ExtGState
    changes = {}
    if "/ca" in parameters:
        changes["alpha"] = float(parameters["/ca"])
    if SMask in parameters:
        mask = parameters[SMask]
        changes["masked"] = not (isinstance(mask, Name) and mask == Name("/None"))
    if "/BM" in parameters:
        mode = parameters["/BM"]
        if isinstance(mode, Array):
            # the first blend mode that a viewer supports, as all are standard
            mode = mode[0] if len(mode) else Name.Normal
        changes["blend"] = str(mode)
    return graphics._replace(**changes)


def _describe_transparency(graphics):
    # what makes images painted with the graphics state transparent
    return (
        *([f"/ca {graphics.alpha:g}"] if graphics.alpha != 1 else []),
        *([SMask] if graphics.masked else []),
        *([f"/BM {graphics.blend}"] if graphics.blend not in NORMAL_BLEND else []),
    )


def _get_visibility(pdf):
    # whether an optional content group or membership dictionary hides what
    # belongs to it in the PDF's default configuration, as a viewer opens it;
    # without optional content properties, a PDF has no optional content
    properties = pdf.Root.get("/OCProperties")
    if properties is None:
        return lambda optional: False
    is_on = _get_group_states(properties.get("/D", Dictionary()))

    def is_hidden(optional):
        if optional.get(Type) != Name.OCMD:
            return not is_on(optional)
        if "/VE" in optional:
            return not _evaluate_visibility(optional.VE, is_on)
        groups = optional.get("/OCGs", Array())
        states = [
            is_on(each) for each in (groups if isinstance(groups, Array) else [groups])
        ]
        visible = {
            "/AllOn": all(states),
            "/AnyOff": not all(states),
            "/AllOff": not any(states),
        }.get(str(optional.get("/P", Name.AnyOn)), any(states))
        # a membership dictionary without groups has no effect
        return bool(states) and not visible

    return is_hidden


def _get_hidden_steps(is_hidden, drawing):
    # the indices of the instructions of a drawing that optional content that
    # is off when its PDF opens hides, by "is_hidden", which _get_visibility
    # gave for the PDF
    return {
        at
        for at, optional in drawing.optional
        if any(is_hidden(each) for each in optional)
    }


def _assert_kept_visibility(visibility, drawing, kept, start, number):
    # optional content hides the same instructions of the drawing, from
    # "start", as of the drawing "kept", each by its own PDF's catalog;
    # "visibility" is what _get_visibility gave for the drawing's PDF and for
    # the kept drawing's
    is_hidden, was_hidden = visibility
    end = start + len(kept.steps)
    hidden = _get_hidden_steps(is_hidden, drawing)
    hidden = {at - start for at in hidden if start <= at < end}
    assert hidden == _get_hidden_steps(was_hidden, kept), (
        f"page {number} changes which parts of its drawing are hidden"
    )


def _get_group_states(configuration):
    # whether an optional content group is on in the configuration: by its
    # /ON, /OFF and /BaseState, and then by the state that viewing sets for
    # it, in usage applications for the /View event and category
    turned_on = {each.objgen for each in configuration.get("/ON", [])}
    turned_off = {each.objgen for each in configuration.get("/OFF", [])}
    off_by_default = configuration.get("/BaseState") == Name.OFF
    viewed = {}
    for application in configuration.get("/AS", []):
        if application.get("/Event") != Name.View or Name.View not in list(
            application.get("/Category", [])
        ):
            continue
        for group in application.get("/OCGs", []):
            usage = group.get("/Usage", Dictionary()).get("/View", Dictionary())
            if "/ViewState" in usage:
                viewed[group.objgen] = usage.ViewState == Name.ON

    def is_on(group):
        if group.objgen in viewed:
            return viewed[group.objgen]
        if group.objgen in turned_on:
            return True
        return not off_by_default and group.objgen not in turned_off

    return is_on


def _evaluate_visibility(expression, is_on):
    # a visibility expression, an array that starts with /And, /Or or /Not,
    # or a group, by whether each group is on
    if not isinstance(expression, Array):
        return is_on(expression)
    values = [_evaluate_visibility(each, is_on) for each in list(expression)[1:]]
    if expression[0] == Name.Not:
        return not values[0]
    return all(values) if expression[0] == Name.And else any(values)


def _describe_resource(resource, described):
    # a resource as _plain describes it, but a Form XObject only by its other
    # entries than its resources: _follow describes what its content draws,
    # with the resources that it names
    if isinstance(resource, Stream) and resource.get(Subtype) == Name.Form:
        return {
            key: _plain(value, described)
            for key, value in resource.stream_dict.items()
            if key not in (*STORAGE_ENTRIES, Resources)
        }
    return _plain(resource, described)


def _get_page_drawing(page):
    return _get_drawing(page, page.get(Resources, Dictionary()))


def _get_box(widget, area):
    # "area", (x, y, width, height) from the lower left corner of the widget,
    # on the page, or the widget's rectangle without one
    x0, y0, x1, y1 = (float(each) for each in widget.Rect)
    left, bottom = min(x0, x1), min(y0, y1)
    if area is None:
        return left, bottom, abs(x1 - x0), abs(y1 - y0)
    x, y, width, height = area
    return left + x, bottom + y, width, height


# the matrix that turns a widget's appearance on the page for each rotation of
# the widget, /MK/R, counterclockwise
TURNS = {
    0: (1, 0, 0, 1, 0, 0),
    90: (0, 1, -1, 0, 0, 0),
    180: (-1, 0, 0, -1, 0, 0),
    270: (0, -1, 1, 0, 0, 0),
}
# the Pillow modes of 16-bit grayscale images
GRAY_16_BIT_MODES = ("I;16", "I;16B", "I;16L", "I;16N")


def _get_rotation(widget):
    # a widget's rotation, /MK/R, in degrees counterclockwise from 0 to 270,
    # or 0 for one that isn't a multiple of 90, which ISO 32000 requires
    rotation = float(widget.get("/MK", Dictionary()).get("/R", 0)) % 360
    return int(rotation) if rotation in TURNS else 0


def _get_placement(widget, area, rotation):
    # the matrix that paints an image in "area", (x, y, width, height) from
    # the lower left corner of the widget in its own frame, which "rotation"
    # turns counterclockwise on the page
    left, bottom, width, height = _get_box(widget, None)
    if rotation in (90, 270):
        width, height = height, width
    x, y, image_width, image_height = area
    turn = TURNS[rotation]
    turned_left, turned_bottom, _, _ = _get_bounds((0, 0, width, height), turn)
    return _multiply(
        _multiply((image_width, 0, 0, image_height, x, y), turn),
        (1, 0, 0, 1, left - turned_left, bottom - turned_bottom),
    )


def _get_area(widget, area, rotation):
    # "area", or what the function "area" gives for the width and height of
    # the widget in its own frame, which "rotation" turns on the page
    if not callable(area):
        return area
    _, _, width, height = _get_box(widget, None)
    return area(*((height, width) if rotation in (90, 270) else (width, height)))


def _get_appearance_drawing(widget, appearance):
    # what an appearance stream of a widget draws on the page: its bounding
    # box, transformed by its matrix, fills the widget's rectangle and clips
    # what it paints
    x, y, width, height = _get_box(widget, None)
    form_matrix = tuple(float(each) for each in appearance.get("/Matrix", IDENTITY))
    bounds = [float(each) for each in appearance.BBox]
    left, bottom, right, top = _get_bounds(bounds, form_matrix)
    scale_x = width / (right - left)
    scale_y = height / (top - bottom)
    to_rect = (scale_x, 0, 0, scale_y, x - scale_x * left, y - scale_y * bottom)
    matrix = _multiply(form_matrix, to_rect)
    return _get_drawing(
        appearance,
        appearance.get(Resources, Dictionary()),
        matrix,
        _intersect(None, bounds, matrix),
    )


def _read_image(image, alpha=None):
    # an image file, a path or its bytes, as its 8-bit RGB samples, its alpha
    # samples, None without an alpha channel, and its size; with "alpha", the
    # alpha samples are those, for an image whose transparency Pillow reads
    # wrong; Pillow clips each sample of a 16-bit grayscale image to 8 bits
    # when it converts it, and reads a 12-bit TIFF as one, so each sample of
    # such an image keeps its top 8 bits here instead; it doesn't invert the
    # samples of such a TIFF whose 0 is white (PhotometricInterpretation 0,
    # which it also assumes without the tag), so they are inverted here
    with Image.open(BytesIO(image) if isinstance(image, bytes) else image) as each:
        has_alpha = "A" in each.getbands() or "transparency" in each.info
        rgba = each.convert("RGBA")
        rgb = rgba.convert("RGB").tobytes()
        if each.mode in GRAY_16_BIT_MODES:
            is_tiff = each.format == "TIFF"
            depth = each.tag_v2[258][0] if is_tiff else 16
            # a one-band image's values are numbers, its samples
            shades = [
                cast("int", value) >> (depth - 8) for value in each.get_flattened_data()
            ]
            if is_tiff and each.tag_v2.get(262, 0) == 0:
                shades = [255 - shade for shade in shades]
            rgb = bytes(shade for shade in shades for _ in range(3))
    if alpha is None and has_alpha:
        alpha = rgba.getchannel("A").tobytes()
    return rgb, alpha, rgba.size


def _assert_samples(image, color_space, components, size, expected, what):
    # an image XObject has these 8-bit samples in the color space, decoded as
    # by default
    assert (image.get("/Width"), image.get("/Height")) == size, (
        f"{what} is {image.get('/Width')} x {image.get('/Height')}"
    )
    assert image.get("/ColorSpace") == color_space, f"{what} isn't {color_space}"
    assert image.get("/BitsPerComponent") == 8, f"{what} isn't 8-bit"
    decode = image.get("/Decode")
    assert decode is None or [float(each) for each in decode] == [0, 1] * components, (
        f"{what} has a decode array"
    )
    _assert_same_bytes(_read_samples(image), expected, f"{what} has other pixels")


def _read_samples(image):
    # the samples of an image XObject; a JPEG's as PIL decodes its data, which
    # qpdf doesn't decode
    filters = image.get("/Filter")
    if isinstance(filters, Array):
        filters = filters[-1] if len(filters) else None
    if filters == Name.DCTDecode:
        return pikepdf.PdfImage(image).as_pil_image().tobytes()
    return _read_stream(image)


def _assert_picture(is_hidden, painted, placed, expected, keeps_alpha, what):
    # an image that _follow found painted with the matrix "placed", which its
    # clip holds, opaque and outside optional content that is off by
    # "is_hidden", which _get_visibility gave for its PDF, with the pixels of
    # the image file that _read_image read, in RGB or, if they are gray, in
    # grayscale, and its alpha channel as a soft mask if it has one and
    # "keeps_alpha"
    assert all(
        abs(actual - each) <= PLACEMENT_TOLERANCE
        for actual, each in zip(painted.matrix, placed, strict=True)
    ), f"{what} is painted with {_rounded(painted.matrix)}, not {_rounded(placed)}"
    clip = painted.clip
    assert clip != UNMEASURED, f"{what} is clipped to a path the check can't measure"
    if clip is not None:
        left, bottom, right, top = clip
        x0, y0, x1, y1 = _get_bounds((0, 0, 1, 1), placed)
        held = (
            left <= x0 + PLACEMENT_TOLERANCE,
            bottom <= y0 + PLACEMENT_TOLERANCE,
            right >= x1 - PLACEMENT_TOLERANCE,
            top >= y1 - PLACEMENT_TOLERANCE,
        )
        assert all(held), f"{what} is clipped to {_rounded(clip)}"
    assert not painted.transparency, (
        f"{what} is painted with {', '.join(painted.transparency)}"
    )
    assert not any(is_hidden(each) for each in painted.optional), (
        f"{what} is in optional content that is off by default"
    )
    image = painted.image
    rgb, alpha, size = expected
    if image.get("/ColorSpace") == Name.DeviceGray:
        # an image whose pixels are gray can have only their gray samples
        gray = rgb[::3]
        _assert_same_bytes(
            rgb,
            bytes(each for each in gray for _ in range(3)),
            f"{what} has gray pixels",
        )
        _assert_samples(image, Name.DeviceGray, 1, size, gray, what)
    else:
        _assert_samples(image, Name.DeviceRGB, 3, size, rgb, what)
    if keeps_alpha and alpha is not None:
        mask = image.get(SMask)
        assert isinstance(mask, Stream), f"{what} has no soft mask"
        _assert_samples(mask, Name.DeviceGray, 1, size, alpha, f"the mask of {what}")
    else:
        assert SMask not in image, f"{what} has a soft mask"
        assert "/Mask" not in image, f"{what} has a mask"


def _overlaps(area, box):
    # whether a filled area, as _get_drawing gives it, covers more of the box,
    # (x, y, width, height), than the tolerance in both directions
    if area is None:
        return True
    left, bottom, right, top = area
    x, y, width, height = box
    return (
        min(right, x + width) - max(left, x) > PLACEMENT_TOLERANCE
        and min(top, y + height) - max(bottom, y) > PLACEMENT_TOLERANCE
    )


def _describe_membership(stream, removed=()):
    # the fully qualified names of the catalog's fields that describe_catalog
    # finds, and each page's annotations, by subtype and, for a widget, full
    # name, without the fields with the names "removed"
    fields = [
        each for each in describe_catalog(stream)["fields"] if each not in removed
    ]
    removed_widgets = {(Widget, each) for each in removed}
    with Pdf.open(BytesIO(stream)) as pdf:
        pages = []
        for page in pdf.pages:
            members = [_describe_member(annot) for annot in page.get(Annots, [])]
            pages.append([each for each in members if each not in removed_widgets])
    return sorted(fields), pages


def _describe_member(annot):
    if annot.get(Subtype) == Name.Widget:
        return Widget, get_full_name(annot)
    return str(annot.get(Subtype)), None


def _get_widgets(page, name):
    # the widgets of the field with this fully qualified name on a page
    return [
        annot
        for annot in page.get(Annots, [])
        if annot.get(Subtype) == Name.Widget and get_full_name(annot) == name
    ]


def _get_inherited(field, key):
    # an entry of a field, or of the nearest of its parents that has it
    while field is not None and key not in field:
        field = field.get(Parent)
    return None if field is None else field[key]


def _assert_same_button(widget, original, name):
    # a widget keeps the type, flags, rectangle, actions and appearance
    # characteristics of a pushbutton, other than its icon and how it fits,
    # and has no value; each PDF has its own cache for _plain
    described, kept = {}, {}
    for key in ("/FT", "/Ff"):
        assert _plain(_get_inherited(widget, key), described) == _plain(
            _get_inherited(original, key), kept
        ), f"{name} changed {key}"
    for key in ("/F", "/Rect"):
        assert _plain(widget.get(key), described) == _plain(original.get(key), kept), (
            f"{name} changed {key}"
        )
    assert describe_actions(widget.get("/A"), _describe_action) == describe_actions(
        original.get("/A"), _describe_action
    ), f"{name} changed its action"
    assert _get_inherited(widget, "/V") is None, f"{name} has a value"
    assert _get_inherited(widget, "/DV") is None, f"{name} has a default value"
    characteristics = [
        {
            key: _plain(value, cache)
            for key, value in each.get("/MK", Dictionary()).items()
            if key not in ("/I", "/IF", "/RI", "/IX")
        }
        for each, cache in ((widget, described), (original, kept))
    ]
    assert characteristics[0] == characteristics[1], f"{name} changed /MK"


def _describe_action(action):
    # an action by its type and its other entries but the actions after it,
    # with the fields that it names by their full names
    described = {}
    return {
        key: (
            describe_targets(value)
            if key in ("/T", Fields)
            else _plain(value, described)
        )
        for key, value in action.items()
        if key != "/Next"
    }


def assert_image_button(
    stream, template, name, image, area, keeps_alpha=True, alpha=None
):
    # each widget of the field of the template with this fully qualified name
    # is still the same pushbutton and has an icon, /MK/I; its normal
    # appearance invokes the icon to paint the pixels of the image file, a
    # path or its bytes, in "area", (x, y, width, height) from the lower left
    # corner of the widget in its own frame, which the template's rotation of
    # the widget, /MK/R, turns on the page, or what the function "area" gives
    # for the width and height of that frame, without clipping them, filling
    # over them later, making them transparent or putting them in optional
    # content that is off, with the image's alpha channel as a soft mask if
    # "keeps_alpha", or the samples "alpha", for an image whose transparency
    # Pillow reads wrong; the widget isn't in such optional content either,
    # any other appearance invokes the icon too, and any rollover or down icon
    # is the icon; the fields, the annotations and what the pages draw are
    # the template's
    expected = _read_image(image, alpha)
    membership = _describe_membership(template)
    assert any((Widget, name) in page for page in membership[1]), f"no {name}"
    assert _describe_membership(stream) == membership, MEMBERSHIP_CHANGED
    assert_catalog_fields(stream, membership[0])
    with Pdf.open(BytesIO(template)) as before, Pdf.open(BytesIO(stream)) as pdf:
        visibility = _get_visibility(pdf), _get_visibility(before)
        for number, (page, original) in enumerate(
            zip(pdf.pages, before.pages, strict=True), 1
        ):
            drawing = _get_page_drawing(page)
            original_drawing = _get_page_drawing(original)
            assert drawing.steps == original_drawing.steps, (
                f"page {number} draws something else"
            )
            _assert_kept_visibility(visibility, drawing, original_drawing, 0, number)
            for widget, kept in zip(
                _get_widgets(page, name), _get_widgets(original, name), strict=True
            ):
                _assert_same_button(widget, kept, name)
                rotation = _get_rotation(kept)
                placed = _get_placement(
                    widget, _get_area(widget, area, rotation), rotation
                )
                _assert_icon(visibility[0], widget, name, placed, expected, keeps_alpha)


def _assert_icon(is_hidden, widget, name, placed, expected, keeps_alpha):
    # "is_hidden" is what _get_visibility gave for the widget's PDF, and
    # "placed" the matrix that paints the picture on the page
    assert "/OC" not in widget or not is_hidden(widget.OC), (
        f"{name} is in optional content that is off by default"
    )
    characteristics = widget.get("/MK", Dictionary())
    icon = characteristics.get("/I")
    assert isinstance(icon, Stream), f"{name} has no icon"
    assert icon.is_indirect, f"the icon of {name} is direct"
    assert icon.get(Subtype) == Name.Form, f"the icon of {name} isn't a form"
    for key in ("/RI", "/IX"):
        if key in characteristics:
            other = characteristics[key]
            assert isinstance(other, Stream), f"the {key} icon of {name} isn't a form"
            assert other.objgen == icon.objgen, (
                f"the {key} icon of {name} isn't the icon"
            )
    appearances = widget.get("/AP", Dictionary())
    assert "/N" in appearances, f"{name} has no normal appearance"
    for state in ("/N", "/R", "/D"):
        if state not in appearances:
            continue
        appearance = appearances[state]
        what = f"the {state} appearance of {name}"
        assert isinstance(appearance, Stream), f"{what} has appearance states"
        drawing = _get_appearance_drawing(widget, appearance)
        painted = drawing.images
        assert len(painted) == 1, f"{what} paints {len(painted)} images"
        picture = painted[0]
        assert any(form.objgen == icon.objgen for form in picture.forms), (
            f"{what} doesn't invoke the icon"
        )
        if state == "/N":
            _assert_picture(is_hidden, picture, placed, expected, keeps_alpha, what)
            x0, y0, x1, y1 = _get_bounds((0, 0, 1, 1), placed)
            box = (x0, y0, x1 - x0, y1 - y0)
            later = [each for at, each in drawing.fills if at > picture.step]
            assert UNMEASURED not in later, (
                f"{what} fills a path over the picture that the check can't measure"
            )
            assert not any(_overlaps(each, box) for each in later), (
                f"{what} fills over the picture"
            )


def describe_widget_entries(stream, name, ignored=()):
    # the entries of each widget of the field with this fully qualified name,
    # in page order, but the "ignored" ones, as describe_annotations
    # describes them
    with Pdf.open(BytesIO(stream)) as pdf:
        pages = {page.obj.objgen: index for index, page in enumerate(pdf.pages)}
        return [
            {
                key: _describe(value, set(), pages)
                for key, value in widget.items()
                if key not in ignored
            }
            for page in pdf.pages
            for widget in _get_widgets(page, name)
        ]


def get_appearance_operations(stream, name):
    # the operations of the normal appearance of the only widget of the field
    # with this fully qualified name, as (operator, operands), with numbers as
    # floats, arrays as lists and other operands as text
    with Pdf.open(BytesIO(stream)) as pdf:
        (widget,) = [each for page in pdf.pages for each in _get_widgets(page, name)]
        return [
            (str(operator), [_get_operand(each) for each in operands])
            for operands, operator in pikepdf.parse_content_stream(widget.AP.N)
        ]


def _get_operand(value):
    # an operand as get_appearance_operations gives it
    if isinstance(value, Array):
        return [_get_operand(each) for each in value]
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    return str(value)


def assert_drawn_image(stream, template, name, image, area=None, alpha=None):
    # the widgets of the field of the template with this fully qualified name
    # are gone, and each page that had them draws what it drew and then
    # paints the pixels of the image file, a path or its bytes, once for each
    # widget, in "area", (x, y, width, height) from the lower left corner of
    # the widget, by default its rectangle, without clipping them, making them
    # transparent or putting them in optional content that is off, with the
    # image's alpha channel as a soft mask, or the samples "alpha", for an
    # image whose transparency Pillow reads wrong; the other fields and
    # annotations, and what the other pages draw, are the template's
    assert_drawn_images(stream, template, [name], image, area, alpha)


def assert_drawn_images(stream, template, names, image, area=None, alpha=None):
    # as assert_drawn_image, for the fields of the template with these fully
    # qualified names, such as copies of one field, which each drew the image
    expected = _read_image(image, alpha)
    membership = _describe_membership(template)
    for name in names:
        assert any((Widget, name) in page for page in membership[1]), f"no {name}"
    _assert_drawn_pages(
        stream,
        template,
        _describe_membership(template, names),
        f"the fields or annotations aren't the template's without {', '.join(names)}",
        lambda _, original: [
            (_get_box(each, area), expected)
            for name in names
            for each in _get_widgets(original, name)
        ],
    )


def assert_drawn_raw_images(stream, template, number, drawings):
    # page "number" of the PDF draws what the template's draws and then
    # paints each of "drawings", (box, image, alpha): the pixels of the image
    # file, a path or its bytes, in the box, (x, y, width, height) on the
    # page, as assert_drawn_image describes, with its alpha channel as a soft
    # mask of its own size, or the samples "alpha" unless they are None; the
    # fields, the annotations and what the other pages draw are the template's
    assert_drawn_raw_pages(stream, template, {number: drawings})


def assert_drawn_raw_pages(stream, template, drawings):
    # as assert_drawn_raw_images, for each page whose number "drawings" maps
    # to what it paints
    expected = {
        number: [(box, _read_image(image, alpha)) for box, image, alpha in each]
        for number, each in drawings.items()
    }
    _assert_drawn_pages(
        stream,
        template,
        _describe_membership(template),
        MEMBERSHIP_CHANGED,
        lambda each, _: expected.get(each, []),
    )


def _describe_image(image):
    # the width, the height, the samples and the object number and generation
    # of the soft mask, or None, of an image XObject
    return (
        int(image.Width),
        int(image.Height),
        image.read_bytes(),
        image.SMask.objgen if Name.SMask in image else None,
    )


def get_page_images(stream, number=1):
    # each image that page "number" of the PDF has as a resource, as
    # _describe_image describes it, sorted by the first three
    with Pdf.open(BytesIO(stream)) as pdf:
        images = pdf.pages[number - 1].get_images(recursive=False).values()
        return sorted(map(_describe_image, images), key=lambda each: each[:3])


def get_icon_images(stream, name):
    # the images that the icons (/MK/I) of the widgets of the field with this
    # fully qualified name paint, each once, as get_page_images describes them
    with Pdf.open(BytesIO(stream)) as pdf:
        images = {}
        for page in pdf.pages:
            for widget in _get_widgets(page, name):
                for each in widget.MK.I.Resources.XObject.values():
                    if each.get(Subtype) == Name.Image:
                        images[each.objgen] = _describe_image(each)
        return sorted(images.values(), key=lambda each: each[:3])


def _assert_drawn_pages(stream, template, membership, message, drawings_on):
    # the PDF's fields and annotations are "membership", or the check fails
    # with "message", and each page draws as _assert_drawn_page describes,
    # painting drawings_on(the page's number, the template's page)
    assert _describe_membership(stream) == membership, message
    assert_catalog_fields(stream, membership[0])
    with Pdf.open(BytesIO(template)) as before, Pdf.open(BytesIO(stream)) as pdf:
        visibility = _get_visibility(pdf), _get_visibility(before)
        for number, (page, original) in enumerate(
            zip(pdf.pages, before.pages, strict=True), 1
        ):
            drawings = drawings_on(number, original)
            _assert_drawn_page(visibility, page, original, drawings, number)


def _assert_drawn_page(visibility, page, original, drawings, number):
    # a page draws what the original draws, with the same parts hidden, after
    # only saving the graphics state, and then paints the image of each of
    # "drawings", (box, image), in its box, where the image is what
    # _read_image read, and nothing else; "visibility" is what _get_visibility
    # gave for the page's PDF and for the original's
    drawing, original_drawing = _get_page_drawing(page), _get_page_drawing(original)
    steps, kept = drawing.steps, original_drawing.steps
    if not drawings:
        assert steps == kept, f"page {number} draws something else"
        _assert_kept_visibility(visibility, drawing, original_drawing, 0, number)
        return
    start = next(
        (
            index
            for index in range(len(steps) - len(kept) + 1)
            if steps[index : index + len(kept)] == kept
        ),
        None,
    )
    assert start is not None, f"page {number} doesn't keep its drawing"
    # a clip or other change before it could hide the original drawing
    assert all(step == ("q", []) for step in steps[:start]), (
        f"page {number} changes the graphics state before its drawing"
    )
    _assert_kept_visibility(visibility, drawing, original_drawing, start, number)
    end = start + len(kept)
    assert not any(
        step[0] in PAINTING_OPERATORS or step[0] == INLINE_IMAGE for step in steps[end:]
    ), f"page {number} paints something other than images"
    new = sorted(
        (each for each in drawing.images if each.step >= end),
        key=lambda each: each.matrix[4:],
    )
    assert len(new) == len(drawings), f"page {number} paints {len(new)} new images"
    for picture, ((x, y, width, height), expected) in zip(
        new, sorted(drawings, key=lambda each: each[0]), strict=True
    ):
        what = f"the image on page {number}"
        placed = (width, 0, 0, height, x, y)
        _assert_picture(visibility[0], picture, placed, expected, True, what)


# what signing a field sets: the Locked flag of its widget, and the form's
# SignaturesExist and AppendOnly signature flags
LOCKED = 1 << 7
SIGNATURE_FLAGS = 3
# the subfilter of a detached PKCS #7 signature, which signs the bytes that
# its /ByteRange covers
DETACHED = Name("/adbe.pkcs7.detached")
# PDF's white-space characters, as a regular expression
WHITE_SPACE = rb"[\x00\t\n\x0c\r ]"


def assert_signature_widget(stream, template, name):
    # each widget of the signature field of the template with this fully
    # qualified name is still the field's widget on its page, with the
    # template's field type, field flags, rectangle, border and appearance
    # characteristics, and the template's annotation flags with Locked
    # added; the field, which had no value, has a signature dictionary as
    # its value, the form's signature flags are 3, and each widget has only
    # the normal appearance that _assert_signature_appearance checks; the
    # fields, the other annotations and what the pages draw are the
    # template's. This checks no bytes or cryptography, as
    # assert_signed_field does
    membership = _describe_membership(template)
    assert any((Widget, name) in page for page in membership[1]), f"no {name}"
    assert _describe_membership(stream) == membership, MEMBERSHIP_CHANGED
    assert_catalog_fields(stream, membership[0])
    assert_page_ownership(stream)
    assert_annotations_preserved(template, stream, [name])
    with Pdf.open(BytesIO(template)) as before, Pdf.open(BytesIO(stream)) as pdf:
        visibility = _get_visibility(pdf), _get_visibility(before)
        for number, (page, original) in enumerate(
            zip(pdf.pages, before.pages, strict=True), 1
        ):
            drawing = _get_page_drawing(page)
            original_drawing = _get_page_drawing(original)
            assert drawing.steps == original_drawing.steps, (
                f"page {number} draws something else"
            )
            _assert_kept_visibility(visibility, drawing, original_drawing, 0, number)
            for widget, kept in zip(
                _get_widgets(page, name), _get_widgets(original, name), strict=True
            ):
                _assert_same_signature_field(widget, kept, name)
                _assert_signature_appearance(visibility[0], widget, name)
        flags = pdf.Root.AcroForm.get("/SigFlags")
        assert flags == SIGNATURE_FLAGS, f"the form's /SigFlags is {flags}, not 3"


def _assert_same_signature_field(widget, original, name):
    # a widget of a signature field keeps the template's field type and
    # flags, rectangle, border and appearance characteristics, and its
    # annotation flags with Locked added, and its field has a signature
    # dictionary as its value, which it didn't have; each PDF has its own
    # cache for _plain
    described, kept = {}, {}
    assert _get_inherited(original, "/FT") == Name.Sig, f"{name} isn't a signature"
    assert _get_inherited(original, "/V") is None, f"the template's {name} is signed"
    value = _get_inherited(widget, "/V")
    assert isinstance(value, Dictionary), f"{name} has no signature dictionary"
    assert value.get(Type, Name.Sig) == Name.Sig, f"the value of {name} isn't /Sig"
    for key in ("/FT", "/Ff"):
        assert _plain(_get_inherited(widget, key), described) == _plain(
            _get_inherited(original, key), kept
        ), f"{name} changed {key}"
    for key in ("/Rect", "/Border", "/BS", "/MK"):
        assert _plain(widget.get(key), described) == _plain(original.get(key), kept), (
            f"{name} changed {key}"
        )
    flags, expected = int(widget.get("/F", 0)), int(original.get("/F", 0)) | LOCKED
    assert flags == expected, f"{name} has the flags {flags}, not {expected}"


def _assert_signature_appearance(is_hidden, widget, name):
    # a signed widget has only a normal appearance, a Form XObject that shows
    # characters in a text rendering mode that paints them and names only
    # resources that it has, other than built-in color spaces, and neither
    # the widget nor the text is in optional content that "is_hidden", which
    # _get_visibility gave for its PDF, hides
    assert "/OC" not in widget or not is_hidden(widget.OC), (
        f"{name} is in optional content that is off by default"
    )
    appearances = widget.get("/AP", Dictionary())
    assert "/N" in appearances, f"{name} has no normal appearance"
    assert "/R" not in appearances, f"{name} has a rollover appearance"
    assert "/D" not in appearances, f"{name} has a down appearance"
    appearance = appearances.N
    what = f"the normal appearance of {name}"
    assert isinstance(appearance, Stream), f"{what} has appearance states"
    assert appearance.get(Subtype) == Name.Form, f"{what} isn't a Form XObject"
    assert "/BBox" in appearance, f"{what} has no /BBox"
    drawing = _get_appearance_drawing(widget, appearance)
    missing = sorted(
        operand[1]
        for step in drawing.steps
        if len(step) > 1 and isinstance(step[1], list)
        for operand in step[1]
        if isinstance(operand, tuple) and operand[:1] == ("missing",)
    )
    assert not missing, f"{what} names resources that it doesn't have: {missing}"
    hidden = _get_hidden_steps(is_hidden, drawing)
    assert any(at not in hidden for at in drawing.texts), f"{what} shows no text"


def assert_signed_field(stream, name, signer, end=None):
    # the revision that ends at "end", by default the end of the PDF, has a
    # field with this fully qualified name whose signature dictionary, /V,
    # is an indirect object with a detached PKCS #7 /SubFilter, whose
    # /ByteRange covers the PDF from its first byte to "end", except for one
    # gap that is exactly the dictionary's own /Contents string; the string
    # holds a DER-encoded CMS object, followed by nothing but zeros, that
    # signs the covered bytes with SHA-256 by the certificate whose SHA-256
    # fingerprint, of its DER, is "signer", hexadecimal text; whether the
    # certificate is trusted isn't checked
    end = len(stream) if end is None else end
    assert 0 < end <= len(stream), f"byte {end} isn't in the PDF"
    # the field, its signature and where they are stored as the signed
    # revision has them, since a later revision can rename, replace or move
    # them
    revision = stream[:end]
    assert re.search(rb"%%EOF(\r\n|\r|\n)?\Z", revision), (
        f"byte {end} doesn't end a revision"
    )
    location, contents, byte_range = _get_signature(revision, name)
    what = f"the signature of {name}"
    assert len(byte_range) == 4, f"{what} has {len(byte_range)} /ByteRange numbers"
    assert all(each >= 0 for each in byte_range), (
        f"the /ByteRange of {what} isn't four counts of bytes"
    )
    start, before, resume, after = byte_range
    assert start == 0, f"{what} doesn't start at byte 0"
    assert 0 < before < resume, f"{what} has spans out of order"
    assert after > 0, f"{what} covers nothing after its gap"
    assert resume + after <= len(stream), f"{what} covers bytes past the end"
    assert resume + after == end, f"{what} covers {resume + after} bytes, not {end}"
    gap = revision[before:resume]
    _assert_own_contents(revision, location, before, resume, what)
    assert re.fullmatch(rb"<([0-9A-Fa-f]{2})*>", gap), (
        f"the gap in {what} isn't a hexadecimal string"
    )
    slot = bytes.fromhex(gap[1:-1].decode())
    assert slot == contents, f"the gap in {what} isn't its /Contents"
    der = slot[: _get_der_length(slot, what)]
    assert not any(slot[len(der) :]), f"{what} has other bytes than zeros after it"
    assert_detached_cms(revision[start:before] + revision[resume:], der, signer, what)


class Revision(NamedTuple):
    # a revision of a PDF, as get_revisions reads it: the byte that ends it,
    # after its %%EOF and end of line, where its cross-reference table
    # starts, the number of each object that the table gives, with its
    # generation and where it is stored, and its trailer, as bytes
    end: int
    start: int
    objects: dict
    trailer: bytes


def get_revisions(stream):
    # the revisions of a PDF, oldest first, read from its bytes rather than
    # with pikepdf or pypdf: from the last startxref, each cross-reference
    # section must be a table (ISO 32000-1, 7.5.4) followed by its trailer,
    # whose /Prev gives where the section of the revision before it starts;
    # that revision ends at the %%EOF after its own startxref
    revisions, end = [], len(stream)
    while True:
        ending = re.search(
            rb"startxref%s+(\d+)%s+%%%%EOF(\r\n|\r|\n)?\Z" % (WHITE_SPACE, WHITE_SPACE),
            stream[:end],
        )
        assert ending, f"byte {end} doesn't end a revision"
        start = int(ending[1])
        assert stream[start : start + 4] == b"xref", (
            f"the revision that ends at byte {end} has no cross-reference table"
        )
        at = stream.index(b"trailer", start)
        tokens = stream[start + 4 : at].split()
        objects, index = {}, 0
        while index < len(tokens):
            first, count = int(tokens[index]), int(tokens[index + 1])
            index += 2
            for number in range(first, first + count):
                position, generation, kind = tokens[index : index + 3]
                index += 3
                if kind == b"n":
                    objects[number] = (int(generation), int(position))
        trailer = stream[at : ending.start()]
        revisions.append(Revision(end, start, objects, trailer))
        previous = re.search(rb"/Prev%s+(\d+)" % WHITE_SPACE, trailer)
        if previous is None:
            return revisions[::-1]
        # so the walk ends, each step goes back
        assert int(previous[1]) < start, (
            f"the /Prev of the revision that ends at byte {end} doesn't go back"
        )
        found = re.compile(
            rb"startxref%s+\d+%s+%%%%EOF(\r\n|\r|\n)?" % (WHITE_SPACE, WHITE_SPACE)
        ).search(stream, int(previous[1]))
        assert found, "the revision before has no end"
        assert found.end() <= start, (
            f"the revision before the one that ends at byte {end} ends after its "
            "cross-reference table"
        )
        end = found.end()


def _get_trailer_entry(trailer, key):
    # the bytes of a trailer entry, such as "1 0 R" for /Root, or None
    entry = re.search(
        rb"/%s%s*(\d+%s+\d+%s+R|\d+|\[[^\]]*\])"
        % (key, WHITE_SPACE, WHITE_SPACE, WHITE_SPACE),
        trailer,
    )
    return None if entry is None else entry[1]


def _get_field_objects(stream, name):
    # the numbers of the field with this fully qualified name and of its
    # widgets: one number when the field is its own widget
    with Pdf.open(BytesIO(stream)) as pdf:
        acroform = pdf.Root.get(AcroForm, Dictionary())
        pending, seen = list(acroform.get(Fields, [])), set()
        while pending:
            field = pending.pop()
            fields, widgets = _split_field_kids(field, seen)
            pending.extend(fields)
            if "/T" in field and get_full_name(field) == name:
                return {each.objgen[0] for each in (field, *widgets)}
    pytest.fail(f"the form has no field named {name}")


def _get_entry_bytes(obj):
    # the bytes of each entry of a dictionary, a reference as "N G R"; pikepdf
    # gives numbers and booleans as Python's, which an array writes
    return {key: Array([obj[key]]).unparse() for key in obj.keys()}  # noqa: SIM118


def _get_field_flags(obj):
    # a field's flags (/Ff), its own or inherited along its /Parent chain
    seen = set()
    while obj is not None and obj.objgen not in seen:
        seen.add(obj.objgen)
        if "/Ff" in obj:
            return int(obj.Ff)
        obj = obj.get("/Parent")
    return 0


def _assert_signing_entries(before, after, numbers, name):
    # each of these objects, the field and widgets of the field with this
    # name, changes from the PDF "before" to the PDF "after" only in the
    # entries that signing changes: its value, which becomes a signature
    # dictionary, the widget's appearance and appearance state, which goes,
    # its flags, which add Locked, and its field flags, which may add
    # ReadOnly
    what = f"the revision that signs {name}"
    with Pdf.open(BytesIO(before)) as old_pdf, Pdf.open(BytesIO(after)) as new_pdf:
        for number in sorted(numbers):
            old, new = old_pdf.get_object(number, 0), new_pdf.get_object(number, 0)
            old_entries, new_entries = _get_entry_bytes(old), _get_entry_bytes(new)
            for key in sorted(old_entries.keys() | new_entries.keys()):
                if old_entries.get(key) == new_entries.get(key) or key == "/AP":
                    continue
                if key == "/V":
                    assert old_entries.get(key, b"[ null ]") == b"[ null ]", (
                        f"{what} changes the value of object {number}"
                    )
                    assert new.V.is_indirect, f"{what} gives object {number} a value"
                elif key == "/AS":
                    assert key not in new_entries, (
                        f"{what} changes the appearance state of object {number}"
                    )
                elif key == "/F":
                    assert int(new.F) == int(old.get("/F", 0)) | 128, (
                        f"{what} changes other flags of object {number} than Locked"
                    )
                elif key == "/Ff":
                    flags = _get_field_flags(old)
                    assert int(new.Ff) in {flags, flags | 1}, (
                        f"{what} changes other field flags of object {number} "
                        "than ReadOnly"
                    )
                else:
                    pytest.fail(f"{what} changes {key} of object {number}")


def assert_signed_revisions(stream, signers):
    # the PDF has one revision for each signer, a pair of a field's fully
    # qualified name and its signer's fingerprint, in order, as
    # assert_signed_field takes them, and each revision's signature covers
    # the PDF from its first byte to the end of that revision, so it covers
    # the revisions before it too. Each revision after the first is an
    # incremental update that stores only its field and the field's widget,
    # which an earlier revision has, changed only as _assert_signing_entries
    # allows, and new objects, and whose trailer has the /Root and /Info of
    # the trailer before it, its first file identifier but not its second, or
    # no /ID after one without it, a larger /Size and a /Prev that gives
    # where the table before it starts
    revisions = get_revisions(stream)
    assert len(revisions) == len(signers), (
        f"the PDF has {len(revisions)} revisions, not {len(signers)}"
    )
    for revision, (name, signer) in zip(revisions, signers, strict=True):
        assert_signed_field(stream, name, signer, revision.end)
    for previous, revision, (name, _) in zip(
        revisions, revisions[1:], signers[1:], strict=False
    ):
        size = int(_get_trailer_entry(previous.trailer, b"Size"))
        changed = {number for number in revision.objects if number < size}
        numbers = _get_field_objects(stream[: revision.end], name)
        assert changed == numbers, (
            f"the revision that signs {name} stores objects {sorted(changed)}"
        )
        _assert_signing_entries(
            stream[: previous.end], stream[: revision.end], numbers, name
        )
        for key in (b"Root", b"Info"):
            assert _get_trailer_entry(revision.trailer, key) == (
                _get_trailer_entry(previous.trailer, key)
            ), f"the revision that signs {name} has another /{key.decode()}"
        assert int(_get_trailer_entry(revision.trailer, b"Size")) > max(
            revision.objects
        ), f"the /Size of the revision that signs {name} doesn't count its objects"
        assert int(_get_trailer_entry(revision.trailer, b"Prev")) == previous.start, (
            f"the /Prev of the revision that signs {name} isn't the table before it"
        )
        before, after = (
            _get_trailer_entry(each, b"ID")
            for each in (previous.trailer, revision.trailer)
        )
        if before is None:
            assert after is None, f"the revision that signs {name} adds an /ID"
            continue
        before, after = (
            re.findall(rb"<([0-9A-Fa-f]*)>", each or b"") for each in (before, after)
        )
        assert len(before) == len(after) == 2, (
            f"the revision that signs {name} or the one before has no two file "
            "identifiers"
        )
        assert after[0] == before[0], f"the revision that signs {name} has another /ID"
        assert after[1] != before[1], (
            f"the revision that signs {name} keeps the second file identifier"
        )


class Modification(NamedTuple):
    # pyHanko's verdict on a signature of a whole PDF, as get_modification
    # gives it: whether it matches the bytes it covers and is valid, the name
    # of the ModificationLevel of the revisions after it, whether the
    # document's DocMDP permissions allow them, and pyHanko's explanation
    intact: bool
    valid: bool
    level: str | None
    docmdp_ok: bool | None
    explanation: str


def get_modification(stream, name):
    # pyHanko's verdict on the signature of the field with this fully
    # qualified name, with the revisions after it, which assert_signed_field
    # doesn't read; the signer isn't trusted, which doesn't change it
    (signature,) = (
        each
        for each in PdfFileReader(BytesIO(stream)).embedded_signatures
        if each.field_name == name
    )
    status = asyncio.run(
        async_validate_pdf_signature(
            signature,
            signer_validation_context=ValidationContext(
                trust_roots=[], allow_fetching=False
            ),
        )
    )
    level = status.modification_level
    return Modification(
        status.intact,
        status.valid,
        None if level is None else level.name,
        status.docmdp_ok,
        str(status.diff_result),
    )


def _get_signature(stream, name):
    # where the signature dictionary of the field with this fully qualified
    # name starts and ends in the PDF's bytes, the bytes of its /Contents and
    # its /ByteRange numbers
    with Pdf.open(BytesIO(stream)) as pdf:
        acroform = pdf.Root.get(AcroForm, Dictionary())
        pending, fields, seen = list(acroform.get(Fields, [])), [], set()
        while pending:
            field = pending.pop()
            pending.extend(_split_field_kids(field, seen)[0])
            if "/T" in field and get_full_name(field) == name:
                fields.append(field)
        assert len(fields) == 1, f"the form has {len(fields)} fields named {name}"
        (field,) = fields
        assert _get_inherited(field, "/FT") == Name.Sig, f"{name} isn't a signature"
        value = _get_inherited(field, "/V")
        assert isinstance(value, Dictionary), f"{name} has no signature dictionary"
        assert value.is_indirect, f"the signature dictionary of {name} is direct"
        assert value.get("/SubFilter") == DETACHED, (
            f"the signature of {name} isn't {DETACHED}"
        )
        entries = {key: value.get(key) for key in (ByteRange, Contents)}
        for key, entry in entries.items():
            assert entry is not None, f"the signature of {name} has no {key}"
            assert not entry.is_indirect, (
                f"the {key} of the signature of {name} isn't direct"
            )
        range_entry, contents_entry = entries[ByteRange], entries[Contents]
        assert isinstance(range_entry, Array), (
            f"the /ByteRange of the signature of {name} isn't an array"
        )
        assert isinstance(contents_entry, pikepdf.String), (
            f"the /Contents of the signature of {name} isn't a string"
        )
        number, generation = value.objgen
        # the numbers as plain integers, which outlive the open PDF; an entry
        # that isn't an integer becomes -1, which isn't a count of bytes either
        byte_range = [each if type(each) is int else -1 for each in range_entry]
        contents = bytes(contents_entry)
    # pikepdf doesn't give where an object is stored, so read it from the
    # cross-reference table that pypdf reads
    offset = PdfReader(BytesIO(stream)).xref.get(generation, {}).get(number)
    assert offset is not None, f"the signature of {name} isn't stored as an object"
    header = rb"%d%s+%d%s+obj" % (number, WHITE_SPACE, generation, WHITE_SPACE)
    assert re.match(header, stream[offset:]), (
        f"the cross-reference table doesn't give where the signature of {name} is"
    )
    finish = stream.find(b"endobj", offset)
    assert finish != -1, f"the signature of {name} doesn't end"
    return (offset, finish), contents, byte_range


def _assert_own_contents(stream, location, before, resume, what):
    # the gap from byte "before" to "resume" is in the signature dictionary
    # that starts and ends at "location", right after its /Contents key
    start, finish = location
    assert start < before < resume <= finish, (
        f"the gap in {what} isn't in its signature dictionary"
    )
    assert re.search(rb"/Contents%s*\Z" % WHITE_SPACE, stream[start:before]), (
        f"the gap in {what} doesn't follow /Contents"
    )


def _get_der_length(slot, what):
    # the number of bytes of the DER-encoded sequence that the bytes start
    # with: its tag, its length, which takes one byte or, after a byte that
    # counts them, up to four, and its content
    assert slot[:1] == b"\x30", f"{what} doesn't hold a DER sequence"
    if slot[1] < 0x80:
        size, count = slot[1], 0
    else:
        count = slot[1] & 0x7F
        assert 1 <= count <= 4, f"{what} doesn't give a DER length"
        size = int.from_bytes(slot[2 : 2 + count], "big")
    length = 2 + count + size
    assert length <= len(slot), f"{what} is longer than its /Contents"
    return length


def assert_detached_cms(covered, der, signer, what="the signature"):
    # the DER is a detached CMS object with one signer, whose certificate
    # has the SHA-256 fingerprint "signer", that signs the covered bytes with
    # SHA-256 and lists SHA-256 alone as its signers' digest algorithms;
    # pyHanko checks the digest and the signature, without any certificate
    # to trust or going online. No signature covers that list, and pyHanko
    # ignores it, but Poppler and OpenSSL reject a signature whose list
    # leaves out its digest algorithm, or is empty
    content = cms.ContentInfo.load(der, strict=True)
    assert content["content_type"].native == "signed_data", (
        f"{what} doesn't hold signed data"
    )
    signed_data = content["content"]
    assert signed_data["encap_content_info"]["content"].native is None, (
        f"{what} isn't detached"
    )
    signers = signed_data["signer_infos"]
    assert len(signers) == 1, f"{what} has {len(signers)} signers"
    digest = signers[0]["digest_algorithm"]["algorithm"].native
    assert digest == "sha256", f"{what} uses {digest}, not SHA-256"
    algorithms = [each["algorithm"].native for each in signed_data["digest_algorithms"]]
    assert algorithms == ["sha256"], (
        f"{what} lists the digest algorithms {algorithms}, not SHA-256 alone"
    )
    status = asyncio.run(
        async_validate_detached_cms(
            covered,
            signed_data,
            signer_validation_context=ValidationContext(
                trust_roots=[], allow_fetching=False
            ),
        )
    )
    assert status.intact, f"{what} doesn't match the covered bytes"
    assert status.valid, f"{what} isn't valid"
    fingerprint = sha256(status.signing_cert.dump()).hexdigest()
    assert fingerprint == signer, f"{what} is by {fingerprint}, not {signer}"


def describe_cms(der):
    # what a DER-encoded CMS object holds, as asn1crypto reads it: the
    # SHA-256 fingerprints of its certificates, in order, whether it leaves
    # out the content, its signer's digest algorithm, the digest algorithms
    # it lists for its signers, its signer's signature algorithm and the
    # names of the signer's signed and unsigned attributes
    signed_data = cms.ContentInfo.load(der, strict=True)["content"]
    (signer,) = signed_data["signer_infos"]
    return {
        "certificates": [
            sha256(each.chosen.dump()).hexdigest()
            for each in signed_data["certificates"]
        ],
        "detached": signed_data["encap_content_info"]["content"].native is None,
        "digest": signer["digest_algorithm"]["algorithm"].native,
        "digest_algorithms": [
            each["algorithm"].native for each in signed_data["digest_algorithms"]
        ],
        "signature": signer["signature_algorithm"].signature_algo,
        "signed_attributes": [each["type"].native for each in signer["signed_attrs"]],
        "unsigned_attributes": [
            each["type"].native for each in signer["unsigned_attrs"] or []
        ],
    }


def get_signing_time(der):
    # the signing time of the only signer of a DER-encoded CMS object, as
    # asn1crypto reads it: how it is encoded, "utc_time" or "generalized_time",
    # and the time, in UTC; None when the signer has none
    signed_data = cms.ContentInfo.load(der, strict=True)["content"]
    (signer,) = signed_data["signer_infos"]
    times = [
        each["values"][0]
        for each in signer["signed_attrs"]
        if each["type"].native == "signing_time"
    ]
    if not times:
        return None
    (time,) = times
    return time.name, time.native


def assert_hides_secrets(error, *secrets):
    # none of the secrets, text or bytes, is in the error as Python prints
    # it, with its traceback, cause and context, or in the arguments of the
    # error or of its cause and context: not as it is, as repr() escapes it,
    # without its quotes and b prefix, or as a list of its byte values, as a
    # Rust error such as NulError shows it; a text secret is also looked for
    # as its UTF-8 bytes, and a secret of a few bytes could match other text
    printed = "".join(traceback.format_exception(error))
    chained, pending = [], [error]
    while pending:
        each = pending.pop()
        chained.append(each)
        pending.extend(
            other for other in (each.__cause__, each.__context__) if other is not None
        )
    for secret in secrets:
        if isinstance(secret, str):
            text, raw = secret, secret.encode("utf-8", "surrogatepass")
        else:
            text, raw = secret.decode("latin-1"), secret
        forms = {text, repr(text)[1:-1], repr(raw)[2:-1], str(list(raw))[1:-1]}
        for form in forms:
            assert form not in printed, "the printed error shows a secret"
        for each in chained:
            assert all(
                argument not in (text, raw)
                and not any(form in str(argument) for form in forms)
                for argument in each.args
            ), f"{type(each).__name__} holds a secret"


def assert_ready_to_sign(stream):
    # the form doesn't ask viewers to draw its fields, with /NeedAppearances
    # true, and each widget on a page of a text or choice field whose value,
    # its own or inherited, isn't empty has a normal appearance stream: /AP/N,
    # or the state of /N that /AS selects; a field without a value may lack
    # one. #2392 signs only such a PDF, since a signature covers the
    # appearances, and a viewer that draws a field could show what it
    # doesn't cover
    problems = []
    with Pdf.open(BytesIO(stream)) as pdf:
        acroform = pdf.Root.get(AcroForm, Dictionary())
        if acroform.get("/NeedAppearances") is True:
            problems.append("the form sets /NeedAppearances")
        for number, page in enumerate(pdf.pages, 1):
            for annot in page.get(Annots, []):
                if annot.get(Subtype) != Name.Widget or _get_inherited(
                    annot, "/FT"
                ) not in (Name.Tx, Name.Ch):
                    continue
                value = _get_inherited(annot, "/V")
                if not _is_empty(value) and not _has_normal_stream(annot):
                    problems.append(
                        f"{get_full_name(annot)} on page {number} has a value but "
                        "no normal appearance"
                    )
    assert not problems, "; ".join(problems)


def _is_empty(value):
    # whether a field's value is missing or has no text
    if value is None:
        return True
    if isinstance(value, pikepdf.String):
        # decoded, so that a UTF-16BE string with only its byte order mark
        # is empty too
        return str(value) == ""
    if isinstance(value, Array):
        return all(_is_empty(each) for each in value)
    if isinstance(value, Stream):
        return value.read_bytes() == b""
    return False


def _has_normal_stream(annot):
    # whether a widget has a normal appearance stream, /AP/N, or a state of
    # /N that /AS selects
    appearances = annot.get("/AP")
    if not isinstance(appearances, Dictionary):
        return False
    normal = appearances.get("/N")
    if isinstance(normal, Stream):
        return True
    state = annot.get("/AS")
    return (
        isinstance(normal, Dictionary)
        and isinstance(state, Name)
        and isinstance(normal.get(state), Stream)
    )


# Typer colors its output in GitHub Actions, which splits the text matched
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def assert_cli_error(result, *expected_messages, output_path=None, exit_code=2):
    assert result.exit_code == exit_code
    # reported by the CLI, not raised from it
    assert isinstance(result.exception, SystemExit)
    output = ANSI_ESCAPE.sub("", result.output)
    for message in expected_messages:
        assert message in output
    if output_path is not None:
        assert not os.path.exists(output_path)


BUILTIN_ERRORS = (ValueError, TypeError, AttributeError, NotImplementedError, OSError)


def assert_error_category(error, category, builtin):
    # one of the documented categories, and exactly the built-in exception
    # raised before they existed, so no other `except` clause catches it now
    assert isinstance(error, PyPDFFormError)
    assert isinstance(error, category)
    assert getattr(PyPDFForm, category.__name__) is category
    assert [each for each in BUILTIN_ERRORS if isinstance(error, each)] == [builtin]


def record_loads(monkeypatch):
    # the key of each DigitalSignature.load call, and the IDs it loaded
    loads = []
    original = DigitalSignature.load

    def load(self, key):
        identity = original(self, key)
        loads.append((key, identity))
        return identity

    monkeypatch.setattr(DigitalSignature, "load", load)
    return loads


def assert_forgotten(loads):
    # every ID that record_loads recorded forgot its private key
    for _, identity in loads:
        with pytest.raises(InvalidOperationError):
            identity.sign(b"data", SIGNING_TIME)


def find_secrets(roots, *secrets):
    # the secrets that these objects refer to, directly or through other
    # objects, as garbage collection sees references: text or bytes that a
    # text or bytes object holds, text also as UTF-8, and classes that an
    # object is an instance of; classes, functions and modules are shared
    # code, which isn't followed
    found, seen, pending = set(), set(), list(roots)
    kinds = tuple(secret for secret in secrets if isinstance(secret, type))
    texts = [secret for secret in secrets if isinstance(secret, str)]
    # each secret that bytes can hold, and how they hold it
    raw = [(secret, secret) for secret in secrets if isinstance(secret, bytes)]
    raw += [(text, text.encode()) for text in texts]
    while pending:
        obj = pending.pop()
        if id(obj) in seen or isinstance(obj, (type, FunctionType, ModuleType)):
            continue
        seen.add(id(obj))
        found.update(kind for kind in kinds if isinstance(obj, kind))
        if isinstance(obj, str):
            found.update(text for text in texts if text in obj)
        elif isinstance(obj, (bytes, bytearray, memoryview)):
            data = bytes(obj)
            found.update(secret for secret, form in raw if form in data)
        else:
            pending.extend(get_referents(obj))
    return found


def assert_wrapper_unchanged(pdf, stream, widgets, data):
    # the wrapper has the PDF, the widget objects and the values it had
    assert pdf.read() == stream
    assert pdf.widgets == widgets
    assert all(pdf.widgets[key] is widget for key, widget in widgets.items())
    assert pdf.data == data


# pypdf 7 limits the tokens it parses in a content stream; earlier versions,
# such as the lowest supported, don't, so their limit can't be lowered
requires_parsing_limit = pytest.mark.skipif(
    not hasattr(get_configuration(), "stream_parsing_work_maximum_count"),
    reason="pypdf has no limit of tokens per content stream",
)


def inject_write_failure(monkeypatch, failure):
    # makes writing a PDF fail with "injected <failure> failure": "hook" in a
    # queued font size change, "appearance" in generating an appearance,
    # "write" by writing only part of the temporary file, "close" in flushing
    # it, or else in moving it to its destination, where removing it then
    # fails once, as when Windows treats it as read-only
    error = OSError(f"injected {failure} failure")

    def fail(*_args):
        raise error

    if failure == "hook":
        monkeypatch.setattr(
            "PyPDFForm._lib.operations.style.text.update_text_field_font_size", fail
        )
    elif failure == "appearance":
        CacheControl.clear()
        monkeypatch.setattr(AcroFormField, "generate_appearance", fail)
    elif failure in ("write", "close"):
        temporary_file = egress.NamedTemporaryFile

        @contextmanager
        def failing_temporary_file(**kwargs):
            with temporary_file(**kwargs) as temporary:
                if failure == "write":
                    real_write = temporary.write
                    monkeypatch.setattr(
                        temporary, "write", lambda content: real_write(content[:10])
                    )
                else:
                    monkeypatch.setattr(temporary.file, "flush", fail)
                yield temporary

        monkeypatch.setattr(egress, "NamedTemporaryFile", failing_temporary_file)
    else:
        monkeypatch.setattr(egress.os, "replace", fail)
        real_unlink = os.unlink

        def readonly_unlink(path):
            # Exercise cleanup when Windows treats the temporary file as read-only.
            monkeypatch.setattr(egress.os, "unlink", real_unlink)
            raise PermissionError(path)

        monkeypatch.setattr(egress.os, "unlink", readonly_unlink)


def record_page_builds(monkeypatch, delay=0):
    # the index of each page that `pages` builds, in order; pages that earlier
    # tests built aren't reused. A delay makes each build take that many
    # seconds, so threads can take a page while another builds it
    builds = []
    build = PageSplitter.get_page_stream

    def record(self, index):
        builds.append(index)
        time.sleep(delay)
        return build(self, index)

    monkeypatch.setattr(PageSplitter, "get_page_stream", record)
    PyPDFForm.CacheControl.clear()
    return builds


def record_reads_and_writes(monkeypatch, source):
    # how many times pypdf or pikepdf reads the PDF "source", and how many times
    # pypdf writes a PDF
    counts = Counter()

    def is_source(stream):
        return isinstance(stream, BytesIO) and stream.getvalue() == source

    read = PdfReader.__init__
    monkeypatch.setattr(
        PdfReader,
        "__init__",
        lambda self, stream, *args, **kwargs: (
            counts.update(reads=is_source(stream))
            or read(self, stream, *args, **kwargs)
        ),
    )
    open_pdf = Pdf.open
    monkeypatch.setattr(
        Pdf,
        "open",
        staticmethod(
            lambda stream, *args, **kwargs: (
                counts.update(reads=is_source(stream))
                or open_pdf(stream, *args, **kwargs)
            )
        ),
    )
    write = PdfWriter.write
    monkeypatch.setattr(
        PdfWriter,
        "write",
        lambda self, stream: counts.update(writes=1) or write(self, stream),
    )
    PyPDFForm.CacheControl.clear()
    return counts


def count_calls(monkeypatch, stream, owner, name):
    # how many times sharing the inline widgets and parents of the PDF "stream"
    # calls the method "name" of the class "owner", such as resolving an
    # indirect reference, which grows with the values it reads
    writer = PdfWriter(BytesIO(stream))
    counts = Counter()
    method = getattr(owner, name)
    with monkeypatch.context() as patch:
        patch.setattr(
            owner,
            name,
            lambda *args: counts.update(calls=1) or method(*args),
        )
        share_inline_objects(writer)
    return counts["calls"]


def shared_inline(stream):
    # a writer of the PDF "stream", with its inline widgets and parents shared
    writer = PdfWriter(BytesIO(stream))
    share_inline_objects(writer)
    return writer
