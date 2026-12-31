import os
import re
import warnings
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from io import BytesIO
from types import SimpleNamespace

import pikepdf
import pytest
from cryptography.utils import CryptographyDeprecationWarning
from packaging.version import Version
from pikepdf import Dictionary, Name
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import (
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from PyPDFForm import (
    DigitalSignature,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.pypdf.adapter import incremental_writer, write_increment
from PyPDFForm._lib.core.errors import OutputOSError
from PyPDFForm._lib.operations import output, sign
from PyPDFForm._lib.operations.sign import sign_field, sign_fields
from PyPDFForm._lib.operations.sign_checks import check_appended, check_document
from PyPDFForm._lib.wrapper import fill as wrapper_fill
from tests.support.builders import (
    SIGNING_TIME,
    build_signature_form,
    edit_pdf,
    get_field,
    get_fingerprint,
    make_signer_id,
    split_widgets,
    with_split_widgets,
)
from tests.support.checks import (
    get_modification,
    assert_drawn_image,
    assert_error_category,
    assert_signed_field,
    assert_signed_revisions,
    assert_wrapper_unchanged,
    get_revisions,
)

with warnings.catch_warnings():
    # pyHanko's signers import cryptography's DSA keys, which cryptography 51
    # deprecates; these tests don't use DSA
    warnings.filterwarnings(
        "ignore", "DSA is deprecated", CryptographyDeprecationWarning
    )
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers

# pyHanko 0.38.3 finds where the structure tree refers to a widget through
# its usage map, so it explains a changed widget that a structure element's
# /K array refers to; 0.38.2, which the tests still support, explains only a
# reference that is the element's /K itself
PYHANKO_FINDS_TAGGED_WIDGETS = Version(version("pyhanko")) >= Version("0.38.3")

# the signer of each field of the forms below
SIGNERS = {
    "Signature17": "John Doe",
    "Signature19": "Jane Roe",
    "signature": "Jane Roe",
    "second": "John Doe",
    "third": "Alex Poe",
    "": "John Doe",
    "group.third": "Alex Poe",
}


def _three_fields():
    # a blank page with three empty signature fields
    return build_signature_form(
        Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
        Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
    ).read()


def _sign(stream, order, **options):
    # signs the fields in this order, each with the ID of its signer
    fields = [(key, DigitalSignature(make_signer_id(SIGNERS[key]))) for key in order]
    return sign_fields(stream, fields, **options)


def _signers(order):
    return [(key, get_fingerprint(SIGNERS[key])) for key in order]


def _with_changed_identifier(stream, revision):
    # the PDF with the last hexadecimal digit of the second file identifier
    # in this revision's trailer changed, a byte that only this revision and
    # the ones after it cover
    trailer = stream.rindex(b"trailer", 0, revision.end)
    digit = stream.index(b"> ]", trailer) - 1
    changed = bytearray(stream)
    changed[digit] = ord("1") if changed[digit] != ord("1") else ord("2")
    return bytes(changed)


def _record_loads(monkeypatch):
    # the key of each DigitalSignature.load call, and the IDs it loaded
    loads = []
    original = DigitalSignature.load

    def load(self, key):
        identity = original(self, key)
        loads.append((key, identity))
        return identity

    monkeypatch.setattr(DigitalSignature, "load", load)
    return loads


def _assert_forgotten(loads):
    # every loaded ID forgot its private key
    for _, identity in loads:
        with pytest.raises(InvalidOperationError):
            identity.sign(b"data", SIGNING_TIME)


def _read_signing_time(stream, name):
    # the /M of the signature of the field with this name, as a datetime
    for field in (PdfReader(BytesIO(stream)).get_fields() or {}).values():
        if field.get("/T") == name:
            when = field["/V"].get_object()["/M"]
            break
    else:
        pytest.fail(f"no field {name}")
    match = re.fullmatch(r"D:(\d{14})([+-])(\d{2})'(\d{2})'", when)
    assert match, when
    sign_of = 1 if match[2] == "+" else -1
    zone = sign_of * timedelta(hours=int(match[3]), minutes=int(match[4]))
    return datetime.strptime(match[1], "%Y%m%d%H%M%S").replace(tzinfo=UTC) - zone


@pytest.fixture
def batch_fill(monkeypatch):
    # lets a fill sign up to three fields, as #2395 will for every fill
    monkeypatch.setattr(wrapper_fill, "_SIGNING_LIMIT", 3)


# Appending revisions
def test_second_signature_keeps_first_revision(sample_template_with_full_key):
    john = DigitalSignature(make_signer_id("John Doe"))
    jane = DigitalSignature(make_signer_id("Jane Roe"))

    first = sign_field(
        sample_template_with_full_key, "Signature17", john, when=SIGNING_TIME
    )
    second = sign_fields(
        sample_template_with_full_key,
        [("Signature17", john), ("Signature19", jane)],
        when=SIGNING_TIME,
    )

    assert second.startswith(first)
    assert len(second) > len(first)
    assert PdfWrapper(second).read() == second
    assert_signed_revisions(second, _signers(["Signature17", "Signature19"]))


@pytest.mark.parametrize(
    "order", [["Signature17", "Signature19"], ["Signature19", "Signature17"]]
)
def test_sign_two_fields_in_order(sample_template_with_full_key, order):
    signed = _sign(sample_template_with_full_key, order)

    assert_signed_revisions(signed, _signers(order))
    with pikepdf.open(BytesIO(signed)) as reopened:
        assert reopened.check_pdf_syntax() == []


@pytest.mark.parametrize(
    "order",
    [
        ["signature", "second", "third"],
        ["third", "signature", "second"],
        ["second", "third", "signature"],
    ],
)
def test_sign_three_fields_in_order(order):
    signed = _sign(_three_fields(), order)

    assert_signed_revisions(signed, _signers(order))
    with pikepdf.open(BytesIO(signed)) as reopened:
        assert reopened.check_pdf_syntax() == []
    assert PdfWrapper(signed).read() == signed


@pytest.mark.parametrize("readonly", [False, True])
@pytest.mark.parametrize("split", ["Signature17", "Signature19"])
def test_sign_field_with_separate_widget(
    sample_template_with_full_key, split, readonly
):
    # the field holds the value and its kid widget the appearance, so the
    # later revision can store both, and the field's flags with readonly
    order = ["Signature17", "Signature19"]
    template = with_split_widgets(sample_template_with_full_key, split, 1)

    signed = _sign(template, order, readonly=readonly)

    assert_signed_revisions(signed, _signers(order))
    assert PdfWrapper(signed).widgets[split].readonly is readonly


def test_sign_fields_without_file_identifiers():
    # a PDF whose trailer has no /ID gets none; the trailer follows the
    # table, so blanks keep every offset
    template = _three_fields()
    identifiers = re.search(rb"/ID ?\[[^\]]*\]", template)
    assert identifiers
    template = template.replace(identifiers[0], b" " * len(identifiers[0]))
    order = ["signature", "second"]

    signed = _sign(template, order)

    assert b"/ID" not in signed
    assert_signed_revisions(signed, _signers(order))


def _with_own_widget_flags(stream, name):
    # the field with this name holds its value and Required, and its kid
    # widget has field flags of its own, none
    def change(pdf):
        field = get_field(pdf, name)
        (widget,) = field.Kids
        field.Ff = 2
        widget.Ff = 0

    return edit_pdf(with_split_widgets(stream, name, 1), change)


@pytest.mark.parametrize("name", ["Signature17", "Signature19"])
def test_readonly_on_field_and_flagged_widget(sample_template_with_full_key, name):
    # PDF viewers read the field's flags and PyPDFForm the widget's own
    # first, so both become read-only, each keeping its other flags
    order = ["Signature17", "Signature19"]
    template = _with_own_widget_flags(sample_template_with_full_key, name)

    signed = _sign(template, order, readonly=True)

    assert_signed_revisions(signed, _signers(order))
    with pikepdf.open(BytesIO(signed)) as pdf:
        field = get_field(pdf, name)
        assert int(field.Ff) == 3
        assert int(field.Kids[0].Ff) == 1
    assert (PdfReader(BytesIO(signed)).get_fields() or {})[name]["/Ff"] == 3
    assert PdfWrapper(signed).widgets[name].readonly is True


def _with_unnamed_field_in_group():
    # the three fields, with "second" split into a field without a name and
    # a kid widget with field flags of its own, none, and that field and
    # "third" the kids of a field "group", whose flags they share
    def change(pdf):
        second, third = get_field(pdf, "second"), get_field(pdf, "third")
        (widget,) = split_widgets(pdf, second)
        widget.Ff = 0
        del second.T
        group = pdf.make_indirect(
            Dictionary(T="group", Kids=pikepdf.Array([second, third]))
        )
        second.Parent = group
        third.Parent = group
        kids = {second.objgen, third.objgen}
        pdf.Root.AcroForm.Fields = pikepdf.Array(
            [each for each in pdf.Root.AcroForm.Fields if each.objgen not in kids]
            + [group]
        )

    return edit_pdf(_three_fields(), change)


@pytest.mark.parametrize("order", [["", "group.third"], ["group.third", ""]])
def test_readonly_keeps_shared_parent(order):
    # a field without a name gets ReadOnly in its own flags, never in its
    # parent's, which would make "third" read-only before its turn
    template = _with_unnamed_field_in_group()

    signed = _sign(template, order, readonly=True, use_full_widget_name=True)

    # the field without a name has no fully qualified name to find it by
    revisions = get_revisions(signed)
    assert len(revisions) == 2
    named = order.index("group.third")
    key, signer = _signers(order)[named]
    assert_signed_field(signed, key, signer, revisions[named].end)
    first = PdfWrapper(
        signed[: get_revisions(signed)[0].end], use_full_widget_name=True
    )
    assert first.widgets[order[1]].readonly is not True
    reopened = PdfWrapper(signed, use_full_widget_name=True)
    assert all(reopened.widgets[key].readonly is True for key in order)
    with pikepdf.open(BytesIO(signed)) as pdf:
        (group,) = (
            each for each in pdf.Root.AcroForm.Fields if each.get("/T") == "group"
        )
        assert "/Ff" not in group
        unnamed, third = group.Kids
        assert (int(unnamed.Ff), int(unnamed.Kids[0].Ff), int(third.Ff)) == (1, 1, 1)


def test_change_covered_by_all_fails_every_signature():
    order = ["signature", "second", "third"]
    signed = _sign(_three_fields(), order)
    revisions = get_revisions(signed)
    changed = bytearray(signed)
    # the header's minor version, which every signature covers
    changed[7] = ord("5") if changed[7] != ord("5") else ord("4")

    for revision, (name, signer) in zip(revisions, _signers(order), strict=True):
        with pytest.raises(AssertionError, match="doesn't match the covered bytes"):
            assert_signed_field(bytes(changed), name, signer, revision.end)


def test_change_in_later_revision_keeps_earlier_signatures():
    order = ["signature", "second", "third"]
    signers = _signers(order)
    signed = _sign(_three_fields(), order)
    revisions = get_revisions(signed)

    last = _with_changed_identifier(signed, revisions[2])
    assert_signed_field(last, *signers[0], revisions[0].end)
    assert_signed_field(last, *signers[1], revisions[1].end)
    with pytest.raises(AssertionError, match="doesn't match the covered bytes"):
        assert_signed_field(last, *signers[2], revisions[2].end)

    middle = _with_changed_identifier(signed, revisions[1])
    assert_signed_field(middle, *signers[0], revisions[0].end)
    for revision, signer in zip(revisions[1:], signers[1:], strict=True):
        with pytest.raises(AssertionError, match="doesn't match the covered bytes"):
            assert_signed_field(middle, *signer, revision.end)


def test_signing_lists_fields_once(monkeypatch, sample_template_with_full_key):
    # the earlier revisions aren't listed, repaired or written again
    calls = []
    original = sign.sync_writer_fields

    def listed(writer):
        calls.append(writer)
        original(writer)

    monkeypatch.setattr(sign, "sync_writer_fields", listed)

    _sign(sample_template_with_full_key, ["Signature17", "Signature19"])

    assert len(calls) == 1


def test_readonly_on_each_turn(sample_template_with_full_key):
    signed = _sign(
        sample_template_with_full_key, ["Signature17", "Signature19"], readonly=True
    )

    first = signed[: get_revisions(signed)[0].end]
    assert PdfWrapper(first).widgets["Signature17"].readonly is True
    assert PdfWrapper(first).widgets["Signature19"].readonly is not True
    assert PdfWrapper(signed).widgets["Signature19"].readonly is True


def test_each_signature_takes_its_own_time(monkeypatch, sample_template_with_full_key):
    times = iter([SIGNING_TIME, SIGNING_TIME + timedelta(minutes=1)])
    monkeypatch.setattr(sign, "datetime", SimpleNamespace(now=lambda _: next(times)))

    signed = _sign(sample_template_with_full_key, ["Signature17", "Signature19"])

    assert _read_signing_time(signed, "Signature17") == SIGNING_TIME
    assert _read_signing_time(signed, "Signature19") == SIGNING_TIME + timedelta(
        minutes=1
    )


def _tag_widgets(stream, in_array):
    # the PDF with a structure tree (ISO 32000-1, 14.7) that has a Form
    # element for each widget of its first page, whose /K is a reference to
    # the widget (/OBJR), or an array of it
    def change(pdf):
        page = pdf.pages[0]
        document = pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name.Document, K=pikepdf.Array())
        )
        for index, widget in enumerate(page.Annots):
            reference = Dictionary(Type=Name.OBJR, Obj=widget, Pg=page.obj)
            document.K.append(
                pdf.make_indirect(
                    Dictionary(
                        Type=Name.StructElem,
                        S=Name.Form,
                        P=document,
                        K=pikepdf.Array([reference]) if in_array else reference,
                    )
                )
            )
            widget.StructParent = index
        pdf.Root.StructTreeRoot = pdf.make_indirect(
            Dictionary(Type=Name.StructTreeRoot, K=document)
        )
        document.P = pdf.Root.StructTreeRoot
        pdf.Root.MarkInfo = Dictionary(Marked=True)

    return edit_pdf(stream, change)


