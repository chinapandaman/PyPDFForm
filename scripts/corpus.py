# -*- coding: utf-8 -*-
"""
Builds the synthetic corpus samples and refreshes pdf_samples/corpus.json.

The synthetic samples cover what the corpus's real-world samples don't:
hidden fields, a deep named hierarchy, shared names, non-widget annotations,
and encryption. They are built with pikepdf, not PyPDFForm, and written to
pdf_samples/input/corpus/ only when their content or encryption changed or
their owner password no longer opens them, so rebuilding doesn't change their
bytes.

Each sample of the manifest keeps its path and source, which are written by
hand. This script reads every sample with tests/support/corpus.py and writes
what it read, so a change to a sample shows in the manifest's diff.

Run it from the repository root with `make corpus`.
"""

import json
import os
from io import BytesIO

import pikepdf
from pikepdf import Array, Dictionary, Encryption, Name, Pdf, String

from tests.support.corpus import (
    MANIFEST,
    SYNTHETIC_SAMPLES,
    features,
    opens_as_owner,
    read_encryption,
    read_sample,
    sample_path,
)

PRODUCER = "PyPDFForm corpus generator (pikepdf)"
PRINT = 1 << 2
HIDDEN = 1 << 1
NO_VIEW = 1 << 5
RADIO = 1 << 15
NO_TOGGLE_TO_OFF = 1 << 14
COMBO = 1 << 17
WIDTH, HEIGHT = 612, 792
# the default appearance of a dropdown, and of a text field that sets none
HELVETICA_DA = "/Helv 10 Tf 0 g"
# the default appearance of the deep hierarchy's applicant fields
COURIER_DA = "/Cour 10 Tf 0 0 1 rg"
# the owner password of the encrypted synthetic sample, which opens without one
OWNER_PASSWORD = "owner"
SOURCES = {
    "maintainer": (
        "Made by the maintainer, in Microsoft Word or with the PDF tool that its "
        "producer names. The maintainer confirmed in PPF-2163 that they may be "
        "redistributed."
    ),
    "us-federal": (
        "Forms of the U.S. Department of State. Works of the U.S. federal "
        "government are in the public domain in the United States, under "
        "17 U.S.C. 105."
    ),
    "synthetic": "Built by scripts/corpus.py with pikepdf. Run `make corpus` to rebuild them.",
}