def _without_structure_tree(stream):
    # the PDF with its structure tree unlinked: from the catalog, the pages
    # and the outline items, whose /SE refers to structure elements; with
    # only the catalog's entry gone, pyHanko still reaches the tree through
    # them, without the root that tells it which links to skip, and takes
    # minutes and gigabytes to list every path to a widget
    def change(pdf):
        del pdf.Root.StructTreeRoot
        for page in pdf.pages:
            if "/StructParents" in page:
                del page.StructParents
        pending = [pdf.Root.Outlines.get("/First")]
        while pending:
            item = pending.pop()
            if item is not None:
                if "/SE" in item:
                    del item.SE
                pending.extend([item.get("/First"), item.get("/Next")])

    return edit_pdf(stream, change)


def _sign_with_pyhanko(stream, name, signer):
    # the PDF with the field signed by pyHanko in an incremental update, with
    # an ID for this signer
    identity = signers.SimpleSigner.load_pkcs12_data(
        make_signer_id(signer), other_certs=None, passphrase=None
    )
    with BytesIO() as output:
        signers.sign_pdf(
            IncrementalPdfFileWriter(BytesIO(stream)),
            signers.PdfSignatureMetadata(field_name=name),
            signer=identity,
            output=output,
        )
        return output.getvalue()


@pytest.mark.parametrize(
    "order", [["Signature17", "Signature19"], ["Signature19", "Signature17"]]
)
def test_untagged_sample_is_form_filling(sample_template_with_full_key, order):
    # without its structure tree, pyHanko explains the sample's later
    # revision as filling in the later field
    template = _without_structure_tree(sample_template_with_full_key)

    signed = _sign(template, order)

    _assert_form_filling(get_modification(signed, order[0]), order[1])


def _assert_form_filling(modification, later):
    # pyHanko's verdict on an earlier signature: the revisions after it
    # fill in only the field "later", which signatures allow
    assert modification[:4] == (True, True, "FORM_FILLING", True)
    assert f"changed_form_fields={{'{later}'}}" in modification.explanation


def _assert_tagged_revision(modification, stream, later):
    # pyHanko's verdict on an earlier signature of a PDF whose structure
    # tree refers to the widget of "later", which a later revision signs,
    # from a structure element's /K array: from 0.38.3 on, form filling;
    # 0.38.2 calls it OTHER, since it can't explain why the widget changed,
    # though the digests verify
    if PYHANKO_FINDS_TAGGED_WIDGETS:
        _assert_form_filling(modification, later)
        return
    (widget,) = _get_widget_numbers(stream, later)
    assert modification[:4] == (True, True, "OTHER", False)
    assert re.search(
        rf"Reference\(idnum={widget}, generation=0\) is also used in "
        r"AbsoluteContext\(path=PathInRevision\('\.Root\.StructTreeRoot\.K"
        r"(\.K(\[\d+\])?)*\.K\[\d+\]\.Obj'\)\)",
        modification.explanation,
    ), modification.explanation