class Form:
    """A PDF with an AcroForm, built one field at a time."""

    def __init__(self, pages=1):
        super().__init__()
        self.pdf = Pdf.new()
        self.pdf.docinfo["/Producer"] = PRODUCER
        self.helv = self.pdf.make_indirect(
            Dictionary(
                Type=Name.Font,
                Subtype=Name.Type1,
                BaseFont=Name.Helvetica,
                Encoding=Name.WinAnsiEncoding,
            )
        )
        self.zadb = self.pdf.make_indirect(
            Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.ZapfDingbats)
        )
        self.cour = self.pdf.make_indirect(
            Dictionary(
                Type=Name.Font,
                Subtype=Name.Type1,
                BaseFont=Name.Courier,
                Encoding=Name.WinAnsiEncoding,
            )
        )
        for _ in range(pages):
            self.pdf.add_blank_page(page_size=(WIDTH, HEIGHT))
        self.labels = [[] for _ in range(pages)]
        self.fields = Array()
        self.pdf.Root.AcroForm = Dictionary(
            Fields=self.fields,
            DA=String("/Helv 0 Tf 0 g"),
            DR=Dictionary(
                Font=Dictionary(Helv=self.helv, ZaDb=self.zadb, Cour=self.cour)
            ),
        )

    def page(self, index):
        return self.pdf.pages[index]

    def label(self, page, x, y, text):
        self.labels[page].append((x, y, text))

    def appearance(self, width, height, content, font="Helv"):
        resources = Dictionary(
            Font=Dictionary({f"/{font}": getattr(self, font.lower())})
        )
        return self.pdf.make_stream(
            content.encode("latin-1"),
            Type=Name.XObject,
            Subtype=Name.Form,
            BBox=Array([0, 0, width, height]),
            Resources=resources,
        )

    def annotate(self, page, annot):
        annot = self.pdf.make_indirect(annot)
        annot.P = self.page(page).obj
        if "/Annots" not in self.page(page).obj:
            self.page(page).obj.Annots = Array()
        self.page(page).obj.Annots.append(annot)
        return annot

    def node(self, name, parent=None, **entries):
        # a field without a widget, such as a parent of other fields
        field = self.pdf.make_indirect(Dictionary(T=String(name), **entries))
        self.attach(field, parent)
        return field

    def attach(self, field, parent):
        if parent is None:
            self.fields.append(field)
            return
        field.Parent = parent
        if "/Kids" not in parent:
            parent.Kids = Array()
        parent.Kids.append(field)

    def text_appearance(self, width, height, value, da=HELVETICA_DA):
        font = da.split()[0][1:]
        text = (
            (value or "").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        )
        return self.appearance(
            width,
            height,
            f"/Tx BMC q BT {da} 2 {height / 2 - 3:.1f} Td ({text}) Tj ET Q EMC",
            font,
        )

    def text(
        self, page, rect, name=None, parent=None, value=None, flags=PRINT, **entries
    ):
        x, y, width, height = rect
        widget = Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            Rect=Array([x, y, x + width, y + height]),
            F=flags,
            **entries,
        )
        if name is not None:
            widget.T = String(name)
        if parent is None:
            widget.FT = Name.Tx
        if value is not None and name is not None:
            # a widget without a name isn't a field, so its field holds /V
            widget.V = String(value)
        da = str(entries.get("DA", HELVETICA_DA))
        shown = value if value is not None and all(ord(c) < 256 for c in value) else ""
        widget.AP = Dictionary(N=self.text_appearance(width, height, shown, da))
        widget = self.annotate(page, widget)
        self.attach(widget, parent)
        if name is not None:
            self.label(page, x, y + height + 3, name)
        return widget

    def button_states(self, width, height, on):
        check = f"q 0 g BT /ZaDb {height - 4:.1f} Tf 2 2 Td (4) Tj ET Q"
        return Dictionary(
            {
                f"/{on}": self.appearance(width, height, check, "ZaDb"),
                "/Off": self.appearance(width, height, "", "ZaDb"),
            }
        )

    def checkbox(
        self, page, rect, name=None, parent=None, on="Yes", checked=False, flags=PRINT
    ):
        x, y, width, height = rect
        widget = Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            Rect=Array([x, y, x + width, y + height]),
            F=flags,
            AS=Name(f"/{on}") if checked else Name.Off,
            AP=Dictionary(N=self.button_states(width, height, on)),
            MK=Dictionary(CA=String("4")),
        )
        if name is not None:
            widget.T = String(name)
            widget.FT = Name.Btn
            widget.DA = String("/ZaDb 0 Tf 0 g")
            if checked:
                widget.V = Name(f"/{on}")
            self.label(page, x, y + height + 3, name)
        widget = self.annotate(page, widget)
        self.attach(widget, parent)
        return widget

    def buttons(
        self, name, options, selected=None, flags=RADIO | NO_TOGGLE_TO_OFF, **entries
    ):
        # a field whose options are its unnamed widgets, each (page, rect, state)
        field = self.node(name, FT=Name.Btn, Ff=flags, **entries)
        if selected is not None:
            field.V = Name(f"/{selected}")
        for page, rect, state in options:
            self.checkbox(page, rect, parent=field, on=state, checked=state == selected)
        self.label(options[0][0], options[0][1][0], options[0][1][1] + 15, name)
        return field

    def dropdown(self, page, rect, name, options, value=None):
        x, y, width, height = rect
        shown = dict(options).get(value, "")
        widget = Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            Rect=Array([x, y, x + width, y + height]),
            F=PRINT,
            T=String(name),
            FT=Name.Ch,
            Ff=COMBO,
            Opt=Array(
                [Array([String(export), String(text)]) for export, text in options]
            ),
            DA=String(HELVETICA_DA),
            AP=Dictionary(N=self.text_appearance(width, height, shown)),
        )
        if value is not None:
            widget.V = String(value)
        widget = self.annotate(page, widget)
        self.attach(widget, None)
        self.label(page, x, y + height + 3, name)
        return widget

    def finish(self):
        for index, labels in enumerate(self.labels):
            page = self.page(index)
            text = " ".join(
                f"BT /F1 8 Tf {x} {y} Td ({label}) Tj ET" for x, y, label in labels
            )
            page.obj.Contents = self.pdf.make_stream(text.encode("latin-1"))
            page.obj.Resources = Dictionary(Font=Dictionary(F1=self.helv))
        return self.pdf