def _get_widget_numbers(stream, name):
    # the object numbers of the widgets named name, on any page
    with pikepdf.open(BytesIO(stream)) as pdf:
        return [
            each.objgen[0]
            for page in pdf.pages
            for each in page.get("/Annots", [])
            if each.get("/T") == name
        ]


@pytest.mark.parametrize("order", [["signature", "second"], ["second", "signature"]])
def test_later_signature_is_form_filling(order):
    # pyHanko validates each signature with the revisions after it: the later
    # one fills in a form field, which a signature allows
    signed = _sign(_three_fields(), order)

    earlier, last = (get_modification(signed, name) for name in order)

    _assert_form_filling(earlier, order[1])
    assert last[:4] == (True, True, "NONE", True)


@pytest.mark.parametrize("in_array", [False, True])
def test_pyhanko_explains_tagged_widget(in_array):
    # a structure element refers to each widget, as its /K or one of the kids
    # in its /K array, which ISO 32000-1 (14.7.2) both allows; pyHanko 0.38.2
    # explains only the first
    template = _tag_widgets(_three_fields(), in_array)

    signed = _sign(template, ["signature", "second"])

    modification = get_modification(signed, "signature")
    if in_array:
        _assert_tagged_revision(modification, signed, "second")
    else:
        _assert_form_filling(modification, "second")


@pytest.mark.parametrize(
    "order", [["Signature17", "Signature19"], ["Signature19", "Signature17"]]
)
def test_pyhanko_verdict_on_tagged_sample(sample_template_with_full_key, order):
    # the sample's structure tree refers to each widget from a /K array;
    # pyHanko judges PyPDFForm's later revision as it judges its own, and the
    # digests and the later signature verify; Acrobat's verdict, which #2395
    # checks, decides
    signed = _sign(sample_template_with_full_key, order)
    by_pyhanko = _sign_with_pyhanko(
        sign_field(
            sample_template_with_full_key,
            order[0],
            DigitalSignature(make_signer_id(SIGNERS[order[0]])),
        ),
        order[1],
        SIGNERS[order[1]],
    )

    for stream in (signed, by_pyhanko):
        _assert_tagged_revision(get_modification(stream, order[0]), stream, order[1])
        assert get_modification(stream, order[1])[:4] == (True, True, "NONE", True)


@pytest.mark.parametrize(
    ("order", "level"),
    [(["signature", "second"], "OTHER"), (["second", "signature"], "FORM_FILLING")],
)
def test_pyhanko_verdict_on_separate_later_widget(order, level):
    # "second" holds its value and its kid widget the appearance; pyHanko
    # 0.38.2 and 0.38.3 approve the later revision's change to the field but
    # not to that widget, through the field's /Kids or the page's /Annots,
    # though the digests verify, for PyPDFForm's revision and for its own;
    # signed first, the field is in the first revision, which nothing
    # judges; Acrobat's verdict, which #2395 checks, decides
    template = with_split_widgets(_three_fields(), "second", 1)
    signed = _sign(template, order)
    by_pyhanko = _sign_with_pyhanko(
        sign_field(
            template, order[0], DigitalSignature(make_signer_id(SIGNERS[order[0]]))
        ),
        order[1],
        SIGNERS[order[1]],
    )

    for stream in (signed, by_pyhanko):
        modification = get_modification(stream, order[0])
        if level == "FORM_FILLING":
            _assert_form_filling(modification, order[1])
            continue
        with pikepdf.open(BytesIO(stream)) as pdf:
            (widget,) = get_field(pdf, "second").Kids
            number = widget.objgen[0]
        assert modification[:4] == (True, True, "OTHER", False)
        for text in (
            rf"Reference\(idnum={number}, generation=0\)",
            r"\.Root\.AcroForm\.Fields\[\d+\]\.Kids\[0\]",
            r"\.Root\.Pages\.Kids\[0\]\.Annots\[\d+\]",
        ):
            assert re.search(text, modification.explanation), modification.explanation


# Digital IDs
def test_one_id_signs_two_fields(monkeypatch, sample_template_with_full_key):
    loads = _record_loads(monkeypatch)
    identity = DigitalSignature(BytesIO(make_signer_id()))

    signed = sign_fields(
        sample_template_with_full_key,
        [("Signature17", identity), ("Signature19", identity)],
    )

    assert [key for key, _ in loads] == ["Signature17"]
    fingerprint = get_fingerprint("Jane Roe")
    assert_signed_revisions(
        signed, [("Signature17", fingerprint), ("Signature19", fingerprint)]
    )
    _assert_forgotten(loads)


def test_ids_load_before_first_signature(monkeypatch, sample_template_with_full_key):
    writes = []
    original = sign.write_signed

    def written(*args):
        writes.append(args)
        return original(*args)

    monkeypatch.setattr(sign, "write_signed", written)
    loads = _record_loads(monkeypatch)

    with pytest.raises(InvalidInputError) as error:
        sign_fields(
            sample_template_with_full_key,
            [
                ("Signature17", DigitalSignature(make_signer_id())),
                ("Signature19", DigitalSignature(b"not an ID")),
            ],
        )

    assert str(error.value).startswith(
        "Cannot parse the digital ID for signature field 'Signature19'"
    )
    assert writes == []
    _assert_forgotten(loads)


def test_reject_two_keys_of_one_field(monkeypatch, sample_template_with_full_key):
    loads = _record_loads(monkeypatch)

    with pytest.raises(InvalidOperationError) as error:
        sign_fields(
            sample_template_with_full_key,
            [
                ("Signature17", DigitalSignature(make_signer_id())),
                ("Signature17", DigitalSignature(make_signer_id("John Doe"))),
            ],
        )

    assert str(error.value) == (
        "Cannot sign signature fields 'Signature17' and 'Signature17' in one fill: "
        "both name the same field."
    )
    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert loads == []


@pytest.mark.parametrize(
    ("entry", "kind", "reason"),
    [
        ("/Lock", "/SigFieldLock", "a lock (/Lock)"),
        ("/SV", "/SV", "seed values (/SV)"),
    ],
)
def test_reject_restricted_later_field(
    monkeypatch, sample_template_with_full_key, entry, kind, reason
):
    # every field is checked before the first is signed
    def restrict(pdf):
        get_field(pdf, "Signature19")[entry] = Dictionary(Type=Name(kind))

    template = edit_pdf(sample_template_with_full_key, restrict)
    loads = _record_loads(monkeypatch)

    with pytest.raises(UnsupportedFeatureError) as error:
        _sign(template, ["Signature17", "Signature19"])

    assert str(error.value) == (
        f"Cannot sign signature field 'Signature19': the field has {reason}, which "
        "PyPDFForm doesn't support."
    )
    assert loads == []


# Failures of a later revision
def test_failed_append_gives_nothing(monkeypatch, sample_template_with_full_key):
    original = sign.write_signed

    def fails_to_append(writer, signature, signer, size, previous=None):
        if previous is not None:
            msg = "Cannot write PDF: the disk is full."
            raise OutputOSError(msg)
        return original(writer, signature, signer, size)

    monkeypatch.setattr(sign, "write_signed", fails_to_append)
    loads = _record_loads(monkeypatch)

    with pytest.raises(OutputError, match="the disk is full"):
        _sign(sample_template_with_full_key, ["Signature17", "Signature19"])

    assert len(loads) == 2
    _assert_forgotten(loads)


def _set_page_mode(writer):
    writer.root_object[NameObject("/PageMode")] = NameObject("/UseOutlines")


def _add_permissions(writer):
    writer.root_object[NameObject("/Perms")] = DictionaryObject()


def _change_earlier_field(writer):
    for page in writer.pages:
        for annotation in page.get("/Annots", []):
            widget = annotation.get_object()
            if widget.get("/T") == "Signature17":
                widget[NameObject("/TU")] = TextStringObject("changed")


@pytest.mark.parametrize(
    "change",
    [_set_page_mode, _add_permissions, _change_earlier_field],
    ids=["catalog", "permissions", "earlier field"],
)
def test_reject_change_to_other_objects(
    monkeypatch, sample_template_with_full_key, change
):
    original = sign.show_signature

    def also_changes(writer, *args):
        original(writer, *args)
        if writer.incremental:
            change(writer)

    monkeypatch.setattr(sign, "show_signature", also_changes)

    with pytest.raises(UnsupportedFeatureError) as error:
        _sign(sample_template_with_full_key, ["Signature17", "Signature19"])

    assert str(error.value) == (
        "Cannot sign signature field 'Signature19': signing it would change other "
        "objects of the PDF than its field and widget."
    )
    assert_error_category(error.value, UnsupportedFeatureError, ValueError)


def _find_widget(writer, name):
    # the widget of the field with this name, its own or its parent's
    for page in writer.pages:
        for annotation in page.get("/Annots", []):
            widget = annotation.get_object()
            parent = widget.get("/Parent")
            if name in (widget.get("/T"), parent and parent.get_object().get("/T")):
                return widget
    pytest.fail(f"no widget of {name}")


def _add_lock(widget):
    field = widget["/Parent"].get_object() if "/Parent" in widget else widget
    field[NameObject("/Lock")] = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/SigFieldLock"),
            NameObject("/Action"): NameObject("/All"),
        }
    )


def _add_seed_values(widget):
    widget[NameObject("/SV")] = DictionaryObject(
        {NameObject("/Type"): NameObject("/SV")}
    )


def _hide(widget):
    widget[NameObject("/F")] = NumberObject(int(widget["/F"]) | 2)


def _require(widget):
    widget[NameObject("/Ff")] = NumberObject(int(widget.get("/Ff", 0)) | 2)