def hidden_fields():
    # widgets with the Hidden and NoView flags, and a field without a widget
    form = Form()
    form.text(0, (72, 650, 200, 20), "visible", value="shown")
    form.text(
        0, (72, 600, 200, 20), "hidden_text", value="secret", flags=PRINT | HIDDEN
    )
    form.text(
        0, (72, 550, 200, 20), "no_view", value="not on screen", flags=PRINT | NO_VIEW
    )
    form.checkbox(
        0, (72, 500, 14, 14), "hidden_check", checked=True, flags=PRINT | HIDDEN
    )
    form.checkbox(0, (72, 450, 14, 14), "shown_check")
    form.node("catalog_only", FT=Name.Tx, V=String("kept in the catalog"))
    return form.finish()


def deep_hierarchy():
    # fields four levels deep, which inherit their type, appearance, and
    # maximum length, and a field with a widget on each page
    form = Form(pages=2)
    applicant = form.node("applicant", FT=Name.Tx, DA=String(COURIER_DA))
    name = form.node("name", applicant)
    form.text(
        0,
        (72, 650, 200, 20),
        "first",
        name,
        value="Ada",
        DA=String(COURIER_DA),
    )
    form.text(0, (300, 650, 200, 20), "last", name)
    address = form.node("address", applicant)
    street = form.node("street", address)
    form.text(
        0,
        (72, 580, 300, 20),
        "line1",
        street,
        value="1 Main St",
        DA=String(COURIER_DA),
    )
    form.text(0, (72, 540, 300, 20), "line2", street)
    office = form.node("office", MaxLen=4, FT=Name.Tx)
    form.text(1, (72, 650, 80, 20), "code", office, value="AB12")
    dated = form.node("signed_on", applicant, V=String("2026-12-11"))
    form.text(
        0,
        (72, 480, 120, 20),
        parent=dated,
        value="2026-12-11",
        DA=String(COURIER_DA),
    )
    form.text(
        1,
        (72, 580, 120, 20),
        parent=dated,
        value="2026-12-11",
        DA=String(COURIER_DA),
    )
    form.label(0, 72, 503, "applicant.signed_on")
    form.label(1, 72, 603, "applicant.signed_on")
    consent = form.node("consent", FT=Name.Btn)
    form.checkbox(0, (72, 420, 14, 14), "agree", consent, checked=True)
    return form.finish()


def shared_names():
    # two fields named "name" and two named "date" under different parents,
    # a field with widgets on both pages, a radio group, and check boxes that
    # share a name and act as one, as Acrobat makes them
    form = Form(pages=2)
    buyer = form.node("buyer", FT=Name.Tx)
    seller = form.node("seller", FT=Name.Tx)
    form.text(0, (72, 650, 200, 20), "name", buyer, value="Ana")
    form.text(0, (300, 650, 200, 20), "name", seller, value="Bo")
    form.text(0, (72, 600, 200, 20), "date", buyer)
    form.text(1, (72, 600, 200, 20), "date", seller, value="2026-01-02")
    total = form.node("total", FT=Name.Tx, V=String("10"))
    for page in (0, 1):
        form.text(page, (72, 540, 100, 20), parent=total, value="10")
        form.label(page, 72, 563, "total")
    form.buttons(
        "choice",
        [
            (0, (72, 480, 14, 14), "A"),
            (0, (120, 480, 14, 14), "B"),
            (1, (72, 480, 14, 14), "C"),
        ],
        selected="B",
    )
    form.buttons(
        "size",
        [(0, (72, 420, 14, 14), "Small"), (0, (120, 420, 14, 14), "Large")],
        flags=0,
        DV=Name.Small,
    )
    return form.finish()