def _set_state(widget):
    widget[NameObject("/AS")] = NameObject("/Off")


def _rename(widget):
    widget[NameObject("/TU")] = TextStringObject("changed")


def _change_after_signature(monkeypatch, name, change, incremental=True):
    # the change, to the field with this name, once its signature dictionary
    # is added, the last step before its value is set: in a revision
    # appended to the first, or otherwise in the first
    original = sign.add_signature

    def changed(writer, entries):
        reference = original(writer, entries)
        if writer.incremental is incremental:
            change(_find_widget(writer, name))
        return reference

    monkeypatch.setattr(sign, "add_signature", changed)


@pytest.mark.parametrize(
    ("split", "change", "readonly"),
    [
        (False, _add_lock, False),
        (True, _add_lock, False),
        (False, _add_seed_values, False),
        (False, _hide, False),
        (False, _require, False),
        (False, _require, True),
        (False, _set_state, False),
        (True, _rename, True),
    ],
    ids=[
        "lock",
        "lock above a separate widget",
        "seed values",
        "hidden",
        "required",
        "required and read-only",
        "appearance state",
        "tooltip of a separate widget",
    ],
)
def test_reject_change_to_signed_field(
    monkeypatch, sample_template_with_full_key, split, change, readonly
):
    # signing a field changes only its value, appearance and flags, even
    # when nothing else of the PDF changes
    template = sample_template_with_full_key
    if split:
        template = with_split_widgets(template, "Signature19", 1)
    _change_after_signature(monkeypatch, "Signature19", change)

    with pytest.raises(UnsupportedFeatureError) as error:
        _sign(template, ["Signature17", "Signature19"], readonly=readonly)

    assert str(error.value) == (
        "Cannot sign signature field 'Signature19': signing it would change other "
        "entries of its field and widget than its value, appearance and flags."
    )
    assert_error_category(error.value, UnsupportedFeatureError, ValueError)


def test_reject_change_to_first_signed_field(
    monkeypatch, sample_template_with_full_key
):
    _change_after_signature(monkeypatch, "Signature17", _add_lock, incremental=False)

    with pytest.raises(UnsupportedFeatureError, match="other entries of its field"):
        _sign(sample_template_with_full_key, ["Signature17", "Signature19"])


def test_verifier_rejects_changed_entries(monkeypatch, sample_template_with_full_key):
    # assert_signed_revisions finds a lock added to the field it signs,
    # though every signature verifies and no other object changed
    order = ["Signature17", "Signature19"]
    monkeypatch.setattr(sign, "_check_entries", lambda *_: None)
    _change_after_signature(monkeypatch, "Signature19", _add_lock)
    signed = _sign(sample_template_with_full_key, order)

    for revision, signer in zip(get_revisions(signed), _signers(order), strict=True):
        assert_signed_field(signed, *signer, revision.end)
    with pytest.raises(pytest.fail.Exception, match="changes /Lock of object"):
        assert_signed_revisions(signed, _signers(order))


def test_verifier_rejects_other_changes(monkeypatch, sample_template_with_full_key):
    # assert_signed_revisions finds a revision that changes another object,
    # though every signature still verifies
    order = ["Signature17", "Signature19"]
    original = sign.show_signature

    def also_changes(writer, *args):
        original(writer, *args)
        if writer.incremental:
            _set_page_mode(writer)

    monkeypatch.setattr(sign, "show_signature", also_changes)
    monkeypatch.setattr(sign, "get_changed_objects", lambda _: [])
    signed = _sign(sample_template_with_full_key, order)

    for revision, signer in zip(get_revisions(signed), _signers(order), strict=True):
        assert_signed_field(signed, *signer, revision.end)
    with pytest.raises(AssertionError, match="the revision that signs Signature19"):
        assert_signed_revisions(signed, _signers(order))


def test_verifier_rejects_unsigned_revision(sample_template_with_full_key):
    # an update after the last signature, which no signature covers, though
    # the earlier signatures still verify
    order = ["Signature17", "Signature19"]
    signed = _sign(sample_template_with_full_key, order)
    writer = incremental_writer(signed)
    _set_page_mode(writer)
    updated = write_increment(writer, signed)

    for revision, signer in zip(get_revisions(signed), _signers(order), strict=True):
        assert_signed_field(updated, *signer, revision.end)
    with pytest.raises(AssertionError, match="the PDF has 3 revisions, not 2"):
        assert_signed_revisions(updated, _signers(order))
    with pytest.raises(AssertionError, match="covers"):
        assert_signed_field(updated, *_signers(order)[1])


def test_revisions_must_go_back(sample_template_with_full_key):
    # a /Prev that gives the table of its own revision ends the walk; the
    # trailer follows its table, so no offset moves
    signed = _sign(sample_template_with_full_key, ["Signature17", "Signature19"])
    last = get_revisions(signed)[-1]
    at = signed.rindex(b"/Prev")
    looped = re.sub(rb"/Prev \d+", b"/Prev %d" % last.start, signed[at:], count=1)

    with pytest.raises(AssertionError, match="doesn't go back"):
        get_revisions(signed[:at] + looped)


def test_reject_rewritten_earlier_revision(monkeypatch, sample_template_with_full_key):
    original = sign.write_signed

    def rewrites(writer, signature, signer, size, previous=None):
        signed = original(writer, signature, signer, size, previous)
        return signed if previous is None else signed.replace(b"%PDF-1.6", b"%PDF-1.7")

    monkeypatch.setattr(sign, "write_signed", rewrites)

    with pytest.raises(OutputError) as error:
        _sign(sample_template_with_full_key, ["Signature17", "Signature19"])

    assert str(error.value) == (
        "Cannot sign signature field 'Signature19': the signed PDF doesn't read "
        "back as signed after the earlier revisions."
    )
    assert_error_category(error.value, OutputError, OSError)


# Checks of a later revision
def test_reject_signature_from_elsewhere(sample_template_with_full_key):
    (target,) = check_document(
        sample_template_with_full_key, ["Signature19"], False, False
    )
    signed = sign_field(
        sample_template_with_full_key,
        "Signature17",
        DigitalSignature(make_signer_id()),
    )

    with pytest.raises(InvalidOperationError) as error:
        # no earlier field of the batch was signed
        check_appended(incremental_writer(signed), "Signature19", target, [], False)

    assert str(error.value) == (
        "Cannot sign signature field 'Signature19': field 'Signature17' already "
        "has a signature."
    )


def test_reject_moved_field(sample_template_with_full_key):
    earlier, target = check_document(
        sample_template_with_full_key, ["Signature17", "Signature19"], False, False
    )
    signed = sign_field(
        sample_template_with_full_key,
        "Signature17",
        DigitalSignature(make_signer_id()),
    )
    moved = target._replace(annotation_index=target.annotation_index + 1)

    with pytest.raises(UnsupportedFeatureError) as error:
        check_appended(
            incremental_writer(signed), "Signature19", moved, [earlier], False
        )

    assert str(error.value) == (
        "Cannot sign signature field 'Signature19': the field changed when an "
        "earlier field was signed."
    )


# Writing an incremental update
def _unsigned_pdf():
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    with BytesIO() as stream:
        writer.write(stream)
        return stream.getvalue()


def test_update_needs_end_of_revision():
    pdf = _unsigned_pdf()

    with pytest.raises(OutputError) as error:
        write_increment(incremental_writer(pdf), pdf + b"trailing")

    assert str(error.value) == (
        "Cannot write PDF: the PDF to update doesn't end with its cross-reference "
        "position."
    )
    assert_error_category(error.value, OutputError, OSError)


def test_update_write_failure(monkeypatch):
    pdf = _unsigned_pdf()
    writer = incremental_writer(pdf)
    writer.root_object[NameObject("/PageMode")] = NameObject("/UseOutlines")

    def fails(*_args):
        msg = "boom"
        raise PyPdfError(msg)

    monkeypatch.setattr(DictionaryObject, "write_to_stream", fails)

    with pytest.raises(OutputError) as error:
        write_increment(writer, pdf)

    assert str(error.value) == "Cannot write PDF: boom"
    assert type(error.value.__cause__) is PyPdfError


def test_update_without_file_identifiers():
    # pypdf writes a new PDF without /ID
    pdf = _unsigned_pdf()
    assert b"/ID" not in pdf
    writer = incremental_writer(pdf)
    writer.root_object[NameObject("/PageMode")] = NameObject("/UseOutlines")

    updated = write_increment(writer, pdf)

    assert updated.startswith(pdf)
    assert b"/ID" not in updated
    assert [len(each.objects) for each in get_revisions(updated)][1:] == [1]
    with pikepdf.open(BytesIO(updated)) as reopened:
        assert reopened.Root.PageMode == "/UseOutlines"
        assert reopened.check_pdf_syntax() == []


def test_update_keeps_odd_first_identifier():
    # a first file identifier that isn't a string stays as it is, and the
    # second becomes a string; the trailer follows the cross-reference table,
    # so no offset moves
    pdf = _unsigned_pdf().replace(b"trailer\n<<\n", b"trailer\n<<\n/ID [ 1 <abcd> ]\n")
    writer = incremental_writer(pdf)
    _set_page_mode(writer)

    updated = write_increment(writer, pdf)

    with pikepdf.open(BytesIO(updated)) as reopened:
        first, second = reopened.trailer.ID
        assert first == 1
        assert len(bytes(second)) == 16
        assert reopened.check_pdf_syntax() == []


# Signing in a fill
@pytest.mark.usefixtures("batch_fill")
def test_fill_signs_two_fields(sample_template_with_full_key, tmp_path):
    pdf = PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)

    pdf.fill(
        {
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
            "Nom Prénom": "Jane Roe",
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
        },
        readonly=True,
    )

    stream = pdf.read()
    assert_signed_revisions(stream, _signers(["Signature19", "Signature17"]))
    first = stream[: get_revisions(stream)[0].end]
    # the later field stayed writable until its own revision
    assert PdfWrapper(first).widgets["Signature17"].readonly is not True
    reopened = PdfWrapper(stream)
    assert all(widget.readonly for widget in reopened.widgets.values())
    assert all(widget.readonly for widget in pdf.widgets.values())
    assert reopened.data["Nom Prénom"] == "Jane Roe"
    assert pdf.data["Signature17"] is None
    assert pdf.data["Signature19"] is None
    path = tmp_path / "signed.pdf"
    pdf.write(path)
    assert path.read_bytes() == stream
    with pytest.raises(InvalidOperationError):
        pdf.fill({"Nom Prénom": "John Doe"})