def mixed_annotations():
    # widgets among a note with its popup, free text, a square, an ink mark,
    # and links to a web page and to the other page
    form = Form(pages=2)
    form.text(0, (72, 650, 200, 20), "subject", value="Review")
    form.checkbox(0, (72, 600, 14, 14), "reviewed", checked=True)
    form.text(1, (72, 650, 200, 20), "page_two")
    note = form.annotate(
        0,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Text,
            Rect=Array([400, 650, 420, 670]),
            Contents=String("A note"),
            Name=Name.Comment,
        ),
    )
    popup = form.annotate(
        0,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Popup,
            Rect=Array([420, 560, 560, 660]),
            Parent=note,
        ),
    )
    note.Popup = popup
    form.annotate(
        0,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.FreeText,
            Rect=Array([300, 500, 500, 530]),
            Contents=String("Free text"),
            DA=String("/Helv 12 Tf 0 g"),
        ),
    )
    form.annotate(
        0,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Square,
            Rect=Array([300, 400, 400, 450]),
            Contents=String("A square"),
            C=Array([1, 0, 0]),
        ),
    )
    form.annotate(
        0,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Link,
            Rect=Array([72, 300, 200, 320]),
            Border=Array([0, 0, 0]),
            A=Dictionary(S=Name.URI, URI=String("https://example.com/")),
        ),
    )
    form.annotate(
        0,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Link,
            Rect=Array([72, 250, 200, 270]),
            Border=Array([0, 0, 0]),
            Dest=Array([form.page(1).obj, Name.XYZ, 0, HEIGHT, 0]),
        ),
    )
    form.annotate(
        1,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Ink,
            Rect=Array([300, 300, 400, 400]),
            InkList=Array([Array([300, 300, 350, 380, 400, 300])]),
            C=Array([0, 0, 1]),
        ),
    )
    form.annotate(
        1,
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Link,
            Rect=Array([72, 250, 200, 270]),
            Border=Array([0, 0, 0]),
            A=Dictionary(S=Name.GoTo, D=Array([form.page(0).obj, Name.Fit])),
        ),
    )
    form.label(0, 72, 323, "link to https://example.com/")
    form.label(0, 72, 273, "link to page 2")
    form.label(1, 72, 273, "link to page 1")
    return form.finish()


def encrypted():
    # a form encrypted with AES-256, which opens without a password
    form = Form()
    form.text(0, (72, 650, 200, 20), "name", value="Encrypted")
    form.checkbox(0, (72, 600, 14, 14), "check")
    form.dropdown(
        0,
        (72, 550, 150, 20),
        "fruit",
        [("A", "Apple"), ("B", "Banana"), ("C", "Cherry")],
        value="B",
    )
    return form.finish()


SYNTHETIC = {
    "hidden_fields.pdf": (hidden_fields, None),
    "deep_hierarchy.pdf": (deep_hierarchy, None),
    "shared_names.pdf": (shared_names, None),
    "mixed_annotations.pdf": (mixed_annotations, None),
    "encrypted.pdf": (encrypted, Encryption(owner=OWNER_PASSWORD, user="", R=6)),
}