@pytest.mark.usefixtures("batch_fill")
def test_fill_draws_and_signs_two_fields(image_samples):
    # the drawing and the text are in the first revision, which every
    # signature covers
    pdf = build_signature_form(
        Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
        Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
        Fields.TextField("name", 1, 100, 600),
        generate_appearance_streams=True,
    )
    template = pdf.read()
    pdf.widgets["third"].draw_on_page = True
    pdf.widgets["third"].preserve_aspect_ratio = False
    image = os.path.join(image_samples, "sample_signature.png")

    pdf.fill(
        {
            "name": "Jane Roe",
            "second": DigitalSignature(make_signer_id("John Doe")),
            "third": image,
            "signature": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    stream = pdf.read()
    assert_signed_revisions(stream, _signers(["second", "signature"]))
    assert "third" not in pdf.widgets
    first = stream[: get_revisions(stream)[0].end]
    assert_drawn_image(first, template, "third", image)
    assert PdfWrapper(first).data["name"] == "Jane Roe"


@pytest.mark.usefixtures("batch_fill")
def test_fill_signs_two_fields_by_default(sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key)

    pdf.fill(
        {
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    assert_signed_revisions(pdf.read(), _signers(["Signature17", "Signature19"]))


@pytest.mark.usefixtures("batch_fill")
def test_fill_signs_prefilled_form(pdf_samples):
    pdf = PdfWrapper(
        os.path.join(pdf_samples, "sample_template_filled.pdf"),
        generate_appearance_streams=True,
    ).bulk_create_fields(
        [
            Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
            Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
        ]
    )
    data = pdf.data

    pdf.fill(
        {
            "third": DigitalSignature(make_signer_id("Alex Poe")),
            "second": DigitalSignature(make_signer_id("John Doe")),
        }
    )

    assert_signed_revisions(pdf.read(), _signers(["third", "second"]))
    assert PdfWrapper(pdf.read()).data == data


@pytest.mark.usefixtures("batch_fill")
def test_fill_signs_reopened_form(sample_template_with_full_key):
    filled = (
        PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)
        .fill({"Nom Prénom": "Jane Roe"})
        .read()
    )
    pdf = PdfWrapper(filled, generate_appearance_streams=True)

    pdf.fill(
        {
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    assert_signed_revisions(pdf.read(), _signers(["Signature17", "Signature19"]))
    assert PdfWrapper(pdf.read()).data["Nom Prénom"] == "Jane Roe"


@pytest.mark.usefixtures("batch_fill")
def test_fill_checks_appearances_first(monkeypatch, sample_template_with_full_key):
    # the text value has no appearance stream by default, which blocks every
    # signature before any ID is read
    pdf = PdfWrapper(sample_template_with_full_key)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    loads = _record_loads(monkeypatch)

    with pytest.raises(InvalidOperationError, match="generate_appearance_streams"):
        pdf.fill(
            {
                "Nom Prénom": "Jane Roe",
                "Signature17": DigitalSignature(make_signer_id("John Doe")),
                "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
            }
        )

    assert loads == []
    assert_wrapper_unchanged(pdf, *before)


@pytest.mark.usefixtures("batch_fill")
def test_failed_append_restores_wrapper(monkeypatch, sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    readers = [BytesIO(b"prefix" + make_signer_id(name)) for name in ("A", "B")]
    for each in readers:
        each.seek(len(b"prefix"))
    values = {
        "Nom Prénom": "Jane Roe",
        "Signature17": DigitalSignature(readers[0]),
        "Signature19": DigitalSignature(readers[1]),
    }
    original = sign.write_signed

    def fails_to_append(writer, signature, signer, size, previous=None):
        if previous is not None:
            msg = "Cannot write PDF: the disk is full."
            raise OutputOSError(msg)
        return original(writer, signature, signer, size)

    monkeypatch.setattr(sign, "write_signed", fails_to_append)
    loads = _record_loads(monkeypatch)

    with pytest.raises(OutputError, match="the disk is full"):
        pdf.fill(values, readonly=True)

    # nothing is signed or kept, and the IDs can be read again
    assert_wrapper_unchanged(pdf, *before)
    assert not any(widget.readonly for widget in pdf.widgets.values())
    assert [each.tell() for each in readers] == [len(b"prefix")] * 2
    _assert_forgotten(loads)
    monkeypatch.setattr(sign, "write_signed", original)
    pdf.fill(values, readonly=True)
    assert_signed_revisions(
        pdf.read(),
        [
            ("Signature17", get_fingerprint("A")),
            ("Signature19", get_fingerprint("B")),
        ],
    )


@pytest.mark.usefixtures("batch_fill")
def test_fill_reads_shared_id_once(monkeypatch, sample_template_with_full_key):
    loads = _record_loads(monkeypatch)
    source = BytesIO(make_signer_id())

    pdf = PdfWrapper(sample_template_with_full_key).fill(
        {"Signature17": source, "Signature19": source}
    )

    assert [key for key, _ in loads] == ["Signature17"]
    fingerprint = get_fingerprint("Jane Roe")
    assert_signed_revisions(
        pdf.read(), [("Signature17", fingerprint), ("Signature19", fingerprint)]
    )


@pytest.mark.usefixtures("batch_fill")
def test_fill_lists_fields_once(monkeypatch, sample_template_with_full_key):
    # output processing runs once, for the first revision
    calls = []
    original = output.sync_writer_fields

    def listed(writer):
        calls.append(writer)
        original(writer)

    monkeypatch.setattr(sign, "sync_writer_fields", listed)

    PdfWrapper(sample_template_with_full_key).fill(
        {
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    assert len(calls) == 1