def _content(stream):
    # the objects of a PDF, decrypted, and how it is encrypted, without what
    # changes with each save, such as the salts of AES encryption
    with pikepdf.open(BytesIO(stream)) as pdf:
        encrypt = pdf.trailer.get("/Encrypt")
        skipped = (
            encrypt.objgen if encrypt is not None and encrypt.is_indirect else None
        )
        objects = []
        for obj in pdf.objects:
            if not isinstance(obj, pikepdf.Object) or obj.objgen == skipped:
                continue
            if isinstance(obj, pikepdf.Stream):
                properties = Dictionary(obj.stream_dict)
                del properties["/Length"]
                objects.append((properties.unparse(), obj.read_bytes()))
            else:
                objects.append(obj.unparse(resolved=True))
        return pdf.pdf_version, objects, read_encryption(pdf)


def build_synthetic():
    os.makedirs(SYNTHETIC_SAMPLES, exist_ok=True)
    for name, (build, encryption) in SYNTHETIC.items():
        pdf = build()
        with BytesIO() as f:
            # qpdf can't derive the ID of an encrypted PDF from its content
            pdf.save(
                f, deterministic_id=encryption is None, encryption=encryption or False
            )
            stream = f.getvalue()
        path = os.path.join(SYNTHETIC_SAMPLES, name)
        if os.path.exists(path):
            with open(path, "rb") as f:
                existing = f.read()
            # the owner password isn't stored, so it is checked by opening
            # the PDF with it
            if _content(existing) == _content(stream) and (
                encryption is None or opens_as_owner(existing, encryption.owner)
            ):
                continue
        with open(path, "wb") as f:
            f.write(stream)
        print(f"wrote {os.path.relpath(path)}")


def _format(value, indent=0):
    # JSON with one line for each flat object or list, so a diff shows one
    # changed field or annotation per line
    pad = "  " * indent
    if isinstance(value, dict) and value:
        flat = all(
            not isinstance(each, (dict, list)) or _is_flat(each)
            for each in value.values()
        )
        if flat and indent >= 3:
            return json.dumps(value, ensure_ascii=False)
        items = [
            f"{pad}  {json.dumps(key, ensure_ascii=False)}: {_format(each, indent + 1)}"
            for key, each in value.items()
        ]
        return "{\n" + ",\n".join(items) + f"\n{pad}}}"
    if isinstance(value, list) and value and not _is_flat(value):
        items = [f"{pad}  {_format(each, indent + 1)}" for each in value]
        return "[\n" + ",\n".join(items) + f"\n{pad}]"
    return json.dumps(value, ensure_ascii=False)


def _is_flat(value):
    if isinstance(value, list):
        return all(not isinstance(each, (dict, list)) for each in value)
    return False


def refresh_manifest():
    if os.path.exists(MANIFEST):
        with open(MANIFEST, encoding="utf-8") as f:
            samples = json.load(f)["samples"]
    else:
        samples = []
    listed = {entry["path"] for entry in samples}
    for name in sorted(SYNTHETIC):
        path = f"corpus/{name}"
        if path not in listed:
            samples.append({"path": path, "source": "synthetic"})
    for entry in samples:
        if entry["source"] != "synthetic":
            continue
        _, encryption = SYNTHETIC[entry["path"].removeprefix("corpus/")]
        if encryption is not None:
            # the sequences check that the output keeps it
            entry["owner_password"] = encryption.owner

    refreshed = []
    for entry in sorted(samples, key=lambda each: each["path"]):
        if entry["source"] not in SOURCES:
            msg = f"{entry['path']}: unknown source {entry['source']!r}"
            raise SystemExit(msg)
        read = json.loads(json.dumps(read_sample(sample_path(entry))))
        refreshed.append(
            {
                "path": entry["path"],
                "source": entry["source"],
                # written by hand for a sample whose owner password is known
                **(
                    {"owner_password": entry["owner_password"]}
                    if "owner_password" in entry
                    else {}
                ),
                "features": features(read),
                "read": read,
            }
        )
    with open(MANIFEST, "w", encoding="utf-8") as f:
        f.write(_format({"sources": SOURCES, "samples": refreshed}) + "\n")
    print(f"refreshed {os.path.relpath(MANIFEST)} with {len(refreshed)} samples")


if __name__ == "__main__":
    build_synthetic()
    refresh_manifest()
